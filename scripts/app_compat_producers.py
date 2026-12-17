"""Build the complete OS4 app recipe union from audited local producer assets.

This is a release/build API. The guest and consumer installer only receive the
resulting universal archive; they never discover donor workspaces or compile.
"""
import hashlib
import io
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import uuid
import zipfile

import apply_camera_fix as parrot
import apply_pad_camera_native_fix as planes_b
import apply_xiaomi_camera_fix as planes_a
from common import REPO_ROOT, sha256, tool
import patch_weather as weather


CAMERA_PACKAGE = 'com.android.camera'
WEATHER_PACKAGE = 'com.miui.weather2'
CAMERA_APK = planes_a.APK
CAMERA_NATIVE = planes_a.APP + '/lib/arm64'
CAMERA_ENTRY = 'lib/arm64-v8a/libcamera_yuv_jni.so'
RELOCATED_CAMERAS = {
    planes_b.RELOCATED_RUNTIME_HASH: {
        'cache': 'pad-camera-relocated',
        'apk': planes_b.RELOCATED_APK_HASH,
        'jni': planes_b.YUV_BEFORE,
        'payload': planes_b.RELOCATED_YUV_HASH,
        'source': 'camera_pad_yuv_planes.c',
        'source_sha256': planes_b.SOURCES['camera_pad_yuv_planes.c'],
        'prologue': planes_b.IMAGE_READER_PROLOGUE,
        'layout': planes_b.IMAGE_READER_LAYOUTS[planes_b.RELOCATED_RUNTIME_HASH],
        'edits': tuple((hex(before), hex(after)) for before, after in zip(
            planes_b.IMAGE_READER_LAYOUTS[planes_b.RUNTIME_HASH],
            planes_b.IMAGE_READER_LAYOUTS[planes_b.RELOCATED_RUNTIME_HASH])),
        'enabled': True,
    },
    'eb7c9c820f8b56ace6d68711e062c41986f24d191a2f75c4d9845c8656ed05e5': {
        'cache': 'phone-camera-relocated',
        'apk': '119304de7ef2532c6973187594a1fe3f6b8d7f86d1e8df27c27fb7db48736b8d',
        'jni': planes_a.YUV_HASH,
        'payload': '71bc7c61e470867a0c4cc53534db0b646ce792123dbdb53d63a91e9083ab8f8d',
        'source': 'camera_yuv_planes.c',
        'source_sha256': planes_a.SOURCES['camera_yuv_planes.c'],
        'prologue': bytes.fromhex('3f2303d5ff8303d1fd7b09a9fa670aa9f85f0ba9f6570ca9f44f0da9fd430291'),
        'layout': (0x1a3b1c, 0x2cd748, 0x81804, 0x947fa),
        'enabled': False,
        # Capture data, request and output retain their roles under new class
        # names. Use the exact notification name separately from the JPEG path.
        'edits': (
            ('0x1a39c4', '0x1a3b1c'),
            ('jclass task = (*env)->FindClass(env, "Sh/t");',
             'jclass task = (*env)->FindClass(env, "Sh/u");'),
            ('jclass capture = (*env)->FindClass(env, "Sh/C");',
             'jclass capture = (*env)->FindClass(env, "Sh/D");'),
            ('jclass request = (*env)->FindClass(env, "Sh/B");',
             'jclass request = (*env)->FindClass(env, "Sh/C");'),
            ('jclass output = (*env)->FindClass(env, "Sh/D");',
             'jclass output = (*env)->FindClass(env, "Sh/E");'),
            ('"a", "LSh/C;"', '"a", "LSh/D;"'),
            ('"j", "LSh/B;"', '"j", "LSh/C;"'),
            ('"k", "LSh/D;"', '"k", "LSh/E;"'),
            ('task_output, output_path;', 'task_output, output_path, output_name;'),
            ('    output_path = (*env)->GetFieldID(env, output, "g", "Ljava/lang/String;");',
             '    output_path = (*env)->GetFieldID(env, output, "g", "Ljava/lang/String;");\n'
             '    output_name = (*env)->GetFieldID(env, output, "b", "Ljava/lang/String;");'),
            ('jlong frame; char name[128];', 'jlong frame; char name[128], task_name[128];'),
            ('        if (!request || !path || (*env)->ExceptionCheck(env)) goto done;',
             '        jstring task_name = output ? (*env)->GetObjectField(env, output, output_name) : NULL;\n'
             '        if (!request || !path || !task_name || (*env)->ExceptionCheck(env)) goto done;'),
            ('        if (!capture) goto done;',
             '        if (!capture) goto done;\n'
             '        const char *picture_name = (*env)->GetStringUTFChars(env, task_name, NULL);\n'
             '        if (!picture_name) { free(capture); goto done; }\n'
             '        size_t length = strnlen(picture_name, sizeof(capture->task_name));\n'
             '        if (length > 0 && length < sizeof(capture->task_name))\n'
             '            memcpy(capture->task_name, picture_name, length + 1);\n'
             '        (*env)->ReleaseStringUTFChars(env, task_name, picture_name);\n'
             '        if (!capture->task_name[0]) { free(capture); goto done; }'),
            ('jstring name = (*env)->NewStringUTF(env, capture->name);',
             'jstring name = (*env)->NewStringUTF(env, capture->task_name);'),
            ('"AVD: vendor ISP unavailable; retain completed early JPEG"',
             r'"{\"smallPicture\":\"true\",\"type\":\"mivi\",\"reason\":\"AVD vendor ISP unavailable\",\"imageName\":\"%s\"}"'),
        ),
    },
}
# Audited original factory preopt files from source-verified packed images.
# APK content selects these immutable anchors, never OTA/device/AVD names.
CAMERA_FACTORY_PASSTHROUGH = {
    'd378b495e71f6fa416adf3513e6d56acee4c8309371ac837f0bc28c9a0f7fca7': {
        'oat/arm64/MiuiCamera.odex': 'e58d61fbaee2bfb1001d5aed8c4d00dbd885857dd742d70de8892dd0b1142aee',
        'oat/arm64/MiuiCamera.vdex': 'dffd9d16ca7de14fa608517ad94d1c1008fa590da78e9d3dceceb76d40133029'},
    '729b0b193d1684e7c14ed0ca56ba15247d58016c70164329de233b49727a2c48': {
        'oat/arm64/MiuiCamera.odex': 'aecbdeb931136a74f82623f5c2925dc9be9fd59258b124c2dba5a77edb919328',
        'oat/arm64/MiuiCamera.vdex': '4e26b05784c3f1bc5bf1b69959e41a561694ef39126da2fe006302365606b2eb'},
    '70e32c772c406d2a0ccd21af23d001d26acbef4b46d07cee6b4b55cf1070e8c0': {
        'oat/arm64/MiuiCamera.odex': '2d5c0e7d30ca890258e2fb80a02ee2ae01c20424b198199519788581a3c9056c',
        'oat/arm64/MiuiCamera.vdex': '6950cefb42c23713726d12a0f68c710fb3d89f3b536b3250fe2a9fed6557bd5c'},
    planes_b.RELOCATED_APK_HASH: {
        'oat/arm64/MiuiCamera.odex': 'b21f07687b50df02192f49923856ad75456977ef091eaff0a8810f9fe42a5a25',
        'oat/arm64/MiuiCamera.vdex': '0f260a3a64d827b599f6561a3960c4c00141ab314093a020327fbe089b48c3bc'},
    '119304de7ef2532c6973187594a1fe3f6b8d7f86d1e8df27c27fb7db48736b8d': {
        'oat/arm64/MiuiCamera.odex': 'ad444cb2db8bf5cba2a21f2a2bf52176c3c3d469482b1ff9a3f9d710259a6a27',
        'oat/arm64/MiuiCamera.vdex': '99ef228c26131f213eb4a11b02d0f8c972d58c5276293a822998b2c38510e408'},
}


def _camera_recipe(identifier, apk, runtime, jni, yuv, enabled):
    passthrough = CAMERA_FACTORY_PASSTHROUGH.get(apk)
    if passthrough is None:
        raise RuntimeError('No audited OEM factory directory assets for APK: ' + apk)
    return {'id': identifier, 'feature': 'oem-camera', 'package': CAMERA_PACKAGE,
            'default_enabled': enabled, 'apk_sha256': apk,
            'factory_apk': CAMERA_APK, 'native': CAMERA_NATIVE,
            'factory_overlay': True, 'apk_libraries': {CAMERA_ENTRY: jni},
            'factory_passthrough': dict(passthrough),
            'system_libraries': {'/vendor/lib64/libc++.so': planes_a.CPP_HASH,
                                 '/system/lib64/libandroid_runtime.so': runtime},
            'native_libraries': {},
            'libraries': [{'name': 'libcamera_yuv_jni.so', 'before': jni,
                           'after': yuv, 'placeholder': True}],
            'system_targets': [
                {'target': planes_a.PROVIDER, 'before': planes_a.PROVIDER_HASH,
                 'after': planes_a.PROVIDER_AFTER, 'mount_flags': 'ro,suid,exec'},
                {'target': planes_a.HWL, 'before': planes_a.HWL_HASH,
                 'after': planes_a.PAYLOADS['hwl.so'], 'mount_flags': 'ro,nosuid,nodev'}],
            'policy': {'angle': {'driver': 'angle', 'features': ['exposeES32ForTesting']}}}


def recipes():
    """Return every audited workload, independent of donor/device/OTA names."""
    values = []
    for identifier, apk, natives, factory, native, private_angle in weather.workloads():
        libraries = [{'name': name, 'before': before, 'after': after, 'placeholder': False}
                     for name, (before, after) in natives.items()]
        libraries.append({'name': 'libhgl.so', 'before': weather.EMPTY,
                          'after': weather.BRIDGE_SHA256, 'placeholder': True,
                          'legacy_direct': [weather.BRIDGE_SHA256]})
        if private_angle:
            libraries += [{'name': name, 'before': weather.EMPTY, 'after': checksum,
                           'placeholder': True, 'legacy_direct': [checksum]}
                          for name, checksum in weather.ANGLE.items()]
        values.append({'id': identifier, 'feature': 'weather', 'package': WEATHER_PACKAGE,
                       'default_enabled': True, 'apk_sha256': apk,
                       'factory_apk': factory, 'native': native,
                       'system_libraries': {} if private_angle else {
                           '/system/lib64/' + name: checksum for name, checksum in weather.ANGLE.items()},
                       'native_libraries': {}, 'libraries': libraries, 'system_targets': []})
    for apk in sorted(planes_a.CAMERA_VERSIONS):
        values.append(_camera_recipe('camera-imagereader-22b624-' + apk[:12], apk,
                                     planes_a.RUNTIME_HASH, planes_a.YUV_HASH,
                                     planes_a.PAYLOADS['yuv.so'], False))
    values.append(_camera_recipe('camera-imagereader-5aad1f', planes_b.APK_HASH,
                                 planes_b.RUNTIME_HASH, planes_b.YUV_BEFORE,
                                 planes_b.YUV_AFTER, True))
    for runtime, camera in RELOCATED_CAMERAS.items():
        values.append(_camera_recipe('camera-imagereader-' + runtime[:6], camera['apk'],
                                     runtime, camera['jni'], camera['payload'], camera['enabled']))
    value = parrot.bridge_profiles()[0]
    values.append({'id': 'parrot-aion-ddf45e', 'feature': 'parrot-camera',
                   'package': parrot.PACKAGE, 'default_enabled': False,
                   'apk_sha256': value['apk_sha256'],
                   'system_libraries': dict(value['system_libraries']),
                   'native_libraries': dict(value['native_libraries']),
                   'libraries': [dict(item) for item in value['libraries']], 'system_targets': []})
    return sorted(values, key=lambda row: row['id'])


def _regular(path):
    path = Path(path)
    if not path.is_file() or path.is_symlink() or path.stat().st_nlink != 1:
        raise RuntimeError('Invalid app compatibility producer asset: ' + str(path))
    return path


def _camera_bridge_receipt(runtime, camera):
    return {'schema': 1, 'apk_sha256': camera['apk'], 'runtime_sha256': runtime,
            'jni_sha256': camera['jni'], 'source_sha256': camera['source_sha256'],
            'payload_sha256': camera['payload']}


def _camera_bridge_asset(folder, runtime, camera):
    folder = Path(folder)
    if folder.is_symlink():
        raise RuntimeError('Invalid relocated Camera producer directory.')
    payload = _regular(folder / 'yuv.so')
    receipt = json.loads(_regular(folder / 'receipt.json').read_text())
    if receipt != _camera_bridge_receipt(runtime, camera) or sha256(payload) != camera['payload']:
        raise RuntimeError('Unknown relocated Camera producer receipt.')
    return payload


def build_relocated_camera(sdk, apk, runtime, folder):
    """Compile the verified bridge against an exact newer ImageReader layout."""
    runtime_data = Path(runtime).read_bytes()
    runtime_hash = hashlib.sha256(runtime_data).hexdigest()
    camera = RELOCATED_CAMERAS.get(runtime_hash)
    if camera is None or sha256(apk) != camera['apk']:
        raise RuntimeError('Unsupported relocated Camera source inputs.')
    code, table, name, signature = camera['layout']
    prologue = camera['prologue']
    name_bytes = b'nativeCreatePlanes\0'
    signature_bytes = b'(IIJ)[Landroid/media/ImageReader$SurfaceImage$SurfacePlane;\0'
    if (runtime_data[code:code + len(prologue)] != prologue
            or struct.unpack_from('<QQQ', runtime_data, table) != (name, signature, code)
            or runtime_data[name:name + len(name_bytes)] != name_bytes
            or runtime_data[signature:signature + len(signature_bytes)] != signature_bytes):
        raise RuntimeError('Unverified ImageReader nativeCreatePlanes registration.')
    folder = Path(folder)
    if folder.exists() or folder.is_symlink():
        return _camera_bridge_asset(folder, runtime_hash, camera)
    with zipfile.ZipFile(apk) as archive:
        if archive.namelist().count(CAMERA_ENTRY) != 1:
            raise RuntimeError('Ambiguous factory Camera native library.')
        original = archive.read(CAMERA_ENTRY)
    if hashlib.sha256(original).hexdigest() != camera['jni']:
        raise RuntimeError('Unsupported relocated Camera embedded JNI.')
    source = _regular(REPO_ROOT / 'native' / camera['source']).read_bytes()
    if hashlib.sha256(source).hexdigest() != camera['source_sha256']:
        raise RuntimeError('Unverified Camera bridge source.')
    for before, after in camera['edits']:
        before_bytes = before.encode()
        if source.count(before_bytes) != 1:
            raise RuntimeError('Ambiguous Camera bridge relocation site.')
        source = source.replace(before_bytes, after.encode())
    compiler = Path(sdk) / 'ndk/30.0.16138531/toolchains/llvm/prebuilt/darwin-x86_64/bin/aarch64-linux-android36-clang'
    if not compiler.is_file():
        raise RuntimeError('Install the pinned Android NDK 30.0.16138531 to build Camera bridges.')
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.relocated-camera-', dir=folder.parent) as temporary:
        work = Path(temporary)
        publish = work / 'prebuilt'
        publish.mkdir()
        (work / camera['source']).write_bytes(source)
        (work / 'original.so').write_bytes(original)
        (work / 'original.S').write_text('.section .rodata.avd_original,"a",@progbits\n'
            '.balign 16384\n.global avd_original_start\n.hidden avd_original_start\navd_original_start:\n'
            '.incbin "original.so"\n.global avd_original_end\n.hidden avd_original_end\navd_original_end:\n')
        subprocess.run([str(compiler), camera['source'], 'original.S', '-shared', '-fPIC', '-O2',
                        '-Wall', '-Wextra', '-Werror', '-llog', '-ldl', '-Wl,-z,max-page-size=16384',
                        '-Wl,-soname,libcamera_yuv_jni.so', '-o', str(publish.resolve() / 'yuv.so')],
                       cwd=work, check=True)
        receipt = _camera_bridge_receipt(runtime_hash, camera)
        (publish / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
        _camera_bridge_asset(publish, runtime_hash, camera)
        publish.rename(folder)
    return _camera_bridge_asset(folder, runtime_hash, camera)


def _cache_directory(root, name):
    root = Path(root).resolve()
    tools = root / 'tools'
    # Installed workspaces expose the current version through an owned alias.
    # Resolve only that root-level alias; caches and files still cannot alias.
    if tools.is_symlink():
        target = tools.resolve()
        if not target.is_dir() or root not in target.parents:
            raise RuntimeError('Invalid app compatibility producer directory: ' + str(tools))
        tools = target
    folder = tools / name
    for path in (tools, folder):
        if path.is_symlink() or path.exists() and not path.is_dir():
            raise RuntimeError('Invalid app compatibility producer directory: ' + str(path))
    return folder


def _source_pins():
    pins = {**planes_a.SOURCES, **planes_b.SOURCES,
            'weather_angle.c': weather.BRIDGE_SOURCE_SHA256,
            'camera_aion_cpu.c': parrot.BRIDGE_SOURCE_SHA256}
    for name, checksum in pins.items():
        path = _regular(REPO_ROOT / 'native' / name)
        if sha256(path) != checksum:
            raise RuntimeError('App compatibility source changed: ' + name)


def _publish(folder, checksum, data):
    if hashlib.sha256(data).hexdigest() != checksum:
        raise RuntimeError('App compatibility producer output differs from its audited recipe.')
    path = folder / (checksum + '.bin')
    if path.exists() or path.is_symlink():
        if sha256(_regular(path)) != checksum:
            raise RuntimeError('App compatibility output cache changed: ' + str(path))
        return path
    stage = path.with_name(path.name + '.stage-' + uuid.uuid4().hex)
    try:
        with stage.open('xb') as output:
            output.write(data)
        stage.chmod(0o644)
        if path.exists() or path.is_symlink():
            raise RuntimeError('App compatibility output cache changed during publication.')
        stage.rename(path)
    finally:
        stage.unlink(missing_ok=True)
    return path


class PackedFiles:
    """Read tiny audited files directly from a verified linear LP partition."""
    def __init__(self):
        self.sources = {}

    def read(self, root, partition, path):
        from packed_source import source_info
        from lp_image import read_lp, SECTOR
        if root not in self.sources:
            _, image, _, _ = source_info(root)
            base, partitions = read_lp(image)
            self.sources[root] = (image, base, {row['name']: row for row in partitions})
        image, base, partitions = self.sources[root]
        part = partitions.get(partition)
        # The emulator's SAR image can fold Android's product/system_ext
        # directories into the system LP entry instead of shipping extra LPs.
        if part is None and partition in ('product', 'system_ext'):
            part = partitions.get('system')
            path = '/' + partition + path
        if not part or len(part['extents']) != 1:
            raise RuntimeError('Producer requires one verified linear LP extent: ' + partition)
        length, kind, start, device = part['extents'][0]
        if kind != 0 or device != 0 or length * SECTOR != part['size']:
            raise RuntimeError('Unsupported app producer LP extent.')
        result = subprocess.run([tool('dump.erofs', 'erofs-utils'), '--cat',
                                 '--offset=' + str(base + start * SECTOR), '--path=' + path,
                                 str(image)], check=False, capture_output=True)
        return result.stdout if result.returncode == 0 else None


def collect_payloads(cache_roots, sdk=None, output=None):
    """Collect the universal union; consumer startup never invokes this API.

    Explicit donor roots can have any name. Existing producer caches are reused;
    missing Weather inputs are read from verified packed images without copying
    multi-GiB partitions. No NDK, ADB, guest mutation or download is involved.
    """
    from app_compat_catalog import verify_prebuilt, verify_previous_prebuilt
    del sdk  # Kept for build orchestration compatibility; prebuilt inputs are mandatory.
    if isinstance(cache_roots, (str, Path)):
        cache_roots = [cache_roots]
    roots = sorted({Path(root).resolve() for root in cache_roots}, key=str)
    if not roots:
        raise RuntimeError('No local audited app compatibility producer roots were supplied.')
    _source_pins()
    folder = Path(output) if output is not None else roots[0] / 'work/app-compat-inputs'
    if folder.is_symlink() or folder.exists() and not folder.is_dir():
        raise RuntimeError('Invalid app compatibility output directory.')
    folder.mkdir(parents=True, exist_ok=True)
    payloads = {}

    def accept(checksum, data):
        payloads[checksum] = _publish(folder, checksum, data)

    catalog = recipes()
    expected = {target['after'] for recipe in catalog
                for target in [*recipe['libraries'], *recipe['system_targets']]}
    for root in roots:
        cache = _cache_directory(root, 'os4-app-compat')
        if not cache.exists():
            continue
        try:
            _, manifest = verify_prebuilt(cache, catalog)
        except RuntimeError:
            manifest = verify_previous_prebuilt(cache)
        # Reuse only immutable output objects. Never copy old control files,
        # recipes, or module choices into the new catalog.
        with zipfile.ZipFile(cache / 'app-compat.zip') as archive:
            for name, checksum in manifest['files_sha256'].items():
                if name == 'objects/' + checksum + '.so' and checksum in expected and checksum not in payloads:
                    accept(checksum, archive.read(name))

    camera_inputs = ((planes_a, 'xiaomi-camera'), (planes_b, 'pad-camera-native'))
    for producer, name in camera_inputs:
        if all(checksum in payloads for checksum in producer.PAYLOADS.values()):
            continue
        found = False
        for root in roots:
            cache = _cache_directory(root, name)
            if not cache.exists():
                continue
            producer.verify_universal_prebuilt(cache)
            for filename, checksum in producer.PAYLOADS.items():
                accept(checksum, (cache / filename).read_bytes())
            found = True
        if not found:
            raise RuntimeError('Missing audited producer bundle: ' + name)
    if parrot.BRIDGE_SHA256 not in payloads:
        for root in roots:
            cache = _cache_directory(root, 'parrot-camera')
            if not cache.exists():
                continue
            receipt = _regular(cache / 'receipt.json')
            try:
                saved = json.loads(receipt.read_text())
            except (OSError, ValueError) as error:
                raise RuntimeError('Invalid audited allocator receipt.') from error
            if saved != parrot.prebuilt_receipt():
                raise RuntimeError('Unknown audited allocator receipt.')
            accept(parrot.BRIDGE_SHA256, _regular(cache / 'lib_aion_buffer.so').read_bytes())
    if parrot.BRIDGE_SHA256 not in payloads:
        raise RuntimeError('Missing audited allocator producer bundle.')

    packed = PackedFiles()
    for root in roots:
        cache = _cache_directory(root, 'weather-angle')
        # Old producer folders can contain only the two copied dependencies.
        # A present complete-helper receipt must validate in full.
        if any((cache / name).exists() or (cache / name).is_symlink()
               for name in ('libhgl.so', 'receipt.json')):
            weather.verify_bridge_prebuilt(cache)
            accept(weather.BRIDGE_SHA256, (cache / 'libhgl.so').read_bytes())
        for name, checksum in weather.ANGLE.items():
            candidate = cache / name
            if candidate.exists() or candidate.is_symlink():
                accept(checksum, _regular(candidate).read_bytes())
        candidate = root / 'work/weather-angle-fix/libhgl.so'
        if candidate.exists() or candidate.is_symlink():
            accept(weather.BRIDGE_SHA256, _regular(candidate).read_bytes())
    # Only a missing pinned helper/dependency invokes the verified packed reader.
    packed_targets = [('product', '/app/MIUIWeather/lib/arm64/libhgl.so', weather.BRIDGE_SHA256),
                      *[('system', '/system/lib64/' + name, checksum)
                        for name, checksum in weather.ANGLE.items()]]
    for partition, path, checksum in packed_targets:
        if checksum in payloads:
            continue
        for root in roots:
            if not (root / 'images/system.img').is_file():
                continue
            data = packed.read(root, partition, path)
            if data and hashlib.sha256(data).hexdigest() == checksum:
                accept(checksum, data)
                break
        if checksum not in payloads:
            raise RuntimeError('Missing pinned Weather producer dependency: ' + path)

    # Different signed APKs with byte-identical private libraries need only
    # one verified donor for the corresponding output objects.
    workloads = {}
    for _, checksum, libraries, factory_path, _, _ in weather.workloads():
        workloads.setdefault(tuple(libraries.items()), []).append((checksum, factory_path.removeprefix('/product')))
    for libraries, inputs in workloads.items():
        if all(after in payloads for _, (_, after) in libraries):
            continue
        data = None
        for root in roots:
            cache = root / 'work/flutter-render-fix'
            candidates = {cache / ('com.miui.weather2-' + checksum + '.apk'): {checksum}
                          for checksum, _ in inputs}
            candidates[cache / 'com.miui.weather2-current.apk'] = {checksum for checksum, _ in inputs}
            for candidate, checksums in candidates.items():
                if not candidate.exists() and not candidate.is_symlink():
                    continue
                raw = _regular(candidate).read_bytes()
                if hashlib.sha256(raw).hexdigest() in checksums:
                    data = raw
                    break
            if data is not None:
                break
        if data is None:
            for root in roots:
                if not (root / 'images/system.img').is_file():
                    continue
                for factory_path in dict.fromkeys(path for _, path in inputs):
                    raw = packed.read(root, 'product', factory_path)
                    if raw and (hashlib.sha256(raw).hexdigest(), factory_path) in inputs:
                        data = raw
                        break
                if data is not None:
                    break
        if data is None:
            raise RuntimeError('Missing unchanged signed Weather producer APK: ' +
                               ' or '.join(checksum for checksum, _ in inputs))
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for name, (_, after) in libraries:
                entry = 'lib/arm64-v8a/' + name
                if archive.namelist().count(entry) != 1:
                    raise RuntimeError('Ambiguous signed Weather native entry: ' + entry)
                accept(after, weather.patch(name, archive.read(entry), libraries=dict(libraries)))
    for runtime, camera in RELOCATED_CAMERAS.items():
        checksum = camera['payload']
        if checksum not in expected or checksum in payloads:
            continue
        for root in roots:
            candidate = _cache_directory(root, camera['cache'])
            if candidate.exists() or candidate.is_symlink():
                bridge = _camera_bridge_asset(candidate, runtime, camera)
                accept(checksum, bridge.read_bytes())
                break
        else:
            raise RuntimeError('Missing audited relocated Camera producer bundle: ' + camera['cache'])
    if set(payloads) != expected:
        raise RuntimeError('App compatibility payload union differs from its complete catalog.')
    return dict(sorted(payloads.items()))
