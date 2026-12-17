#!/usr/bin/env python3
"""Persist verified OS4 provisioning, display and first-boot defaults."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

FINDDEVICE = 'com.xiaomi.finddevice'
PROVIDER = FINDDEVICE + '.v2.FindDeviceStatusManagerProvider'
COMPONENT = FINDDEVICE + '/' + PROVIDER
FINDDEVICE_FACTORY_APK = '/product/priv-app/MIUIFindDeviceCN/MIUIFindDeviceCN.apk'
APK_SHA256 = 'e57888e1721680fece2961ec0cf23c646693be2e58d0ae6b772c285ce317cfd1'
OVERLAY = 'org.hyperos.avd.settings.defaults'
SCREEN_TIMEOUT = 2147483647
AWAKE_STAMP = '/data/local/tmp/hyperos-avd-awake-defaults-v1'
AWAKE_SCRIPT = f'''if [ ! -e {AWAKE_STAMP} ]; then
    settings put system screen_off_timeout {SCREEN_TIMEOUT}
    settings put secure sleep_timeout -1
    settings put global stay_on_while_plugged_in 7
    touch {AWAKE_STAMP}
fi'''
COLOR_SATURATION = '1.0'
COLOR_STAMP = '/data/local/tmp/hyperos-avd-color-defaults-v2'
GRADIENT_BLUR_PROPERTY = 'persist.sys.gradient_blur_perf'
HWUI_SHA256 = '6dfbac6a533ce08b6ace8e7cd7df3c4067350a1f1410729f8c0acd4bc8a78bd4'
# MiGradientBlurEffect loses the gradient on the emulator. The stock generic
# Skia path renders it correctly in both SystemUI and the View-based Theme app.
GRADIENT_BLUR_INIT = b'''
# Select the original generic gradient blur before HWUI is loaded by zygote.
on post-fs-data
    setprop persist.sys.gradient_blur_perf false

on property:ro.persistent_properties.ready=true
    setprop persist.sys.gradient_blur_perf false
'''
# Official hongkong product/etc/displayconfig/display_id_4630947121878579347.xml.
DISPLAY = {'width': 1120, 'height': 2436, 'density': 480}
SENSOR_DEFAULTS = {'proximity': '5', 'light': '200'}
THERMAL_LABEL_SCRIPT = r'''# The ranchu kernel's virtual thermal nodes otherwise receive generic sysfs
# labels. Xiaomi PowerKeeper requires the dedicated thermal label and crashes
# repeatedly when reading the generic one under enforcing SELinux.
for node in /sys/devices/virtual/thermal/thermal_zone0/type /sys/devices/virtual/thermal/thermal_zone0/temp; do
    [ -f "$node" ] || continue
    case "$(ls -Z "$node")" in
        *u:object_r:sysfs:s0*) chcon u:object_r:sysfs_thermal:s0 "$node" || exit 1 ;;
    esac
done
'''
CONFIG = Path(__file__).resolve().parent.parent / 'config'
LOG_SCRIPT = (CONFIG / 'kill_HyperOS_Log.sh').read_bytes()
LOG_TAGS = tuple(LOG_SCRIPT.split(b'tags=(\n', 1)[1].split(b'\n)', 1)[0].decode().split())
if not LOG_TAGS or len(set(LOG_TAGS)) != len(LOG_TAGS) or any(
        not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', tag) for tag in LOG_TAGS):
    raise RuntimeError('Invalid HyperOS log tag list.')
# Frozen published payloads are retained only for exact legacy retirement.
REFRESH_SCRIPT = (CONFIG / 'lock_fps.sh').read_bytes()
REFRESH_INIT = b'\n' + (CONFIG / 'lock_refresh_rate.rc').read_bytes()
REFRESH_SERVICE = '/data/adb/service.d/hyperos-avd-lock-fps.sh'
REFRESH_WRAPPER = b'''#!/system/bin/sh
# HyperOS-AVD refresh service v1; remove this file to disable the runtime override.
count=0
while [ "$(getprop sys.boot_completed)" != 1 ]; do
    count=$((count + 1)); [ "$count" -lt 300 ] || exit 1
    sleep 1
done
''' + REFRESH_SCRIPT.removeprefix(b'#!/system/bin/sh\n')
AOD_STAMP = '/data/local/tmp/hyperos-avd-aod-defaults-v1'
AOD_SCRIPT = f'''#!/system/bin/sh
# Seed once; preserve later choices. KernelSU is not required for this service.
[ "$(getprop ro.boot.hardware)" = ranchu ] || exit 1
[ "$(getprop ro.mi.os.version.incremental)" = OS4.0.17.0.XFRCNXM ] || exit 1
set -e
# The color service restores Boosted mode (1.1) from Settings on each boot.
# Select Natural once; subsequent manual color choices remain persistent.
if [ ! -e {COLOR_STAMP} ]; then
    settings --user 0 put system display_color_mode 0
    touch {COLOR_STAMP}
fi
[ ! -e {AOD_STAMP} ] || exit 0
settings --user 0 put secure doze_always_on 1
settings --user 0 put secure aod_show_style 2
settings --user 0 put secure aod_mode_user_set 1
touch {AOD_STAMP}
log -t HyperOSAVDDefaults 'Initial AOD defaults applied: enabled, always visible.'
'''.encode()
AOD_INIT = b'''
# Seed the primary user's AOD settings once on a clean or upgraded AVD.
service hyperos-aod-defaults /system/bin/sh /system_ext/bin/hyperos-avd-aod-defaults.sh
    user root
    group root shell
    seclabel u:r:shell:s0
    disabled
    oneshot

on property:sys.boot_completed=1
    start hyperos-aod-defaults
'''
# FeatureParser uses Build.DEVICE (emu64a), not ro.product.mod_device (hongkong).
# Use the complete original model configuration as requested by the user.
MODEL_XML = (Path(__file__).resolve().parent.parent / 'config/hongkong.xml').read_bytes()
MODEL_SHA256 = '807318324b95a9b92e6f95c0c5cb809a41408b009df27acce437a1b063a74db4'
PHONE_IDENTITY = json.loads((Path(__file__).resolve().parent.parent /
                            'config/hongkong-identity.json').read_text())['properties']
COMPONENT_XML = f'''<?xml version="1.0" encoding="utf-8"?>
<permissions>
    <!-- The ranchu vendor has no Xiaomi MTD / QSEE / RPMB storage service. -->
    <component-override package="{FINDDEVICE}">
        <component class="{PROVIDER}" enabled="false" />
    </component-override>
</permissions>
'''.encode()
DEFAULTS_XML = f'''<resources>
    <integer name="def_screen_off_timeout">{SCREEN_TIMEOUT}</integer>
    <integer name="def_sleep_timeout">-1</integer>
    <bool name="def_stay_on_while_plugged_in">true</bool>
</resources>
'''


def apply_sensor_defaults(config):
    """Start only the owned OS4 AVD with unobstructed, indoor sensor readings."""
    from common import adb
    from apply_flutter_fix import official
    official(config, sources=('official-hongkong-ota', 'official-yingtian-ota'))
    actual = adb(config, 'shell', 'getprop ro.boot.qemu.avd_name',
                 check=True, capture_output=True, text=True, timeout=10).stdout.strip()
    if actual != config['name']:
        raise RuntimeError('Sensor initialization refused a different AVD.')
    for sensor, value in SENSOR_DEFAULTS.items():
        result = adb(config, 'emu', 'sensor', 'set', sensor, value,
                     check=True, capture_output=True, text=True, timeout=10)
        if 'OK' not in result.stdout or 'KO:' in result.stdout:
            raise RuntimeError('Emulator sensor initialization failed: ' + sensor)
    print('OS4 sensors initialized: proximity 5 cm, ambient light 200 lux.', flush=True)


def quickstep_properties(data):
    """Set the launcher identity before PackageManager evaluates stock RROs."""
    key = b'ro.miui.product.home='
    lines = data.splitlines()
    matches = [i for i, line in enumerate(lines) if line.startswith(key)]
    if len(matches) > 1:
        raise RuntimeError('Duplicate launcher identity properties.')
    value = key + b'com.miui.home'
    if matches:
        lines[matches[0]] = value
    else:
        lines += [b'', b'# Activate original Xiaomi Quickstep on the first boot.', value]
    return b'\n'.join(lines) + b'\n'


def production_properties(data, profile=None):
    """Keep the stock user build; KernelSU shell access is independent of this."""
    lines = quickstep_properties(data).splitlines()
    matches = [i for i, line in enumerate(lines) if line.startswith(b'ro.debuggable=')]
    if len(matches) != 1 or lines[matches[0]] not in (b'ro.debuggable=0', b'ro.debuggable=1'):
        raise RuntimeError('Unexpected OS4 debuggable property.')
    lines[matches[0]] = b'ro.debuggable=0'
    # Restore stock SF animation after correcting the compositor to 60 Hz.
    key = b'persist.miui.home_sf_anim='
    matches = [i for i, line in enumerate(lines) if line.startswith(key)]
    if len(matches) > 1:
        raise RuntimeError('Duplicate launcher SF animation properties.')
    if matches:
        lines[matches[0]] = key + b'true'
    else:
        lines += [b'# Preserve stock Xiaomi SF transitions at 60 Hz.', key + b'true']
    key = b'persist.sys.sf.color_saturation='
    matches = [i for i, line in enumerate(lines) if line.startswith(key)]
    if len(matches) > 1:
        raise RuntimeError('Duplicate display saturation properties.')
    value = key + COLOR_SATURATION.encode()
    if matches:
        lines[matches[0]] = value
    else:
        lines += [b'# Use neutral saturation for the emulator display.', value]
    key = (GRADIENT_BLUR_PROPERTY + '=').encode()
    matches = [i for i, line in enumerate(lines) if line.startswith(key)]
    if len(matches) > 1:
        raise RuntimeError('Duplicate gradient blur properties.')
    if matches:
        lines[matches[0]] = key + b'false'
    else:
        lines += [b'# Use the stock generic gradient blur on ranchu.', key + b'false']
    return log_properties(identity_properties(b'\n'.join(lines) + b'\n', profile))


def log_properties(data):
    """Apply the supplied script's tag levels before Android processes start."""
    lines = data.splitlines()
    for tag in LOG_TAGS:
        key = ('log.tag.' + tag + '=').encode()
        matches = [i for i, line in enumerate(lines) if line.startswith(key)]
        if len(matches) > 1:
            raise RuntimeError('Duplicate log tag property: ' + tag)
        if matches:
            lines[matches[0]] = key + b'S'
        else:
            lines.append(key + b'S')
    return b'\n'.join(lines) + b'\n'


def identity_properties(data, profile=None):
    """Copy verified public phone identity without changing ranchu HAL selectors."""
    lines = data.splitlines()
    for name, value in (profile['properties'] if profile else PHONE_IDENTITY).items():
        key = (name + '=').encode()
        matches = [i for i, line in enumerate(lines) if line.startswith(key)]
        if len(matches) > 1:
            raise RuntimeError('Duplicate phone identity property: ' + name)
        replacement = key + value.encode()
        if matches:
            lines[matches[0]] = replacement
        else:
            lines.append(replacement)
    return b'\n'.join(lines) + b'\n'


def disable_debug_console(data):
    trigger = b'\non property:ro.debuggable=1\n    start console\n'
    if data.count(trigger) > 1:
        raise RuntimeError('Duplicate AVD console triggers.')
    return data.replace(trigger, b'\n')


def boot_defaults(data, profile=None):
    data = disable_debug_console(data)
    if GRADIENT_BLUR_INIT not in data:
        data += GRADIENT_BLUR_INIT
    for block, name in ((AOD_INIT, b'hyperos-aod-defaults'),
                        (REFRESH_INIT, b'hyperos-lock-fps')):
        if block not in data:
            if b'service ' + name + b' ' in data:
                raise RuntimeError('Unexpected existing defaults service: ' + name.decode())
            data += block
    from phone_profile import modern_runtime
    if profile and modern_runtime(profile):
        from patch_boot_services import BOOT_INIT
        if BOOT_INIT not in data:
            if b'service hyperos-kernel-services ' in data:
                raise RuntimeError('Unexpected kernel service capability policy.')
            data += BOOT_INIT
    return data


def display_template(data, profile=None):
    """Use the official primary display geometry, leaving OS3 unchanged."""
    display = profile['display'] if profile else DISPLAY
    values = {'hw.lcd.width': display['width'], 'hw.lcd.height': display['height'],
              'hw.lcd.density': display['density']}
    lines = data.splitlines()
    for key, value in values.items():
        matches = [i for i, line in enumerate(lines) if line.startswith(key + '=')]
        if len(matches) != 1:
            raise RuntimeError('Missing or duplicate AVD display key: ' + key)
        lines[matches[0]] = f'{key}={value}'
    return '\n'.join(lines) + '\n'


def legacy_phone_scripts(profile=None):
    """Reproduce published version guards for exact historical authentication."""
    if profile is None:
        return AOD_SCRIPT, REFRESH_SCRIPT
    old = b'OS4.0.17.0.XFRCNXM'
    new = profile['incremental'].encode()
    if AOD_SCRIPT.count(old) != 1 or REFRESH_SCRIPT.count(old) != 1:
        raise RuntimeError('Unexpected phone defaults firmware guard.')
    return AOD_SCRIPT.replace(old, new), REFRESH_SCRIPT.replace(old, new)


def legacy_refresh_wrapper(profile=None):
    _, script = legacy_phone_scripts(profile)
    header = REFRESH_WRAPPER[:REFRESH_WRAPPER.index(REFRESH_SCRIPT.removeprefix(b'#!/system/bin/sh\n'))]
    return header + script.removeprefix(b'#!/system/bin/sh\n')


def display_capability_script():
    """Share audited display content and live hardware checks with Core."""
    from patch_display_metadata import RECIPES
    from patch_lockscreen_video import APK, APK_SHA256 as aod_sha, RECIPES as aod_recipes
    from phone_profile import ARCHIVES, profile
    aod_sources = {(MODEL_SHA256, aod_sha)}
    for version in ARCHIVES:
        selected = profile(version)
        checksum = selected['pins'].get('aod_apk')
        if checksum in aod_recipes:
            aod_sources.add((selected['model_xml_sha256'], checksum))
    aod_cases = '|'.join(model + ':' + apk for model, apk in sorted(aod_sources))
    # The debug transaction was reviewed in the complete ARM64 SF input. The
    # metadata producer's derivative only changes its unrelated Dolby branch.
    sf = {
        'fef17e489200a456fcff3cc32fc3e8f6b692526fe72afbdd30d313286c809559',
        '4ea50a12553fcef1ca5e982672516a1b50eb2d9da10d85356874d423b6f12ff6',
        '4a627459ee58fde9a169d74b2cc226a3c60fd4e2575ead9888627ded4130a6fc',
    }
    before = '8fdf4dfa2a53a8cc7dcf298be651b38cebe39cf8d5af7d94a6a689b766e2928c'
    sf.add(before)
    sf.add(RECIPES[before]['after'])
    return ('''# Generated display capability checks; shared by images and Core.
display_defaults_guard() {
    [ "$(id -u)" = 0 ] &&
        [ "$(getprop ro.boot.hardware)" = ranchu ] &&
        [ "$(getprop ro.product.cpu.abi)" = arm64-v8a ] &&
        [ "$(uname -m)" = aarch64 ]
}
display_file_sha() {
    [ -f "$1" ] && [ ! -L "$1" ] && [ -r "$1" ] || return 1
    sha256sum "$1" 2>/dev/null | cut -d ' ' -f 1
}
display_refresh_capable() {
    display_defaults_guard && [ "$(getprop ro.boot.qemu.vsync)" = 60 ] || return 1
    case "$(display_file_sha /system_ext/lib64/libsurfaceflinger.so)" in
        ''' + '|'.join(sorted(sf)) + ''') ;;
        *) return 1 ;;
    esac
    dumpsys SurfaceFlinger | awk '
        /(^|[[:space:]])activeMode[[:space:]]*=[[:space:]]*[{]/ {found++; if ($0 !~ /id=0([, }]|$)/ || $0 !~ /vsyncRate=60\\.00 Hz/) bad=1}
        END {exit !found || bad}'
}
display_aod_capable() {
    display_defaults_guard || return 1
    model=$(display_file_sha /product/etc/device_features/emu64a.xml) || return 1
    apk=$(display_file_sha ''' + APK + ''') || return 1
    case "$model:$apk" in
        ''' + aod_cases + ''') ;;
        *) return 1 ;;
    esac
}
''').encode()


def phone_scripts(profile=None):
    """Choose current defaults by content, ARM64 ABI and display capability."""
    library = display_capability_script()
    aod_body = AOD_SCRIPT.split(b'set -e\n', 1)[1]
    aod = b'#!/system/bin/sh\n' + library + b'display_aod_capable || exit 0\nset -e\n' + aod_body
    refresh = b'#!/system/bin/sh\n' + library + b'''display_refresh_capable || exit 0
set -e
settings --user 0 put system is_smart_fps 0
settings --user 0 put system min_refresh_rate 60
settings --user 0 put system peak_refresh_rate 60
reply=$(service call SurfaceFlinger 1035 i32 0)
[ "$reply" = 'Result: Parcel(NULL)' ] || exit 1
log -t HyperOSAVDRefresh 'Physical and compositor render rates locked to 60 Hz.'
'''
    return aod, refresh


LEGACY_CONTENT_REFRESH_SHA256 = 'c0f09b4945d17baf8120a475e7d67e21e74f15f91211149441579c4995148194'

def refresh_wrapper(profile=None):
    """Wait for boot, then apply the same current image capability checks."""
    header = REFRESH_WRAPPER[:REFRESH_WRAPPER.index(REFRESH_SCRIPT.removeprefix(b'#!/system/bin/sh\n'))]
    return header + phone_scripts()[1].removeprefix(b'#!/system/bin/sh\n')


def image_replacements(sdk, folder, profile=None):
    """Use native component overrides and an RRO; keep signed APKs intact."""
    from common import sha256
    from patch_gnss import java
    model_xml = Path(profile['model_xml']).read_bytes() if profile else MODEL_XML
    model_sha = profile['model_xml_sha256'] if profile else MODEL_SHA256
    display = profile['display'] if profile else DISPLAY
    finddevice_sha = profile['pins']['finddevice_apk'] if profile else APK_SHA256
    aod_script, refresh_script = phone_scripts(profile)
    if hashlib.sha256(model_xml).hexdigest() != model_sha:
        raise RuntimeError('Original hongkong model configuration checksum mismatch.')
    sdk, folder = Path(sdk), Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    tools = sdk / 'build-tools/37.0.0'
    framework = sdk / 'platforms/android-36/android.jar'
    resources = folder / 'res/values'
    resources.mkdir(parents=True, exist_ok=True)
    (resources / 'defaults.xml').write_text(DEFAULTS_XML)
    manifest = folder / 'AndroidManifest.xml'
    manifest.write_text(f'''<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="{OVERLAY}" android:versionCode="1" android:versionName="1">
    <uses-sdk android:minSdkVersion="21" android:targetSdkVersion="28" />
    <overlay android:targetPackage="com.android.providers.settings"
        android:isStatic="true" android:priority="999" />
    <application android:hasCode="false" />
</manifest>
''')
    compiled, unsigned, signed = (folder / name for name in ('resources.zip', 'unsigned.apk', 'SettingsDefaults.apk'))
    subprocess.run([str(tools / 'aapt2'), 'compile', '--dir', str(folder / 'res'),
                    '-o', str(compiled)], check=True, capture_output=True)
    subprocess.run([str(tools / 'aapt2'), 'link', '-o', str(unsigned), '-I', str(framework),
                    '--manifest', str(manifest), str(compiled)], check=True, capture_output=True)
    # A private, local development certificate signs this resource-only RRO.
    # It is unrelated to the original Xiaomi APKs and is never distributed.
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
    marker = {'schema': 3, 'finddevice_disabled_component': PROVIDER,
              'finddevice_apk_sha256': finddevice_sha, 'settings_overlay': OVERLAY,
              'settings_overlay_sha256': sha256(signed), 'screen_off_timeout': SCREEN_TIMEOUT,
              'sleep_timeout': -1, 'stay_on_while_plugged_in': 7, 'emulator_ac_online': True,
              'debuggable': False, 'serial_console': False, 'display': display,
              'color_mode': 0, 'color_saturation': COLOR_SATURATION,
              'gradient_blur_perf': False,
              'log_filter': {'script': '/system_ext/bin/kill_HyperOS_Log.sh',
                             'script_sha256': hashlib.sha256(LOG_SCRIPT).hexdigest(),
                             'tags': list(LOG_TAGS), 'level': 'S'},
              'refresh': {'physical_hz': 60, 'render_hz': 60, 'mode_id': 0,
                          'script_sha256': hashlib.sha256(refresh_script).hexdigest()},
              'aod': {'doze_always_on': 1, 'aod_show_style': 2, 'aod_mode_user_set': 1,
                      'model': 'emu64a', 'model_xml_sha256': hashlib.sha256(model_xml).hexdigest(),
                      'support_aod_fullscreen': True}}
    edits = {
        'system/etc/sysconfig/hyperos-avd-components.xml': (COMPONENT_XML, 0o644, 'u:object_r:system_file:s0'),
        'product/overlay/HyperOSAVDSettingsDefaults/SettingsDefaults.apk':
            (signed.read_bytes(), 0o644, 'u:object_r:system_file:s0'),
        'product/etc/hyperos-avd-defaults.json':
            ((json.dumps(marker, indent=2) + '\n').encode(), 0o644, 'u:object_r:system_file:s0'),
        'product/etc/device_features/emu64a.xml':
            (model_xml, 0o644, 'u:object_r:system_file:s0'),
        'system_ext/bin/hyperos-avd-aod-defaults.sh':
            (aod_script, 0o755, 'u:object_r:system_file:s0'),
        'system_ext/bin/kill_HyperOS_Log.sh':
            (LOG_SCRIPT, 0o755, 'u:object_r:system_file:s0'),
        'product/etc/init/lock_fps.sh':
            (refresh_script, 0o755, 'u:object_r:system_file:s0'),
    }
    return edits, marker


def apply_thermal_runtime(config):
    """Restore only the emulator's two thermal labels under enforcing SELinux."""
    from apply_flutter_fix import official, root
    official(config, sources=('official-hongkong-ota', 'official-yingtian-ota'))
    if root(config, 'getprop ro.boot.hardware') != 'ranchu':
        raise RuntimeError('Thermal label repair is restricted to ranchu hardware.')
    root(config, THERMAL_LABEL_SCRIPT)


def apply_color_runtime(config, force=False):
    """Seed neutral display saturation once, preserving later user choices."""
    from apply_flutter_fix import official, root
    official(config)
    if root(config, 'getprop ro.boot.hardware') != 'ranchu':
        raise RuntimeError('OS4 color defaults are restricted to ranchu hardware.')
    if not force and root(config, f'if [ -e {COLOR_STAMP} ]; then echo yes; fi') == 'yes':
        return
    root(config, 'settings --user 0 put system display_color_mode 0')
    reply = root(config, f'service call SurfaceFlinger 1022 f {COLOR_SATURATION}')
    if reply != 'Result: Parcel(NULL)':
        raise RuntimeError('Unexpected SurfaceFlinger saturation response: ' + reply)
    root(config, f'setprop persist.sys.sf.color_saturation {COLOR_SATURATION}')
    if root(config, 'getprop persist.sys.sf.color_saturation') != COLOR_SATURATION:
        raise RuntimeError('Display saturation was not persisted.')
    if root(config, 'settings --user 0 get system display_color_mode') != '0':
        raise RuntimeError('Natural display mode was not persisted.')
    root(config, f'touch {COLOR_STAMP}')
    print('OS4 display saturation restored to 1.0.', flush=True)


def apply_refresh_runtime(config):
    """Persist the tested refresh fix without replacing images or userdata."""
    from apply_flutter_fix import official, root
    from common import ROOT, adb, sha256
    official(config, sources=('official-hongkong-ota', 'official-yingtian-ota'))
    if root(config, display_capability_script().decode() + '\ndisplay_refresh_capable && echo ready') != 'ready':
        raise RuntimeError('Unsupported display content, ARM64 ABI or active mode for refresh override.')
    folder = ROOT / 'work/refresh-fix'
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / 'service.sh'
    payload = refresh_wrapper()
    script.write_bytes(payload)
    checksum = sha256(script)
    marker = ROOT / 'local/refresh-fix.json'
    old = json.loads(marker.read_text()) if marker.is_file() else {}
    current = root(config, f'if [ -f {REFRESH_SERVICE} ]; then sha256sum {REFRESH_SERVICE}; fi')
    current = current.split()[0] if current else ''
    # The previous release's verified service is safe to migrate even when an
    # upgrade did not carry the host-side local receipt into its new runtime.
    owned = {checksum, hashlib.sha256(REFRESH_WRAPPER).hexdigest(), LEGACY_CONTENT_REFRESH_SHA256}
    from phone_profile import ARCHIVES, profile
    from os4_pad import refresh_script as legacy_pad_refresh
    owned.update(hashlib.sha256(legacy_refresh_wrapper(profile(version))).hexdigest() for version in ARCHIVES)
    owned.add(hashlib.sha256(legacy_pad_refresh(REFRESH_WRAPPER)).hexdigest())
    if old.get('target') == REFRESH_SERVICE:
        owned.add(old['sha256'])
    if current and current not in owned:
        raise RuntimeError('Refused to replace an unrelated refresh service.')
    remote = '/data/local/tmp/hyperos-avd-lock-fps.next'
    adb(config, 'push', str(script), remote, check=True, capture_output=True, timeout=30)
    root(config, f'''test "$(sha256sum {remote} | cut -d ' ' -f 1)" = {checksum}
mkdir -p /data/adb/service.d
cp {remote} {REFRESH_SERVICE}.next
chmod 755 {REFRESH_SERVICE}.next
mv {REFRESH_SERVICE}.next {REFRESH_SERVICE}
rm {remote}
sh {REFRESH_SERVICE}''')
    state = root(config, 'dumpsys SurfaceFlinger')
    if 'renderRate=60.00 Hz' not in state:
        raise RuntimeError('SurfaceFlinger did not retain the verified 60 Hz render rate.')
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({'revision': 1, 'target': REFRESH_SERVICE,
                                 'sha256': checksum, 'physical_hz': 60,
                                 'render_hz': 60, 'mode_id': 0}, indent=2) + '\n')
    print('OS4 refresh service installed: physical and compositor render rates are 60 Hz.', flush=True)


def apply_gradient_blur_runtime(config):
    """Persist the verified HWUI path; cold boot reloads its native flag."""
    from apply_flutter_fix import official, root
    from phone_profile import profile_from_build
    from patch_pad_hwui import phone_hashes
    official(config)
    phone_profile = profile_from_build()
    for key, value in (('ro.boot.hardware', 'ranchu'),
                       ('ro.boot.qemu.avd_name', config['name'])):
        if root(config, 'getprop ' + key) != value:
            raise RuntimeError('Gradient blur override refused different hardware: ' + key)
    checksum = root(config, 'sha256sum /system/lib64/libhwui.so').split()[0]
    if checksum not in phone_hashes(phone_profile):
        raise RuntimeError('Unsupported HWUI for the verified gradient blur override.')
    if root(config, 'getprop ' + GRADIENT_BLUR_PROPERTY) != 'false':
        root(config, 'setprop ' + GRADIENT_BLUR_PROPERTY + ' false')
        if root(config, 'getprop ' + GRADIENT_BLUR_PROPERTY) != 'false':
            raise RuntimeError('Gradient blur override was not persisted.')
        print('OS4 generic gradient blur selected; cold-boot to reload native HWUI.', flush=True)


def finddevice_provider_contract(text):
    """Read the literal provider capability contract from aapt2's XML tree."""
    nodes, stack = [], []
    for line in text.splitlines():
        element = re.match(r'^(\s*)E: ([\w.-]+)(?:\s|$)', line)
        if element:
            depth = len(element[1])
            while stack and stack[-1]['depth'] >= depth:
                stack.pop()
            node = {'name': element[2], 'depth': depth, 'attributes': {},
                    'parent': stack[-1] if stack else None, 'children': []}
            if stack:
                stack[-1]['children'].append(node)
            nodes.append(node)
            stack.append(node)
            continue
        attribute = re.match(r'^\s*A: ([\w:.-]+)(?:\(0x[0-9a-fA-F]+\))?=(.*)$', line)
        if attribute and stack:
            if attribute[1] in stack[-1]['attributes']:
                raise RuntimeError('Duplicate FindDevice manifest attribute.')
            stack[-1]['attributes'][attribute[1]] = attribute[2]

    def literal(value):
        if value.startswith('"'):
            result, _ = json.JSONDecoder().raw_decode(value)
            return result
        boolean = re.fullmatch(r'\(type 0x12\)0x(0|1|ffffffff)', value)
        if boolean:
            return boolean[1] != '0'
        if value in ('true', 'false'):
            return value == 'true'
        raise RuntimeError('FindDevice provider capability is not a literal declaration.')

    def qualified(name):
        if not isinstance(name, str) or not name:
            raise RuntimeError('Invalid FindDevice provider class.')
        return FINDDEVICE + name if name.startswith('.') else (FINDDEVICE + '.' + name if '.' not in name else name)

    manifests = [node for node in nodes if node['name'] == 'manifest' and node['parent'] is None]
    if len(manifests) != 1 or literal(manifests[0]['attributes'].get('package', '')) != FINDDEVICE:
        raise RuntimeError('FindDevice manifest package identity differs.')
    applications = [node for node in manifests[0]['children'] if node['name'] == 'application']
    if len(applications) != 1:
        raise RuntimeError('Ambiguous FindDevice application declaration.')
    application = applications[0]
    providers = [node for node in application['children'] if node['name'] == 'provider'
                 and qualified(literal(node['attributes'].get('android:name', ''))) == PROVIDER]
    if len(providers) != 1:
        raise RuntimeError('FindDevice status provider is missing or ambiguous.')

    def subtree(node):
        attributes = {key: literal(value) for key, value in node['attributes'].items()}
        if node is providers[0]:
            attributes['android:name'] = qualified(attributes['android:name'])
            if not isinstance(attributes.get('android:authorities'), str) or not attributes['android:authorities']:
                raise RuntimeError('FindDevice provider authorities are unavailable.')
        return (node['name'], tuple(sorted(attributes.items())), tuple(subtree(child) for child in node['children']))

    inherited = tuple((key, literal(application['attributes'][key]) if key in application['attributes'] else default)
                      for key, default in (('android:enabled', True), ('android:permission', ''),
                                           ('android:process', FINDDEVICE), ('android:directBootAware', False)))
    return inherited, subtree(providers[0])


def finddevice_apk_identity(apk, sdk):
    """Verify the original signer and target declaration without modifying APKs."""
    from common import sdk_path
    from patch_gnss import java
    candidates = sorted((sdk_path(sdk) / 'build-tools').glob('*/apksigner'), reverse=True)
    tools = next((path.parent for path in candidates if (path.parent / 'aapt2').is_file()), None)
    if tools is None:
        raise RuntimeError('FindDevice update verification needs SDK apksigner and aapt2.')
    environment = dict(os.environ, JAVA_HOME=str(Path(java()).parent.parent))
    signed = subprocess.run([str(tools / 'apksigner'), 'verify', '--print-certs', str(apk)],
                            check=True, capture_output=True, text=True, env=environment, timeout=30)
    certificates = re.findall(r'^Signer #[0-9]+ certificate SHA-256 digest: ([0-9a-fA-F]{64})$',
                              signed.stdout, re.MULTILINE)
    if not certificates or len(certificates) != len(set(certificates)):
        raise RuntimeError('FindDevice verified signer identity is unavailable.')
    tree = subprocess.run([str(tools / 'aapt2'), 'dump', 'xmltree', str(apk),
                           '--file', 'AndroidManifest.xml'], check=True, capture_output=True,
                          text=True, timeout=30)
    return tuple(sorted(value.lower() for value in certificates)), finddevice_provider_contract(tree.stdout)


def finddevice_package_block(text):
    """Use the active package, never a disabled factory package printed later."""
    text = re.split(r'^[ \t]*(?:Hidden|Disabled) system packages:', text,
                    maxsplit=1, flags=re.MULTILINE)[0]
    match = re.search(r'^[ \t]*Package \[' + re.escape(FINDDEVICE) + r'\].*$', text, re.MULTILINE)
    if not match:
        return ''
    rest = text[match.start():]
    end = re.search(r'^[ \t]*(?:Package \[|Hidden system packages:|Disabled system packages:)',
                    rest[rest.index('\n') + 1:] if '\n' in rest else '', re.MULTILINE)
    return rest[:rest.index('\n') + 1 + end.start()] if end else rest


def finddevice_user_choice(block):
    """Keep explicit component and package choices; default means unmodified."""
    user = re.search(r'^[ \t]*User 0:.*$', block, re.MULTILINE)
    if not user:
        return 'unknown'
    user_block = block[user.start():]
    next_user = re.search(r'^[ \t]*User [1-9][0-9]*:', user_block, re.MULTILINE)
    if next_user:
        user_block = user_block[:next_user.start()]
    for state, value, choice in (('installed', 'false', 'uninstalled-package-choice'),
                                 ('hidden', 'true', 'hidden-package-choice'),
                                 ('suspended', 'true', 'suspended-package-choice')):
        if re.search(r'\b' + state + '=' + value + r'\b', user[0]):
            return choice
    enabled = re.search(r'\benabled=([0-9]+)\b', user[0])
    if not enabled or enabled[1] != '0':
        return 'explicit-package-choice'
    for heading, choice in (('enabledComponents', 'enabled'), ('disabledComponents', 'disabled')):
        entries = re.search(r'^([ \t]*)' + heading + r':[ \t]*\n((?:\1[ \t]+[^\n]*\n?)*)', user_block, re.MULTILINE)
        names = {line.strip() for line in entries[2].splitlines()} if entries else set()
        if PROVIDER in names or '.' + PROVIDER.removeprefix(FINDDEVICE + '.') in names:
            return choice
    return 'default'


def apply_finddevice_workaround(config, factory_sha256):
    """Skip an unverifiable update locally so unrelated defaults still run."""
    from apply_flutter_fix import root
    from common import adb
    from finddevice_policy import account_provider_hashes
    reason = 'unverified package'
    try:
        if factory_sha256 in account_provider_hashes():
            completed = root(config, 'settings --user 0 get secure user_setup_complete')
            if completed == '1':
                return 'managed-by-core'
        block = finddevice_package_block(root(config, 'dumpsys package ' + FINDDEVICE))
        choice = finddevice_user_choice(block)
        if choice == 'unknown':
            raise RuntimeError('active package user state is unavailable')
        if choice != 'default':
            print('FindDevice provider workaround: preserving ' + choice + '.', flush=True)
            return choice
        paths = root(config, 'pm path ' + FINDDEVICE).splitlines()
        if len(paths) != 1 or not paths[0].startswith('package:'):
            raise RuntimeError('active base APK is unavailable or split')
        apk = paths[0].removeprefix('package:')
        if not re.fullmatch(r'/(?:data/app/|product/priv-app/)[A-Za-z0-9_./+=@~-]+\.apk', apk) or '..' in Path(apk).parts:
            raise RuntimeError('active APK path is unsupported')
        checksum = root(config, 'sha256sum ' + shlex.quote(apk)).split()[0]
        if apk == FINDDEVICE_FACTORY_APK and checksum == factory_sha256:
            reason = 'verified factory component'
        else:
            flags = re.search(r'\b(?:pkgFlags|flags)=\[([^\]]*)\]', block)
            if (not apk.startswith('/data/app/') or not flags
                    or not {'SYSTEM', 'UPDATED_SYSTEM_APP'} <= set(flags[1].split())):
                raise RuntimeError('active package is not a verified updated system app')
            if root(config, 'sha256sum ' + FINDDEVICE_FACTORY_APK).split()[0] != factory_sha256:
                raise RuntimeError('trusted factory APK is unavailable')
            with tempfile.TemporaryDirectory(prefix='hyperos-finddevice-') as temporary:
                factory, active = Path(temporary) / 'factory.apk', Path(temporary) / 'active.apk'
                for remote, local, expected in ((FINDDEVICE_FACTORY_APK, factory, factory_sha256), (apk, active, checksum)):
                    adb(config, 'pull', remote, str(local), check=True, capture_output=True, timeout=60)
                    if hashlib.sha256(local.read_bytes()).hexdigest() != expected:
                        raise RuntimeError('APK changed during verification')
                if finddevice_apk_identity(factory, config.get('sdk')) != finddevice_apk_identity(active, config.get('sdk')):
                    raise RuntimeError('update signer or provider capability differs from the factory APK')
            reason = 'verified updated system component'
        # Package replacement or a user choice made during verification wins.
        if (root(config, 'pm path ' + FINDDEVICE).splitlines() != paths
                or root(config, 'sha256sum ' + shlex.quote(apk)).split()[0] != checksum
                or finddevice_user_choice(finddevice_package_block(root(config, 'dumpsys package ' + FINDDEVICE))) != 'default'):
            raise RuntimeError('package or user choice changed during verification')
        output = root(config, 'pm disable --user 0 ' + shlex.quote(COMPONENT))
        if 'new state: disabled' not in output:
            raise RuntimeError('provider disable was not confirmed')
        root(config, 'am force-stop ' + FINDDEVICE)
        print('FindDevice provider workaround: applied to ' + reason + '.', flush=True)
        return 'applied'
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, IndexError) as error:
        print('FindDevice provider workaround skipped: ' + str(error) + '; other defaults continue.', flush=True)
        return 'skipped'


def apply_runtime(config, managed=False):
    """Seed defaults once without replacing later choices or resetting OOBE."""
    from apply_flutter_fix import official, root
    from common import ROOT, adb
    from phone_profile import profile_from_build
    official(config)
    phone_profile = profile_from_build()
    if root(config, 'getprop ro.boot.hardware') != 'ranchu':
        raise RuntimeError('OS4 defaults are restricted to ranchu hardware.')
    before = ROOT / 'local/defaults-before.json'
    if not before.exists():
        before.parent.mkdir(parents=True, exist_ok=True)
        before.write_text(json.dumps({
            'package_state': root(config, 'dumpsys package ' + FINDDEVICE),
            'screen_off_timeout': root(config, 'settings get system screen_off_timeout'),
            'sleep_timeout': root(config, 'settings get secure sleep_timeout'),
            'stay_on_while_plugged_in': root(config, 'settings get global stay_on_while_plugged_in'),
        }, indent=2) + '\n')
    apply_finddevice_workaround(config, phone_profile['pins']['finddevice_apk'])
    root(config, AWAKE_SCRIPT)
    # The default emulator battery is unplugged. Supply AC so PowerManager's
    # stay-awake mode is indefinite, rather than relying on a 24-day timeout.
    adb(config, 'emu', 'power', 'ac', 'on', check=True, capture_output=True, timeout=15)
    # Seed once for both existing and fresh userdata. Later user choices survive
    # cold boots; show style 2 means always, 1 means scheduled, 0 means temporary.
    root(config, display_capability_script().decode() + f'\nif display_aod_capable && [ ! -e {AOD_STAMP} ]; then\n'
         '    settings put secure doze_always_on 1\n'
         '    settings put secure aod_show_style 2\n'
         '    settings put secure aod_mode_user_set 1\n'
         f'    touch {AOD_STAMP}\nfi')
    apply_color_runtime(config)
    if not managed:
        apply_refresh_runtime(config)
    apply_gradient_blur_runtime(config)
    print('OS4 defaults applied: awake AC and initial always-on AOD; FindDevice result reported above.', flush=True)


def prepare_image():
    from common import ROOT, sdk_path
    from build_image import erofs
    from erofs_image import build
    from packed_source import packed_candidate
    from phone_profile import profile_from_build
    profile = profile_from_build()
    folder = ROOT / 'work/defaults-candidate'
    with packed_candidate(ROOT, folder, 'official-hongkong-ota') as candidate:
        source = candidate.raw
        edits, marker = image_replacements(sdk_path(), candidate.work / 'overlay', profile)
        accepted = json.loads((ROOT / 'local/build.json').read_text()).get('avd_defaults', {})
        overlay = 'product/overlay/HyperOSAVDSettingsDefaults/SettingsDefaults.apk'
        if accepted.get('settings_overlay_sha256'):
            original_overlay = erofs(source, '/' + overlay)
            if hashlib.sha256(original_overlay).hexdigest() != accepted['settings_overlay_sha256']:
                raise RuntimeError('Accepted SettingsDefaults APK differs from its build receipt.')
            if any(key in accepted and accepted[key] != marker.get(key)
                   for key in ('settings_overlay', 'screen_off_timeout', 'sleep_timeout')):
                raise RuntimeError('Accepted SettingsDefaults contract changed; retain reviewed signing provenance.')
            # Rebuilding in an isolated temporary directory creates a fresh
            # signing key. Retain the authenticated installed overlay bytes.
            edits[overlay] = (original_overlay, 0o644, 'u:object_r:system_file:s0')
            marker['settings_overlay_sha256'] = accepted['settings_overlay_sha256']
            marker_path = 'product/etc/hyperos-avd-defaults.json'
            if marker_path in edits:
                _, mode, label = edits[marker_path]
                edits[marker_path] = ((json.dumps(marker, indent=2) + '\n').encode(), mode, label)
        edits['system/build.prop'] = (
            production_properties(erofs(source, '/system/build.prop'), profile), 0o600, 'u:object_r:system_file:s0')
        edits['system_ext/etc/init/init.hyperos_avd.rc'] = (
            boot_defaults(erofs(source, '/system_ext/etc/init/init.hyperos_avd.rc'), profile),
            0o644, 'u:object_r:system_file:s0')
        if erofs(source, '/product/etc/device_features/hongkong.xml') != Path(profile['model_xml']).read_bytes():
            raise RuntimeError('The source hongkong configuration differs from the verified original.')
        original = erofs(source, '/product/priv-app/MIUIFindDeviceCN/MIUIFindDeviceCN.apk')
        if hashlib.sha256(original).hexdigest() != profile['pins']['finddevice_apk']:
            raise RuntimeError('Candidate source contains an unsupported FindDevice APK.')
        raw = candidate.work / 'hyperos-system.img'
        build(raw, [('', source)], candidate.work / 'tree', edits)
        for path, (data, _, _) in edits.items():
            if erofs(raw, '/' + path) != data:
                raise RuntimeError('OS4 defaults content mismatch: ' + path)
        packed = candidate.finish(raw, {'defaults': marker})
    print('Verified defaults candidate ready: ' + str(packed), flush=True)


def main():
    repo = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, default=repo / 'work/os4-official')
    parser.add_argument('--prepare-image', action='store_true')
    parser.add_argument('--color-only', action='store_true',
                        help='Restore neutral saturation on the running official OS4 AVD')
    parser.add_argument('--refresh-only', action='store_true',
                        help='Persist the verified 60 Hz compositor override on the running OS4 AVD')
    parser.add_argument('--blur-only', action='store_true',
                        help='Select the verified generic gradient blur; requires a cold boot')
    args = parser.parse_args()
    os.environ['HYPEROS_AVD_WORKSPACE'] = str(args.workspace.resolve())
    from common import host_check, runtime
    host_check()
    if sum((args.prepare_image, args.color_only, args.refresh_only, args.blur_only)) > 1:
        parser.error('Choose only one of --prepare-image, --color-only, --refresh-only or --blur-only')
    if args.prepare_image:
        prepare_image()
    elif args.color_only:
        apply_color_runtime(runtime(), force=True)
    elif args.refresh_only:
        apply_refresh_runtime(runtime())
    elif args.blur_only:
        apply_gradient_blur_runtime(runtime())
    else:
        apply_runtime(runtime())


if __name__ == '__main__':
    main()
