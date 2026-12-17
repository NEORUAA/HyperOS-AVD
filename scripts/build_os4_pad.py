#!/usr/bin/env python3
"""Build the supplied official yingtian OTA as an isolated tablet AVD."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import zipfile


IDENTITY_PATHS = {'system': '/system/build.prop', 'product': '/etc/build.prop',
                  'system_ext': '/etc/build.prop', 'vendor': '/build.prop',
                  'odm': '/etc/build.prop', 'mi_ext': '/etc/build.prop'}
SOURCE_PARTITIONS = ('system', 'system_ext', 'product', 'mi_ext', 'mi_product', 'vendor', 'odm')


def validate_workspace_firmware(profile, workspace, repo):
    """Allow renamed workspaces without overwriting another firmware family."""
    workspace, repo = Path(workspace).resolve(), Path(repo).resolve()
    if workspace in (repo, repo / 'work') or workspace in repo.parents:
        raise RuntimeError('Use a separate official tablet candidate workspace.')
    receipt = workspace / 'local/build.json'
    retained = any(path.is_file() for path in (workspace / 'avd').glob('*.avd/userdata-qemu.img*'))
    if not receipt.exists() and not retained:
        return
    try:
        saved = json.loads(receipt.read_text())
        verified = (isinstance(saved, dict) and saved.get('source') == 'official-yingtian-ota'
                    and saved.get('device') == profile['device']
                    and saved.get('hyperos') == profile['hyperos']
                    and saved.get('archive_sha256') == profile['source_archive_sha256'])
    except (OSError, ValueError, KeyError):
        verified = False
    if not verified:
        raise RuntimeError('Use a separate tablet candidate workspace; existing firmware and userdata were preserved.')


def identity_values(build_props, metadata_bytes):
    """Select official public identity without importing hardware selectors."""
    values = {part: dict(line.split('=', 1) for line in data.decode().splitlines()
                         if '=' in line and not line.startswith('#'))
              for part, data in build_props.items()}
    metadata = dict(line.split('=', 1) for line in metadata_bytes.decode().splitlines()
                    if '=' in line)
    result = {}
    fields = ('brand', 'device', 'manufacturer', 'model', 'name', 'marketname', 'cert')
    for part in ('system', 'system_ext', 'product', 'vendor', 'odm'):
        for field in fields:
            key = f'ro.product.{part}.{field}'
            if key in values[part]:
                result[key] = values[part][key]
        fingerprint = f'ro.{part}.build.fingerprint'
        if fingerprint in values[part]:
            result[fingerprint] = values[part][fingerprint]
    # Global Build identity follows the official ODM model, while each partition
    # keeps its own original fingerprint. Build.BOARD is a public identifier.
    for field in fields[:-1]:
        key = 'ro.product.odm.' + field
        if key in values['odm']:
            result['ro.product.' + field] = values['odm'][key]
    for field in ('brand', 'device', 'manufacturer', 'model', 'name'):
        key = 'ro.product.' + field + '_for_attestation'
        if key in values['odm']:
            result[key] = values['odm'][key]
    for key in ('ro.product.first_api_level', 'ro.product.board',
                'ro.soc.model', 'ro.soc.manufacturer'):
        if key in values['vendor']:
            result[key] = values['vendor'][key]
    result['ro.build.characteristics'] = values['product']['ro.build.characteristics']
    result['ro.build.fingerprint'] = metadata['post-build']
    return result


def verify_identity_sources(profile, build_props, metadata_bytes):
    """Reject stale extracted partitions or non-source identity before image edits."""
    sources = {part + '.build.prop': data for part, data in build_props.items()}
    sources['ota.metadata'] = metadata_bytes
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in sources.items()}
    if hashes != profile.get('source_sha256'):
        raise RuntimeError('The yingtian identity sources differ from the verified OTA.')
    if identity_values(build_props, metadata_bytes) != profile.get('properties'):
        raise RuntimeError('The yingtian public identity differs from its verified sources.')


def settings_replacements(sdk, folder):
    """Build only the shared awake defaults RRO and log filter for this image."""
    from common import sha256
    from os4_defaults import DEFAULTS_XML, LOG_SCRIPT, OVERLAY, SCREEN_TIMEOUT
    from patch_gnss import java
    sdk, folder = Path(sdk), Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    tools = sdk / 'build-tools/37.0.0'
    framework = sdk / 'platforms/android-36/android.jar'
    resources = folder / 'res/values'
    if any(path.is_file() and path != resources / 'defaults.xml'
           for path in (folder / 'res').rglob('*')):
        raise RuntimeError('Unexpected cached resources in the tablet defaults overlay.')
    resources.mkdir(parents=True, exist_ok=True)
    (resources / 'defaults.xml').write_text(DEFAULTS_XML)
    manifest = folder / 'AndroidManifest.xml'
    # The OEM SettingsProvider overlay uses priority 999. A tie sorts by APK
    # path and lets its 120000 ms timeout override this image's awake default.
    manifest.write_text(f'''<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="{OVERLAY}" android:versionCode="1" android:versionName="1">
    <uses-sdk android:minSdkVersion="21" android:targetSdkVersion="28" />
    <overlay android:targetPackage="com.android.providers.settings"
        android:isStatic="true" android:priority="1000" />
    <application android:hasCode="false" />
</manifest>
''')
    compiled, unsigned, signed = (folder / name for name in
                                  ('resources.zip', 'unsigned.apk', 'SettingsDefaults.apk'))
    subprocess.run([str(tools / 'aapt2'), 'compile', '--dir', str(folder / 'res'),
                    '-o', str(compiled)], check=True, capture_output=True)
    subprocess.run([str(tools / 'aapt2'), 'link', '-o', str(unsigned), '-I', str(framework),
                    '--manifest', str(manifest), str(compiled)], check=True, capture_output=True)
    keystore = folder / 'overlay.jks'
    if not keystore.exists():
        subprocess.run([str(Path(java()).parent / 'keytool'), '-genkeypair', '-keystore', str(keystore),
                        '-storepass', 'android', '-keypass', 'android', '-alias', 'overlay',
                        '-dname', 'CN=HyperOS AVD Defaults', '-keyalg', 'RSA', '-keysize', '2048',
                        '-validity', '10000', '-noprompt'], check=True, capture_output=True)
    environment = dict(os.environ, JAVA_HOME=str(Path(java()).parent.parent))
    subprocess.run([str(tools / 'apksigner'), 'sign', '--ks', str(keystore), '--ks-key-alias', 'overlay',
                    '--ks-pass', 'pass:android', '--key-pass', 'pass:android',
                    '--out', str(signed), str(unsigned)], check=True, capture_output=True, env=environment)
    subprocess.run([str(tools / 'apksigner'), 'verify', str(signed)],
                   check=True, capture_output=True, env=environment)
    label = 'u:object_r:system_file:s0'
    edits = {'product/overlay/HyperOSAVDSettingsDefaults/SettingsDefaults.apk':
             (signed.read_bytes(), 0o644, label),
             'system_ext/bin/kill_HyperOS_Log.sh': (LOG_SCRIPT, 0o755, label)}
    marker = {'settings_overlay': OVERLAY, 'settings_overlay_sha256': sha256(signed),
              'screen_off_timeout': SCREEN_TIMEOUT, 'sleep_timeout': -1,
              # SettingsProvider converts the RRO boolean to 1 (AC only).
              'first_boot_stay_on_while_plugged_in': 1,
              # The runtime initializer enables AC, USB and wireless power.
              'stay_on_while_plugged_in': 7,
              'log_script_sha256': hashlib.sha256(LOG_SCRIPT).hexdigest()}
    return edits, marker


def main():
    repo = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--zip', type=Path, help='Verified original yingtian OTA; defaults to the current profile')
    parser.add_argument('--partitions', type=Path, help='Reuse existing extracted source partitions')
    parser.add_argument('--workspace', type=Path, help='Separate build workspace for the selected OTA')
    parser.add_argument('--name', help='New ASCII AVD name; otherwise preserve the saved instance name')
    parser.add_argument('--port', type=int, help='Free even console port; otherwise preserve the saved instance port')
    parser.add_argument('--no-configure', action='store_true',
                        help='Build firmware without registering or reconfiguring an AVD')
    parser.add_argument('--diagnostic-adb', action='store_true')
    parser.add_argument('--weather-angle-libs', type=Path,
                        help='Directory containing the two verified private Weather ANGLE libraries')
    args = parser.parse_args()
    from build_os4_official import archive_digest
    from os4_pad import LEGACY_HYPEROS, NAME, PORT, SOURCE, profile, profile_for_archive
    source_zip = (args.zip or repo / profile()['archive']).resolve()
    selected = profile_for_archive(archive_digest(source_zip))
    legacy = selected['hyperos'] == LEGACY_HYPEROS
    default_workspace = repo / ('work/os4-pad' if legacy else 'work/os4-pad-r4-build')
    workspace = (args.workspace or default_workspace).resolve()
    validate_workspace_firmware(selected, workspace, repo)
    os.environ['HYPEROS_AVD_WORKSPACE'] = str(workspace)
    from common import ROOT, avd_home, firmware_idle, host_check, port_free, sdk_path, sha256
    from build_image import erofs
    from build_os4_official import (merged_fstab, patch_kernelsu_ramdisk, patch_ramdisk,
                                    prepare_kernelsu, validate_candidate)
    from erofs_image import build
    from init_userdata import create
    from lp_image import pack, unpack
    from os4_pad import model_config, properties, current_refresh_script, source_receipt, template
    from patch_gnss import patch as patch_gnss
    from patch_composer import build_vendor as composer_vendor
    from patch_camera_scene import build_vendor as scene_vendor
    from patch_audio import build_vendor as audio_vendor
    from patch_flutter import patch as flutter_patch
    from patch_pad_hwui import patch as hwui_patch
    from patch_assistant import APK as ASSISTANT_APK, image_replacements as assistant_replacements
    from setup import configure, select_build_instance, start_instruction
    host_check()
    default_name, default_port = (NAME, PORT) if legacy else ('HyperOS_4_Pad_R4_API_37', 5586)
    instance_name, instance_port = select_build_instance(SOURCE, default_name, default_port)
    instance_name = args.name if args.name is not None else instance_name
    instance_port = args.port if args.port is not None else instance_port
    validate_candidate(instance_name, instance_port, ROOT, None if args.no_configure else avd_home())
    firmware_idle(instance_port)
    port_free(instance_port)
    with zipfile.ZipFile(source_zip) as archive:
        metadata_bytes = archive.read('META-INF/com/android/metadata')
        metadata = dict(line.split('=', 1) for line in metadata_bytes.decode().splitlines()
                        if '=' in line)
    if metadata.get('pre-device') != 'yingtian' or metadata.get('post-sdk-level') != '37':
        raise RuntimeError('Unexpected official tablet OTA metadata.')
    base = sdk_path() / 'system-images/android-36/google_apis_playstore/arm64-v8a'
    if 'Pkg.Revision=7' not in (base / 'source.properties').read_text().splitlines():
        raise RuntimeError('Use the verified API 36 ARM64 revision 7 hardware base.')
    version = selected['hyperos'].removeprefix('OS').rsplit('.', 1)[0].removesuffix('.0')
    partitions = (args.partitions or ROOT / 'input' / ('yingtian-' + version)).resolve()
    if any(not (partitions / (name + '.img')).is_file() for name in SOURCE_PARTITIONS):
        dumper = repo / 'tools/payload-dumper-go'
        if args.partitions or not dumper.is_file():
            raise RuntimeError('Extract the verified yingtian OTA partitions with payload-dumper-go first.')
        subprocess.run([str(dumper), '-c', '2', '-p', ','.join(SOURCE_PARTITIONS),
                        '-o', str(partitions), str(source_zip)], check=True)
    system = partitions / 'system.img'
    identity_sources = {name: erofs(partitions / (name + '.img'), path)
                        for name, path in IDENTITY_PATHS.items()}
    prop, product = (identity_sources[part] for part in ('system', 'product'))
    if b'ro.build.version.sdk=37\n' not in prop or selected['hyperos'].encode() not in product:
        raise RuntimeError('Unexpected yingtian partition version.')
    verify_identity_sources(selected, identity_sources, metadata_bytes)

    def original(partition, path, pin):
        data = erofs(partitions / (partition + '.img'), path)
        expected = selected['pins'].get(pin)
        if expected is not None and hashlib.sha256(data).hexdigest() != expected:
            raise RuntimeError('Unverified yingtian OTA file: ' + path)
        return data

    # Vulkan defaults require the pinned preload branch before any image edits.
    hwui = original('system', '/system/lib64/libhwui.so', 'hwui')
    patched_hwui = hwui_patch(hwui)
    hwui_before = hashlib.sha256(hwui).hexdigest()
    hwui_receipt = {'before': hwui_before, 'after': hashlib.sha256(patched_hwui).hexdigest()}
    if not legacy:
        from patch_pad_hwui import preload_receipt
        hwui_receipt = preload_receipt(hwui_before)
    original_xml = erofs(partitions / 'product.img', '/etc/device_features/yingtian.xml')
    if original_xml != model_config(selected):
        raise RuntimeError('The tablet model XML must match the official OTA exactly.')
    engine = original('system_ext', '/lib64/libhyper_os_flutter.so', 'flutter')
    engine_hash = hashlib.sha256(engine).hexdigest()
    patched = flutter_patch(engine)
    del hwui, engine
    assistant_edits, assistant_manifest = assistant_replacements(original(
        'product', ASSISTANT_APK.removeprefix('/product'), 'assistant_apk'),
        source=SOURCE, firmware=selected)
    original('product', '/priv-app/MIUIFindDeviceCN/MIUIFindDeviceCN.apk', 'finddevice_apk')
    for name in ('work', 'images', 'logs', 'config', 'local', 'tools'):
        (ROOT / name).mkdir(parents=True, exist_ok=True)
    if args.weather_angle_libs:
        from patch_weather import ANGLE
        for name, checksum in ANGLE.items():
            if sha256(args.weather_angle_libs / name) != checksum:
                raise RuntimeError('Unsupported private Weather ANGLE library: ' + name)
        destination = ROOT / 'tools/weather-angle'
        destination.mkdir(exist_ok=True)
        for name in ANGLE:
            shutil.copy2(args.weather_angle_libs / name, destination / name)
    mi_ext = identity_sources['mi_ext']
    keys = (b'ro.product.mod_device', b'ro.build.version.incremental',
            b'ro.build.version.smr_baseversion', b'persist.sys.pre_startup')
    identity = [line for line in mi_ext.splitlines() if line.startswith(
        (b'ro.mi.', b'ro.miui.', b'ro.ai.', b'ro.com.google.')) or line.partition(b'=')[0] in keys]
    product += b'\n# Original mi_ext software identity for the ranchu vendor.\n'
    product += b'\n'.join(identity) + b'\n'
    print('Building independent yingtian tablet candidate.', flush=True)
    unpack(base / 'system.img', ROOT / 'work/base')
    vendor = ROOT / 'work/vendor.img'
    shutil.copyfile(ROOT / 'work/base/vendor.img', vendor)
    fstab = erofs(vendor, '/etc/fstab.ranchu')
    data = vendor.read_bytes()
    if data.count(fstab) != 1 or data.count(b'ro.zygote.disable_gl_preload=1') != 1:
        raise RuntimeError('Unexpected ranchu vendor layout.')
    vendor.write_bytes(data.replace(fstab, merged_fstab(fstab)).replace(
        b'ro.zygote.disable_gl_preload=1', b'ro.zygote.disable_gl_preload=0'))
    del data
    vendor_fixes = {}
    for name, builder in (('composer', composer_vendor), ('scene', scene_vendor), ('audio', audio_vendor)):
        destination = ROOT / 'work' / ('vendor-' + name + '.img')
        arguments = [vendor, destination, ROOT / 'work' / ('vendor-' + name)]
        if name == 'scene':
            arguments.append(sdk_path())
        vendor_fixes[name] = builder(*arguments)
        destination.replace(vendor)
    from find_storage import build_vendor as storage_vendor
    storage_output = ROOT / 'work/vendor-storage.img'
    storage_vendor(vendor, storage_output, ROOT / 'work/vendor-storage')
    storage_output.replace(vendor)
    edits = {}
    def put(path, data, mode=0o644, label='u:object_r:system_file:s0'):
        edits[path] = (data, mode, label)
    prop = prop.replace(b'media.settings.xml=/vendor/etc/media_profiles_vendor.xml',
                        b'media.settings.xml=/vendor/etc/media_profiles_V1_0.xml')
    if args.diagnostic_adb:
        prop = prop.replace(b'ro.adb.secure=1', b'ro.adb.secure=0')
    put('system/build.prop', properties(prop, selected), 0o600)
    put('product/etc/build.prop', product)
    put('product/etc/device_features/emu64a.xml', original_xml)
    put('system/lib64/libhwui.so', patched_hwui,
        label='u:object_r:system_lib_file:s0')
    put('system_ext/lib64/libhyper_os_flutter.so', patched,
        label='u:object_r:system_lib_file:s0')
    edits.update(assistant_edits)
    setup_name = 'init.ranchu.adb.setup.sh'
    put('system_ext/bin/' + setup_name, erofs(ROOT / 'work/base/system_ext.img', '/bin/' + setup_name),
        0o755, 'u:object_r:goldfish_system_setup_exec:s0')
    contexts = erofs(partitions / 'system_ext.img', '/etc/selinux/system_ext_file_contexts')
    contexts += ('\n/system_ext/bin/' + re.escape(setup_name) +
                 ' u:object_r:goldfish_system_setup_exec:s0\n').encode()
    put('system_ext/etc/selinux/system_ext_file_contexts', contexts)
    contexts = erofs(partitions / 'system_ext.img', '/etc/selinux/system_ext_property_contexts')
    contexts += b'\nro.boot.qemu. u:object_r:bootloader_prop:s0\n'
    contexts += b'ro.boot.hardware.gltransport u:object_r:bootloader_prop:s0 exact string\n'
    put('system_ext/etc/selinux/system_ext_property_contexts', contexts)
    init = erofs(ROOT / 'work/base/system_ext.img', '/etc/init/init.system_ext.rc')
    init += b'\n' + erofs(ROOT / 'work/base/system_ext.img', '/etc/init/init.system_ext.radio.rc')
    from os4_defaults import (COMPONENT_XML, GRADIENT_BLUR_INIT, REFRESH_INIT,
                              disable_debug_console)
    put('product/etc/permissions/hyperos_avd_components.xml', COMPONENT_XML)
    init = disable_debug_console(init)
    init += b'\non post-fs-data\n    setprop persist.sys.usb.config adb\n    setprop sys.usb.config adb\n'
    init += b'    setprop debug.hwui.renderer skiavk\n'
    init += b'    setprop debug.renderengine.backend skiavkthreaded\n'
    init += b'    setprop persist.sys.background_blur_supported true\n'
    init += b'\non property:ro.persistent_properties.ready=true\n    setprop persist.sys.background_blur_supported true\n'
    put('system_ext/etc/init/init.hyperos_avd.rc', init + GRADIENT_BLUR_INIT + REFRESH_INIT)
    put('product/etc/init/lock_fps.sh', current_refresh_script(), 0o755)
    default_edits, default_manifest = settings_replacements(sdk_path(), ROOT / 'work/defaults-overlay')
    edits.update(default_edits)
    ksu = prepare_kernelsu(repo, ROOT)
    shutil.copytree(repo / 'tools/smali', ROOT / 'tools/smali', dirs_exist_ok=True)
    services = ROOT / 'work/services-original.jar'
    services.write_bytes(original('system', '/system/framework/services.jar', 'services'))
    put('system/framework/services.jar', patch_gnss(services, ROOT / 'work/services-gps-fixed.jar'))
    from os4_boot_policy import (INIT_PATH, init_files,
                                image_replacements as boot_policy_replacements)
    merged_partitions = [('', system), *[(name, partitions / (name + '.img'))
                           for name in ('system_ext', 'product', 'mi_ext')],
                         ('product:product', partitions / 'mi_product.img'),
                         *[(name + ':' + name, partitions / 'mi_ext.img')
                           for name in ('system', 'system_ext', 'product')]]
    graph = init_files([*merged_partitions, ('vendor', vendor)], edits)
    qti_script = graph.get('product/bin/init.qti.display.sh')
    boot_edits, boot_policy_manifest = boot_policy_replacements(
        graph, qti_script, edits[INIT_PATH][0], erofs(
            partitions / 'system_ext.img', '/etc/selinux/system_ext_sepolicy.cil'),
        ROOT / 'work/boot-policy')
    edits.update(boot_edits)
    image = ROOT / 'work/hyperos-system.img'
    build(image, merged_partitions, ROOT / 'work/official-tree', edits)
    for path in base.iterdir():
        if path.is_file() and path.name not in ('system.img', 'package.xml'):
            shutil.copy2(path, ROOT / 'images' / path.name)
    for relative in ('data/misc/modem_simulator', 'data/misc/emulator'):
        shutil.copytree(base / relative, ROOT / 'images' / relative, dirs_exist_ok=True)
    patch_kernelsu_ramdisk(ROOT, ksu)
    patch_ramdisk(ROOT / 'images/ramdisk.img')
    create()
    pack(base / 'system.img', ROOT / 'images/system.img', [
         ('system', image), ('vendor', vendor), ('system_dlkm', ROOT / 'work/base/system_dlkm.img')])
    (ROOT / 'config/avd.ini').write_text(template((repo / 'config/avd.ini').read_text(),
                                                  storage='6G' if legacy else '32G'))
    manifest = {**source_receipt(selected), 'android_api': 37,
        'kernelsu_marker_fix': ksu['receipt'],
        'hardware_base_api': 36, 'kernel_page_size': 4096,
        'vendor_fixes': vendor_fixes, 'gnss_patch': True, 'experimental': True,
        'finddevice_provider_disabled': True,
        'hwui': hwui_receipt,
        'flutter_engine': {'before': engine_hash, 'after': hashlib.sha256(patched).hexdigest()},
        'assistant_render_fix': assistant_manifest,
        'avd_defaults': default_manifest,
        'adb_authentication': not args.diagnostic_adb, 'ota_metadata': metadata,
        'boot_policy': boot_policy_manifest}
    if not legacy:
        manifest['hwui_renderer'] = 'skiavk'
    (ROOT / 'local/build.json').write_text(json.dumps(manifest, indent=2) + '\n')
    if not args.no_configure:
        configure(sdk_path(), instance_name, instance_port)
        print(start_instruction(ROOT), flush=True)
    print('Tablet candidate ready at ' + str(ROOT), flush=True)


if __name__ == '__main__':
    main()
