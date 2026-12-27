"""Package one GTK zipapp for Linux and a portable Windows runtime."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parent
DIST = ROOT / 'dist'
APP = DIST / 'Ak820Control'


def linux():
    archive = DIST / 'Ak820Control-linux.tar.gz'
    with tarfile.open(archive, 'w:gz') as tar:
        for source, name in [(APP, 'dist/Ak820Control'), (ROOT/'install-linux.sh', 'install-linux.sh'),
                             (ROOT/'70-ak820-control.rules', '70-ak820-control.rules'),
                             (ROOT/'README.md', 'README.md'), (ROOT/'NOTICE.md', 'NOTICE.md'), (ROOT/'LICENSE', 'LICENSE'),
                             (ROOT/'LICENSES/Inter-OFL.txt', 'LICENSES/Inter-OFL.txt')]:
            entry = tar.gettarinfo(str(source), arcname=name)
            entry.mode = 0o755 if source == APP or name.endswith('.sh') else 0o644
            with source.open('rb') as f:
                tar.addfile(entry, f)
    return [APP, archive]


def windows():
    # Use a dedicated MSYS2 UCRT64 prefix containing only the packages listed
    # in the workflow. Do not bundle arbitrary site-packages from other projects.
    prefix = Path(sys.prefix)
    if not (prefix/'bin/libhidapi-0.dll').exists() or not (prefix/'bin/pythonw.exe').exists():
        raise SystemExit('Build with the MSYS2 UCRT64 Python described in README.md')
    desktop = DIST/'windows'
    desktop.mkdir(exist_ok=True)
    launcher = desktop/'Ak820Control.exe'
    subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                    '-File', str(ROOT/'windows/build-desktop.ps1'), '-OutputPath', str(launcher)], check=True)
    archive = DIST/'Ak820Control-windows-x64.zip'
    version = f'python{sys.version_info.major}.{sys.version_info.minor}'
    patterns = ['bin/*.dll', 'bin/python.exe', 'bin/pythonw.exe', 'etc/ssl/cert.pem',
                'etc/fonts/**', 'lib/gdk-pixbuf-2.0/**', 'lib/girepository-1.0/**',
                'lib/gtk-3.0/**', 'lib/gio/modules/**', f'lib/{version}/**',
                'share/glib-2.0/schemas/**', 'share/icons/**', 'share/themes/**',
                'share/locale/ru/**', 'share/licenses/**', 'share/fontconfig/**',
                'share/libthai/**', 'share/mime/**']
    with zipfile.ZipFile(archive.with_suffix('.tmp'), 'w', zipfile.ZIP_DEFLATED, compresslevel=3) as z:
        z.write(launcher, launcher.name)
        z.write(APP, 'Ak820Control.pyz')
        for name in ('README.md', 'NOTICE.md', 'LICENSE', 'LICENSES/Inter-OFL.txt'):
            z.write(ROOT/name, name)
        for pattern in patterns:
            for path in prefix.glob(pattern+'/*' if pattern.endswith('/**') else pattern):
                rel = path.relative_to(prefix)
                if not path.is_file() or '__pycache__' in rel.parts or path.suffix in ('.a', '.pyc'):
                    continue
                if 'site-packages' in rel.parts and rel.parts[3] not in ('cairo', 'gi', 'PIL'):
                    continue
                if 'test' in rel.parts or 'tests' in rel.parts or 'idlelib' in rel.parts:
                    continue
                z.write(path, 'runtime/'+rel.as_posix())
    archive.with_suffix('.tmp').replace(archive)
    # Leave a runnable directory alongside the release ZIP.
    with zipfile.ZipFile(archive) as z:
        z.extractall(desktop, members=[name for name in z.namelist() if name != launcher.name])
    return [archive]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--linux-only', action='store_true')
    group.add_argument('--windows-only', action='store_true')
    args = parser.parse_args()
    if os.name != 'nt' and not args.linux_only:
        raise SystemExit('Use GitHub Actions for both platforms, or --linux-only for a local Linux build.')
    subprocess.run([sys.executable, str(ROOT/'build-linux.py')], check=True)
    files = [] if args.windows_only else linux()
    if not args.linux_only:
        files.extend(windows())
    sums = ''.join(f'{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n' for f in files)
    (DIST/'SHA256SUMS.txt').write_bytes(sums.encode('ascii'))
    print(sums)


if __name__ == '__main__':
    main()