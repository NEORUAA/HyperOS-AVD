#!/usr/bin/env python3
"""Cold-boot only the project AVD and initialize KernelSU on fresh userdata."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import time

from common import ROOT, adb, fetch_ksu, host_check, port_free, runtime
from setup import configure

VULKAN_BASE_FEATURES = 'VulkanBatchedDescriptorSetUpdate'


def is_os4():
    build = ROOT / 'local/build.json'
    return build.is_file() and json.loads(build.read_text()).get('source') in (
        'official-hongkong-ota', 'official-yingtian-ota')


def vulkan_features(build):
    """Select audited descriptor, submission and presentation workarounds."""
    from patch_pad_hwui import BEFORE, AFTER, PROFILES, preload_receipt
    renderer, receipt = build.get('hwui_renderer'), build.get('hwui')
    source = receipt.get('before') if isinstance(receipt, dict) else None
    verified = isinstance(source, str) and source in PROFILES and receipt == preload_receipt(source)
    pad = {'before': BEFORE, 'after': AFTER}
    # Delivered Pad receipts predate the renderer field and describe the exact
    # baked Vulkan recipe. No other receipt may infer a missing renderer.
    verified_pad = receipt == pad and (renderer == 'skiavk' or 'hwui_renderer' not in build)
    if not (verified_pad or verified and renderer == 'skiavk'):
        return []
    from rear_display_config import runtime_options
    features = VULKAN_BASE_FEATURES
    if runtime_options(build):
        # Keep presentation behavior and avoid the observed gfxstream
        # queue-sequence stall in the verified physical dual-display workload.
        features += ',-GLAsyncSwap,-VulkanQueueSubmitWithCommands'
    return ['-feature', features]


def prepare_userdata(config):
    """Repair disk/filesystem mismatches before the owned Emulator can open them."""
    avd = ROOT / 'avd' / (config['name'] + '.avd')
    properties = dict(line.split('=', 1) for line in (avd / 'config.ini').read_text().splitlines()
                      if '=' in line)
    storage = config.get('hardware', {}).get('disk.dataPartition.size',
                                             properties.get('disk.dataPartition.size'))
    if (not isinstance(storage, str) or not storage.endswith('G') or not storage[:-1].isdigit()
            or not 6 <= int(storage[:-1]) <= 1024):
        raise RuntimeError('Missing or invalid userdata capacity in this AVD configuration.')
    from manage import resize, validate_userdata
    from userdata_resize import OfflineBackupRequiredError, PENDING
    def offline_resize():
        try:
            return resize(Path(config['sdk']), avd, int(storage[:-1]), allow_guest=True)
        except OfflineBackupRequiredError:
            # Only a validated encrypted-growth source can request a backup;
            # unknown layouts and mismatched chains keep their refusal.
            return {'guest_required': True}
    pending = avd / PENDING
    recovered = None
    if pending.exists() or pending.is_symlink():
        # An interrupted activation can temporarily have no active base. Its
        # original chain must be recovered before considering a fresh template.
        recovered = offline_resize()
    userdata = avd / 'userdata-qemu.img'
    if not userdata.exists():
        from userdata_resize import check_dependencies
        check_dependencies(Path(config['sdk']))
        print('Creating fresh userdata from the clean release template.', flush=True)
        shutil.copyfile(ROOT / 'images/userdata.img', userdata)
    validate_userdata(Path(config['sdk']), avd)
    result = recovered if recovered is not None else offline_resize()
    if isinstance(result, dict) and result.get('guest_required'):
        from manage import backup, prepare_storage
        folder = backup(ROOT, config['name'])
        result = prepare_storage(ROOT, config['name'], config['port'],
                                 Path(config['sdk']), int(storage[:-1]), folder)
    return result


def skip_oobe(config):
    command = '\n'.join([
        'set -e',
        'settings put global device_provisioned 1',
        'settings put secure user_setup_complete 1',
        'pm disable-user --user 0 com.android.provision',
        'am force-stop com.android.provision',
        'input keyevent 224',
        'wm dismiss-keyguard',
        'am start -W -a android.intent.action.MAIN -c android.intent.category.HOME '
        '-n com.miui.home/com.miui.home.launcher.Launcher',
    ])
    adb(config, 'shell', 'su -W -c ' + shlex.quote(command), check=True, timeout=30)
    state = adb(config, 'shell',
                'settings get global device_provisioned\n'
                'settings get secure user_setup_complete\n'
                'pm list packages -d com.android.provision',
                capture_output=True, text=True, check=True, timeout=15).stdout.splitlines()
    if state != ['1', '1', 'package:com.android.provision']:
        raise RuntimeError('OOBE bypass validation failed: ' + repr(state))
    print('OOBE skipped. Existing userdata was preserved.', flush=True)


def migrate_boot_service_helpers(config):
    """Refresh only authenticated legacy hooks; keep optional failures local."""
    from apply_boot_service_fix import migrate_kernel_helper, migrate_uninstall_hook, migrate_lifecycle_hooks
    results = {}
    for name, migrate in (('kernel helper', migrate_kernel_helper),
                          ('uninstall hook', migrate_uninstall_hook),
                          ('lifecycle hooks', migrate_lifecycle_hooks)):
        try:
            outcome = migrate(config)
        except (RuntimeError, OSError, subprocess.SubprocessError) as error:
            reason = str(error).splitlines()[0][:240] if str(error) else type(error).__name__
            print(f'Legacy boot-service {name} is preserved: {reason}', flush=True)
            results[name] = {'migrated': False, 'preserved': True, 'error': reason}
            continue
        results[name] = outcome
        if outcome.get('migrated'):
            print(f'Legacy boot-service {name} migrated; current user settings are preserved.', flush=True)
        elif outcome.get('unsupported'):
            print(outcome['reason'], flush=True)
        elif outcome.get('pending') or outcome.get('preserved'):
            print(f'Legacy boot-service {name} lifecycle choice is preserved.', flush=True)
    return results


def optional_patch(outcomes, feature, install, *arguments, **options):
    """Skip only an explicitly unsupported, untouched optional workload."""
    from patch_outcome import UnsupportedPatch
    try:
        result = install(*arguments, **options)
    except UnsupportedPatch as error:
        reason = str(error).splitlines()[0][:240]
        outcomes[feature] = {'state': 'unsupported', 'reason': reason}
        print(f'{feature}: original workload preserved; {reason}', flush=True)
        return None
    outcomes[feature] = {'state': 'checked'}
    return result


def initialize(config, bypass_oobe=False, rotate_window=True):
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        try:
            result = adb(config, 'shell', 'id', capture_output=True,
                         text=True, timeout=10)
            if result.returncode == 0 and 'uid=' in result.stdout:
                break
        except subprocess.TimeoutExpired:
            pass
        time.sleep(3)
    else:
        raise RuntimeError('ADB did not become ready within 5 minutes. Inspect logs/emulator-current.log.')
    if is_os4():
        from os4_defaults import apply_sensor_defaults
        apply_sensor_defaults(config)
    from apply_kernelsu_update import bootstrap as ksu_bootstrap
    if is_os4():
        binary, manager_apk = ksu_bootstrap(ROOT)
    else:
        binary = ROOT / 'tools/ksud-aarch64-linux-android'
        manager_apk = ROOT / 'tools/KernelSU_v3.3.0_32601-release.apk'
    root = adb(config, 'shell', "su -W -c 'id'", capture_output=True, text=True, timeout=15)
    if 'uid=0(' not in root.stdout:
        from apply_kernelsu_update import initialize_fresh
        initialize_fresh(config, binary)
    result = adb(config, 'shell', "su -W -c 'id; getenforce; /data/adb/ksud feature set selinux_hide 0; /data/adb/ksud feature save'",
                 capture_output=True, text=True, timeout=20)
    if 'uid=0(' not in result.stdout or 'Enforcing' not in result.stdout or result.returncode:
        raise RuntimeError('KernelSU root/enforcing validation failed: ' + result.stdout + result.stderr)
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        completed = adb(config, 'shell', 'getprop sys.boot_completed', capture_output=True,
                        text=True, timeout=15)
        if completed.returncode == 0 and completed.stdout.strip() == '1':
            break
        time.sleep(3)
    else:
        raise RuntimeError('Boot did not finish within 5 minutes. Inspect logs/emulator-current.log.')
    if is_os4():
        from apply_kernelsu_update import install as update_ksu
        current_ksu = update_ksu(config, ROOT)
        print('KernelSU userspace checked: ' + str(current_ksu), flush=True)
    build = ROOT / 'local/build.json'
    metadata = json.loads(build.read_text()) if build.is_file() else {}
    source = metadata.get('source')
    outcomes = {}
    if source == 'official-hongkong-ota':
        from os4_defaults import apply_runtime
        apply_runtime(config, managed=True)
    elif source == 'official-yingtian-ota':
        from os4_pad import apply_runtime, align_window
        apply_runtime(config, managed=True)
        if rotate_window:
            align_window(config)
    if is_os4():
        migrate_boot_service_helpers(config)
        # Both OS4 variants install the same two module artifacts. Guest
        # services select individual recipes by content and capability.
        from apply_native_compat import install as install_native_compat
        from core_context import load as load_core_context
        outcomes['core'] = install_native_compat(config, platform_context=load_core_context(ROOT))
        from apply_app_compat import install_prebuilt as install_apps
        outcomes['apps'] = install_apps(config, workspace=ROOT)
    if bypass_oobe:
        skip_oobe(config)
    if source == 'official-hongkong-ota' and metadata.get('rear_display'):
        result = adb(config, 'shell', 'settings --user 0 get secure user_setup_complete',
                     capture_output=True, text=True, timeout=10)
        marker = ROOT / 'local/phone-setup-complete'
        if result.returncode == 0 and result.stdout.strip() == '1':
            marker.write_text('1\n')
        elif result.returncode == 0 and result.stdout.strip() == '0':
            marker.unlink(missing_ok=True)
    manager = adb(config, 'shell', 'pm path me.weishu.kernelsu', capture_output=True, text=True, timeout=15)
    if 'package:' not in manager.stdout:
        apk = manager_apk
        if build.is_file() and json.loads(build.read_text()).get('source') == 'official-yingtian-ota':
            # MIUI's fresh tablet setup rejects shell installs; use verified KernelSU root.
            remote = '/data/local/tmp/hyperos-avd-ksu.apk'
            adb(config, 'push', str(apk), remote, check=True, capture_output=True, timeout=30)
            try:
                adb(config, 'shell', 'su -W -c ' + shlex.quote('pm install -r ' + remote),
                    check=True, timeout=60)
            finally:
                adb(config, 'shell', 'rm -f ' + remote, timeout=15)
        else:
            adb(config, 'install', '--no-incremental', str(apk), check=True, timeout=60)
    (ROOT / 'local').mkdir(exist_ok=True)
    (ROOT / 'local/last-boot.json').write_text(json.dumps(
        {'name': config['name'], 'serial': f"emulator-{config['port']}",
         'validated_at': datetime.now().astimezone().isoformat(), 'root': result.stdout,
         'patch_outcomes': outcomes}, indent=2) + '\n')
    print(f"HyperOS is ready: emulator-{config['port']}, KernelSU root, SELinux Enforcing.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--diagnostic', action='store_true',
                        help='Include verbose Emulator and guest kernel output in the host log')
    parser.add_argument('--no-host-color-fix', action='store_true',
                        help='Disable the OS4 macOS sRGB window tag for this launch')
    parser.add_argument('--no-host-trackpad', action='store_true',
                        help='Disable macOS two-finger touch scrolling for this launch')
    parser.add_argument('--no-rear-display', action='store_true',
                        help='Start this session without the physical rear display')
    parser.add_argument('--skip-oobe', action='store_true',
                        help='Skip Xiaomi provisioning and open the native launcher')
    args = parser.parse_args()
    host_check()
    config = runtime()
    port_free(config['port'])
    if not (ROOT / 'images/userdata.img').is_file():
        raise RuntimeError('Run Setup.command with the release manifest first.')
    # Refresh relocated paths before every cold start; collision checks protect other AVDs.
    configure(Path(config['sdk']), config['name'], config['port'])
    from kernelsu_release import available as current_ksu_available
    if not (is_os4() and current_ksu_available(ROOT)):
        fetch_ksu(['ksud-aarch64-linux-android', 'KernelSU_v3.3.0_32601-release.apk'])
    setup_complete = ROOT / 'local/phone-setup-complete'
    if not (ROOT / 'avd' / (config['name'] + '.avd') / 'userdata-qemu.img').exists():
        setup_complete.unlink(missing_ok=True)
    prepare_userdata(config)
    logs = ROOT / 'logs'
    logs.mkdir(exist_ok=True)
    log = logs / 'emulator-current.log'
    avd_config = ROOT / 'avd' / (config['name'] + '.avd') / 'config.ini'
    properties = dict(line.split('=', 1) for line in avd_config.read_text().splitlines() if '=' in line)
    memory = str(int(properties.get('hw.ramSize', '2560')))
    build = ROOT / 'local/build.json'
    cores = str(int(properties.get('hw.cpu.ncore', '2')))
    command = [str(Path(config['sdk']).resolve() / 'emulator/emulator'), '-avd', config['name'],
               '-sysdir', str(ROOT / 'images'), '-port', str(config['port']),
               '-no-snapshot-load', '-no-snapshot-save', '-accel', 'on', '-gpu', 'host',
               '-memory', memory, '-cores', cores]
    if args.diagnostic:
        command += ['-show-kernel', '-verbose']
    if is_os4():
        command += ['-crash-report-mode', 'never']
        from host_adb import adapter
        command += ['-adb-path', str(adapter(Path(config['sdk']), f"emulator-{config['port']}"))]
    use_rear = not args.no_rear_display
    if build.is_file():
        # The guest supports batched updates; gfxstream also masks inline uniform
        # blocks in this mode, avoiding the observed MoltenVK descriptor crash.
        image_build = json.loads(build.read_text())
        command += vulkan_features(image_build)
        from rear_display_config import runtime_options
        rear_options = runtime_options(image_build)
        if args.no_rear_display and rear_options and not setup_complete.exists():
            print('The setup wizard requires the rear display until setup completes.', flush=True)
            use_rear = True
        if use_rear:
            command += rear_options
    if args.headless:
        command += ['-no-window']
    from host_color import environment
    launch_environment = environment(ROOT, config['name'],
                                     enabled=not (args.headless or args.no_host_color_fix),
                                     multi_display=not args.headless and use_rear,
                                     trackpad=not (args.headless or args.no_host_trackpad),
                                     emulator=Path(config['sdk']).resolve() /
                                     'emulator/qemu/darwin-aarch64/qemu-system-aarch64')
    from host_launch import start
    process = start(ROOT, config, command, launch_environment, log)
    print(f"Starting {config['name']} (PID {process.pid}, {process.service}). Log: {log}", flush=True)
    # The emulator stays running if setup fails; evidence and userdata are retained.
    initialize(config, bypass_oobe=args.skip_oobe, rotate_window=not args.headless)


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error))
