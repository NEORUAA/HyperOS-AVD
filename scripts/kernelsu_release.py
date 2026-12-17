"""Pinned current OS4 KernelSU assets; legacy release contracts stay immutable."""
from pathlib import Path
import stat

from common import KSU_ASSETS, sha256

VERSION = 'v3.3.2'
CODE = 32767
DIRECTORY = 'kernelsu-v3.3.2'
MANAGER = 'KernelSU_v3.3.2_32767-release.apk'
LKM = 'lkm-aarch64-android15-6.6_kernelsu.ko'
REVIEW_COMMIT = 'fdd2012b811825045f757d6dc502707558f140f7'
ASSETS = {
    MANAGER: '6ec8cf9be90b88328e9298702b43be42c1d12f8843c34dddf8de6bee38115790',
    'ksud-aarch64-apple-darwin': '0e0db9abcaf4951723f12df9b43665a00aa0508bb9b50242532df2c30e4e4dcc',
    'ksud-aarch64-linux-android': '6f8bea8ebd31517fa78b0f49855d2eec1505d4bc9891fc1e565d760a3d12833c',
    LKM: '37f33047c4574ecf376757897a1abc043bc1525344c259b5b865d37c7e2accb3',
}
RUNTIME_ASSETS = (MANAGER, 'ksud-aarch64-linux-android', LKM)
MANAGER_CERTIFICATE = 'c371061b19d8c7d7d6133c6a9bafe198fa944e50c1b31c9d8daa8d7f1fc2d2d6'
# Manager installs its own release build of the same ARM64 daemon. These
# members are authenticated by the pinned official, unchanged signed APKs.
MANAGER_DAEMON = 'lib/arm64-v8a/libksud.so'
LEGACY_MANAGER_DAEMON = '99aaa607e9c9da6a0e898366ecf0a14dd67224ea726d952d1ce575e62d3b5c41'
CURRENT_MANAGER_DAEMON = '08f891d2a58e530458d9ee0554734a351449a9b9b5929fe30287fc728b133bc4'
PREVIOUS_MANAGER = 'b4a059ace71de2fa65cc7f12b1c58d55fc23ab25e057ee4230ce779742abe450'
PREVIOUS_DAEMONS = frozenset((
    '049491e2b4cc0a6c913d3920cb90b8c94c9e8ca96c0ee92818293304973bfb1b',
    '4f7d5fd65631915ea579ff406bd9cbe58217f2c91dac6527f5b2f28ad4508171',
))
LEGACY_DAEMONS = frozenset((KSU_ASSETS['ksud-aarch64-linux-android'], LEGACY_MANAGER_DAEMON)) | PREVIOUS_DAEMONS
CURRENT_DAEMONS = frozenset((ASSETS['ksud-aarch64-linux-android'], CURRENT_MANAGER_DAEMON))


def asset(workspace, name):
    """Authenticate one regular offline attachment before using it."""
    if name not in ASSETS:
        raise RuntimeError('Unknown current KernelSU asset.')
    directory = Path(workspace) / 'tools' / DIRECTORY
    if directory.is_symlink() or not directory.is_dir():
        raise RuntimeError('Missing or aliased current KernelSU assets.')
    path = directory / name
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or sha256(path) != ASSETS[name]):
        raise RuntimeError('Current KernelSU attachment differs from its official pin: ' + name)
    return path


def available(workspace):
    """Missing old bundles retain their legacy bootstrap; partial caches refuse."""
    directory = Path(workspace) / 'tools' / DIRECTORY
    if not directory.exists() and not directory.is_symlink():
        return False
    for name in RUNTIME_ASSETS:
        asset(workspace, name)
    return True


def fetch(workspace, names=tuple(ASSETS)):
    """Producer-only download of the exact official release, with no pin refresh."""
    from https_transport import secure_urlretrieve
    directory = Path(workspace) / 'tools' / DIRECTORY
    if directory.is_symlink():
        raise RuntimeError('Refused an aliased KernelSU asset directory.')
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        if name not in ASSETS:
            raise RuntimeError('Unknown current KernelSU download.')
        path = directory / name
        if not path.exists() and not path.is_symlink():
            temporary = path.with_name(name + '.part')
            if temporary.exists() or temporary.is_symlink():
                raise RuntimeError('Current KernelSU download is already pending.')
            secure_urlretrieve(f'https://github.com/tiann/KernelSU/releases/download/{VERSION}/{name}', temporary)
            if sha256(temporary) != ASSETS[name]:
                temporary.unlink()
                raise RuntimeError('Current KernelSU download checksum mismatch.')
            temporary.replace(path)
        selected = asset(workspace, name)
        if name.startswith('ksud-'):
            selected.chmod(0o755)
    return directory
