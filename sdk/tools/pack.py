"""Builds every part of the SDK and packs them for the folder of the community editor.

    python tools/pack.py --editor <folder of the community editor> [--version 1.1.4r2-BETA] [--only zip]

Needs the packages of backend/requirements.txt, PyInstaller, the .NET SDK and the C++ tools of Visual Studio."""
import argparse
import glob
import os
import re
import shutil
import subprocess
import sys
import zipfile
from importlib import metadata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD, DIST = os.path.join(ROOT, 'build'), os.path.join(ROOT, 'dist')
SKIP = ('.pdb', '.xml')
# Packages that assets of the Steam release use, but that the release does not have.
CONTENT = ('Environment/HeavyMetal_Opt.upk', 'Environment/HeloDeck_Optimization_2.upk', 'Environment/Shelter_Optimization.upk',
           'Materials/test_ppetransition.upk')


def run(*cmd, cwd=ROOT):
    print('>', ' '.join(cmd), flush=True)
    r = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')
    if r.returncode:
        sys.exit(r.stdout[-4000:])


def fresh(folder: str) -> str:
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    return folder


def programs(editor: str):
    if not os.path.isfile(os.path.join(editor, 'Binaries', 'UnrealEdCSharp.dll')):
        sys.exit('Use --editor to name the folder of the community editor. The build needs Binaries\\UnrealEdCSharp.dll from it.')
    os.environ['EditorFolder'] = os.path.abspath(editor)        # MSBuild reads properties from the environment
    run('cmd', '/c', os.path.join(ROOT, 'src', 'loader', 'build.cmd'), fresh(os.path.join(BUILD, 'loader')))
    for part in ('ui', 'launcher', 'scripts'):
        run('dotnet', 'build', '-c', 'Release', '-o', fresh(os.path.join(BUILD, part)), cwd=os.path.join(ROOT, 'src', part))


def service(version: str):
    """The Python part as blrsdk.exe, with its own Python."""
    out, backend = fresh(os.path.join(BUILD, 'service')), os.path.join(ROOT, 'backend')
    data = []
    for package, kinds in (('texport', ('.gz', '.json', '.upk')), (os.path.join('blrsdk', 'data'), ('.fmap',))):
        for f in sorted(os.listdir(os.path.join(backend, package))):
            if f.endswith(kinds):
                data += ['--add-data', '%s%s%s' % (os.path.join(backend, package, f), os.pathsep, package)]
    skip = [x for m in ('tkinter', 'matplotlib', 'scipy', 'pytest', 'IPython') for x in ('--exclude-module', m)]
    run(sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onedir', '--console', '--name', 'blrsdk', '--paths', backend,
        # An update over open files must not mix the libraries of two versions.
        '--contents-directory', '_internal-' + version,
        '--distpath', out, '--workpath', os.path.join(BUILD, 'pyinstaller'), '--specpath', os.path.join(BUILD, 'pyinstaller'),
        *skip, *data, os.path.join(backend, 'main.py'))


def licenses():
    """LICENSES.txt with the license of each library in the pack."""
    todo, seen, parts = ['pyinstaller'] + [re.split('[<>=]', x)[0].strip() for x in open(os.path.join(ROOT, 'backend', 'requirements.txt'))], {}, []
    while todo:
        n = todo.pop()
        key = re.sub('[-_.]+', '-', n).lower()
        try:
            d = metadata.distribution(n)
        except metadata.PackageNotFoundError:
            continue        # an optional library that is not installed
        if key in seen:
            continue
        seen[key] = d
        todo += [re.split(r'[ ;<>=!~\[(]', r)[0] for r in d.requires or [] if 'extra ==' not in r and key != 'pyinstaller']
    for key, d in sorted(seen.items()):
        texts = [f.read_text(encoding='utf-8') for f in d.files or [] if re.match('(licen[sc]e|copying|notice)', f.name, re.I) and f.suffix != '.py']
        parts.append(('%s %s' % (d.name, d.version), '\n\n'.join(texts) or d.metadata.get('License-Expression') or d.metadata.get('License') or ''))
    parts.append(('Python %s' % sys.version.split()[0], open(os.path.join(sys.base_prefix, 'LICENSE.txt'), encoding='utf-8').read()))
    nuget = os.path.join(os.environ.get('NUGET_PACKAGES') or os.path.join(os.path.expanduser('~'), '.nuget', 'packages'))
    for f in sorted(glob.glob(os.path.join(nuget, 'eliot.uelib', '*', 'LICENSE'))[-1:]):
        parts.append(('UELib', open(f, encoding='utf-8').read()))
    empty = [n for n, t in parts if not t.strip()]
    if empty:
        sys.exit('No license text for %s' % ', '.join(empty))
    with open(os.path.join(BUILD, 'LICENSES.txt'), 'w', encoding='utf-8', newline='\n') as f:
        f.write('BLR SDK\n=======\n\n%s\n\n' % open(os.path.join(ROOT, 'LICENSE'), encoding='utf-8').read().strip())
        f.write('The BLR SDK contains these libraries. The System.* files of SDK/scripts are part of .NET, MIT license, Microsoft.\n')
        for n, t in parts:
            f.write('\n%s\n%s\n\n%s\n' % (n, '=' * len(n), t.strip()))


def files(editor: str) -> dict:
    """{path in the editor folder: file}"""
    out = {'Binaries/Win64/DINPUT8.dll': os.path.join(BUILD, 'loader', 'DINPUT8.dll'),
           'SDK/bin/BlrSdk.dll': os.path.join(BUILD, 'ui', 'BlrSdk.dll'),
           'SDK/README.md': os.path.join(ROOT, 'README.md'),
           'SDK/LICENSES.txt': os.path.join(BUILD, 'LICENSES.txt')}
    for folder, target in (('launcher', 'SDK'), ('scripts', 'SDK/scripts'), (os.path.join('service', 'blrsdk'), 'SDK/backend')):
        base = os.path.join(BUILD, folder)
        for d, _, names in os.walk(base):
            for n in names:
                rel = os.path.relpath(os.path.join(d, n), base).replace(os.sep, '/')
                if not n.endswith(SKIP) and not (folder == 'launcher' and n == 'BlrSdk.dll'):
                    out['%s/%s' % (target, rel)] = os.path.join(d, n)
    for f in CONTENT:
        name = 'FoxGame/Content/Packages/' + f
        if os.path.isfile(os.path.join(editor, name)):
            out[name] = os.path.join(editor, name)
        else:
            print('The editor has no', name)
    return out


def pack(editor: str, version: str) -> str:
    os.makedirs(DIST, exist_ok=True)
    path = os.path.join(DIST, 'BLR-SDK-%s.zip' % version)
    with zipfile.ZipFile(path + '.new', 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, f in sorted(files(editor).items()):
            z.write(f, name)
    os.replace(path + '.new', path)
    return path


if __name__ == '__main__':
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('--editor', default=os.path.join(os.path.dirname(ROOT), 'Blacklight Retribution Community Editor'))
    a.add_argument('--version', default='1.1.4r2-BETA')
    a.add_argument('--only', choices=('programs', 'service', 'zip'))
    o = a.parse_args()
    if o.only in (None, 'programs'):
        programs(o.editor)
    if o.only in (None, 'service'):
        service(o.version)
    licenses()
    p = pack(o.editor, o.version)
    print(p, '%.1f MB' % (os.path.getsize(p) / 1e6))
