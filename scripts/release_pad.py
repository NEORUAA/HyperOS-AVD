"""Fail-closed verification of the public yingtian release and pinned payloads."""
import hashlib
import io
import json
from pathlib import Path
import zipfile

from common import sha256
from os4_pad import LEGACY_HYPEROS, SOURCE, model_config, profile, source_receipt


def validate_build(info):
    from patch_pad_hwui import BEFORE, AFTER, preload_receipt
    from patch_flutter import PROFILES
    from patch_assistant import profile as assistant_profile
    from os4_defaults import LOG_SCRIPT, OVERLAY, SCREEN_TIMEOUT

    selected = profile(info.get('hyperos', ''))
    if selected['hyperos'] == LEGACY_HYPEROS:
        engine = '9caf8bd3413b3093ae0855f86369f31ddf45b46c7ddbaa4c2f656e4f67bb5009'
        hwui = {'before': BEFORE, 'after': AFTER}
    else:
        engine = selected['pins']['flutter']
        hwui = preload_receipt(selected['pins']['hwui'])
    expected = {**source_receipt(selected), 'android_api': 37, 'hardware_base_api': 36,
        'kernel_page_size': 4096, 'gnss_patch': True, 'experimental': True,
        'finddevice_provider_disabled': True, 'adb_authentication': True,
        'hwui': hwui, 'flutter_engine': {'before': engine, 'after': PROFILES[engine]['output']},
        'assistant_render_fix': assistant_profile(SOURCE, selected)}
    for key, value in expected.items():
        if info.get(key) != value:
            raise RuntimeError('Unverified Pad release metadata: ' + key)
    if not info.get('avd_defaults') or not info.get('vendor_fixes'):
        raise RuntimeError('Missing Pad defaults or hardware fixes.')
    defaults = {'settings_overlay': OVERLAY, 'screen_off_timeout': SCREEN_TIMEOUT,
        'sleep_timeout': -1, 'first_boot_stay_on_while_plugged_in': 1,
        'stay_on_while_plugged_in': 7,
        'log_script_sha256': hashlib.sha256(LOG_SCRIPT).hexdigest()}
    if any(info['avd_defaults'].get(key) != value for key, value in defaults.items()):
        raise RuntimeError('Unverified Pad awake/log defaults.')
    if info.get('boot_policy') is not None:
        from package_release import validate_boot_policy_receipt
        validate_boot_policy_receipt(info['boot_policy'])
    return selected


def verify_partition(packed, raw, name):
    from lp_image import read_lp
    base, partitions = read_lp(packed)
    matches = [item for item in partitions if item['name'] == name]
    if len(matches) != 1:
        raise RuntimeError('Missing or duplicate packed partition: ' + name)
    digest, remaining = hashlib.sha256(), raw.stat().st_size
    if matches[0]['size'] != remaining:
        raise RuntimeError('Packed partition size differs: ' + name)
    with packed.open('rb') as stream:
        for length, kind, start, device in matches[0]['extents']:
            if kind != 0 or device != 0:
                raise RuntimeError('Unexpected packed extent: ' + name)
            stream.seek(base + start * 512)
            count = length * 512
            while count:
                block = stream.read(min(count, 8 * 1024**2))
                if not block:
                    raise RuntimeError('Truncated packed partition: ' + name)
                digest.update(block)
                count -= len(block)
                remaining -= len(block)
    if remaining or digest.hexdigest() != sha256(raw):
        raise RuntimeError('Packed partition differs from verified raw image: ' + name)


def verify_apk_libraries(data, libraries):
    """The signed factory APK retains original natives; overlays supply patches."""
    with zipfile.ZipFile(io.BytesIO(data)) as apk:
        for name, (before, _) in libraries.items():
            entry = 'lib/arm64-v8a/' + name
            if apk.namelist().count(entry) != 1 or hashlib.sha256(apk.read(entry)).hexdigest() != before:
                raise RuntimeError('Factory Weather native input differs: ' + name)


def verify_properties(lines, expected):
    for key, value in expected.items():
        matches = [line for line in lines if line.startswith((key + '=').encode())]
        if matches != [(key + '=' + value).encode()]:
            raise RuntimeError('Missing or ambiguous Pad release property: ' + key)


def verify_image(root, metadata):
    from app_compat_catalog import verify_prebuilt
    from app_compat_producers import CAMERA_FACTORY_PASSTHROUGH, recipes
    from build_image import erofs
    from os4_defaults import COMPONENT_XML, LOG_SCRIPT, LOG_TAGS, GRADIENT_BLUR_INIT, REFRESH_INIT
    from os4_pad import current_refresh_script
    from patch_weather import PAD_APK, PAD_APK_SHA256, PAD_LIBRARIES
    from patch_assistant import profile as assistant_profile
    from patch_composer import MANIFEST as COMPOSER
    from patch_audio import MANIFEST as AUDIO
    from patch_camera_scene import PROVIDER, LIBRARY
    import apply_pad_camera_native_fix as camera
    info = metadata['build']
    selected = validate_build(info)
    raw, packed, vendor = root / 'work/hyperos-system.img', root / 'images/system.img', root / 'work/vendor.img'
    for name, path in (('system', raw), ('vendor', vendor), ('system_dlkm', root / 'work/base/system_dlkm.img')):
        verify_partition(packed, path, name)
    read = lambda path: erofs(raw, path)
    boot_policy_files = 0
    if info.get('boot_policy') is not None:
        from package_release import verify_boot_policy
        from os4_boot_policy import init_files
        boot_policy_files = verify_boot_policy(info, read, init_files([('', raw), ('vendor', vendor)]))
    prop = read('/system/build.prop').splitlines()
    verify_properties(prop, {**selected['properties'], 'ro.build.version.sdk': '37',
                       'ro.adb.secure': '1', 'ro.debuggable': '0',
                       'ro.miui.product.home': 'com.miui.home',
                       'debug.hwui.renderer': 'skiavk',
                       **{'log.tag.' + tag: 'S' for tag in LOG_TAGS}})
    model = model_config(selected)
    for path in ('/product/etc/device_features/emu64a.xml', '/product/etc/device_features/yingtian.xml'):
        if read(path) != model:
            raise RuntimeError('Original Pad model configuration differs: ' + path)
    if read('/product/etc/permissions/hyperos_avd_components.xml') != COMPONENT_XML:
        raise RuntimeError('OOBE component override differs.')
    if read('/system_ext/bin/kill_HyperOS_Log.sh') != LOG_SCRIPT:
        raise RuntimeError('Pad log script differs.')
    init = read('/system_ext/etc/init/init.hyperos_avd.rc')
    if b'start console' in init or GRADIENT_BLUR_INIT not in init or REFRESH_INIT not in init:
        raise RuntimeError('Pad boot services differ.')
    if read('/product/etc/init/lock_fps.sh') != current_refresh_script():
        raise RuntimeError('Pad refresh-rate script differs.')
    defaults, assistant = info['avd_defaults'], assistant_profile(SOURCE, selected)
    pins = selected['pins']
    if selected['hyperos'] == LEGACY_HYPEROS:
        weather_apk, camera_apk, runtime = PAD_APK_SHA256, camera.APK_HASH, camera.RUNTIME_HASH
    else:
        weather_apk, camera_apk, runtime = pins['weather_apk'], pins['camera_apk'], pins['android_runtime']
    expected = {
        '/product/overlay/HyperOSAVDSettingsDefaults/SettingsDefaults.apk': defaults['settings_overlay_sha256'],
        '/product/priv-app/MIUIFindDeviceCN/MIUIFindDeviceCN.apk': pins['finddevice_apk'],
        '/system/lib64/libhwui.so': info['hwui']['after'],
        '/system_ext/lib64/libhyper_os_flutter.so': info['flutter_engine']['after'],
        assistant['apk']: assistant['apk_sha256'], assistant['native']: assistant['native_sha256'],
        PAD_APK: weather_apk, camera.APK: camera_apk,
        camera.RUNTIME: runtime,
    }
    catalog = recipes()
    if selected['hyperos'] != LEGACY_HYPEROS:
        if not any(row['feature'] == 'oem-camera' and row['apk_sha256'] == camera_apk
                   and row['system_libraries'].get(camera.RUNTIME) == runtime for row in catalog):
            raise RuntimeError('Missing verified Pad Camera product and ImageReader recipe.')
        expected.update({f'{camera.APP}/{path}': checksum
                         for path, checksum in CAMERA_FACTORY_PASSTHROUGH[camera_apk].items()})
    for path, checksum in expected.items():
        if hashlib.sha256(read(path)).hexdigest() != checksum:
            raise RuntimeError('Baked Pad file differs: ' + path)
    if weather_apk == PAD_APK_SHA256:
        verify_apk_libraries(read(PAD_APK), PAD_LIBRARIES)
    if info['vendor_fixes']['composer'] != COMPOSER or info['vendor_fixes']['audio'] != AUDIO:
        raise RuntimeError('Pad hardware-fix metadata differs.')
    natives = {COMPOSER['native']: COMPOSER['native_sha256'], AUDIO['native']: AUDIO['native_sha256'],
               PROVIDER: info['vendor_fixes']['scene']['provider_sha256'],
               LIBRARY: info['vendor_fixes']['scene']['library_sha256'], camera.CPP: camera.CPP_HASH}
    for path, checksum in natives.items():
        if hashlib.sha256(erofs(vendor, path.removeprefix('/vendor'))).hexdigest() != checksum:
            raise RuntimeError('Baked Pad vendor file differs: ' + path)
    template = dict(line.split('=', 1) for line in (root / 'config/avd.ini').read_text().splitlines() if '=' in line)
    display = selected['display']
    for key, value in {'hw.ramSize': '4096', 'hw.lcd.width': str(display['height']),
                       'hw.lcd.height': str(display['width']), 'hw.lcd.density': str(display['density']),
                       'hw.audioOutput': 'yes',
                       'disk.dataPartition.size': '32G'}.items():
        if template.get(key) != value:
            raise RuntimeError('Pad release hardware profile differs: ' + key)
    verify_prebuilt(root / 'tools/os4-app-compat', catalog)
    print(f'Pad preflight passed: three packed partitions, official identity/XML, defaults, {len(expected) + len(natives) + boot_policy_files} signed/native files and prebuilt bridges.', flush=True)
