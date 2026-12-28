"""The decompiled script classes of a game or of the editor: one text file for each class, and a class list."""
from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile

from texport.upk import Package

LIST = 'classes.json'


class ScriptError(Exception):
    pass


def tool() -> str:
    base = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    for p in (('..', 'scripts'), ('scripts',), ('build', 'scripts')):
        f = os.path.normpath(os.path.join(base, *p, 'BlrScripts.exe'))
        if os.path.exists(f):
            return f
    raise ScriptError('BlrScripts.exe is missing. Install the SDK again.')


def unpack(path: str, out: str) -> str:
    """Writes the package without compression."""
    with open(path, 'rb') as f:
        raw = f.read()
    o = 12
    n, = struct.unpack_from('<i', raw, o)
    o += 4 + (n if n >= 0 else -2 * n)
    flags = o
    o += 32 + 12 + 4 + 16
    gens, = struct.unpack_from('<i', raw, o)
    o += 4 + 12 * gens + 8
    comp, chunks = struct.unpack_from('<II', raw, o)
    if not chunks:
        shutil.copyfile(path, out)
        return out
    names, = struct.unpack_from('<I', raw, flags + 8)
    data = Package.load(path, bulk=False).data
    # The table of the chunks goes away, and the rest of the header moves up to it.
    head = raw[:o] + struct.pack('<II', 0, 0) + raw[o + 8 + 16 * chunks:]
    head = bytearray(head[:names])
    old, = struct.unpack_from('<I', raw, flags)
    struct.pack_into('<I', head, flags, old & ~0x02000000)
    with open(out, 'wb') as f:
        f.write(head)
        f.write(data[names:])
    return out


def decompile(files, folder: str, progress=print) -> dict:
    """Decompiles every class of `files` into `folder` and writes the class list."""
    os.makedirs(folder, exist_ok=True)
    classes, errors = [], []
    with tempfile.TemporaryDirectory(prefix='blrsdk') as tmp:
        for n, f in enumerate(files, 1):
            name = os.path.splitext(os.path.basename(f))[0]
            progress('Decompiling %d of %d: %s' % (n, len(files), name))
            r = subprocess.run([tool(), folder, unpack(f, os.path.join(tmp, name + '.upk'))], capture_output=True, text=True,
                               encoding='utf-8', errors='replace', creationflags=subprocess.CREATE_NO_WINDOW)
            os.remove(os.path.join(tmp, name + '.upk'))
            for ln in r.stdout.splitlines():
                p = ln.split('\t')
                if len(p) != 4:
                    continue
                if p[0] == 'class':
                    classes.append({'package': p[1], 'name': p[2], 'super': p[3]})
                else:
                    errors.append(' '.join(p[1:]))
            if not r.stdout.strip() and r.returncode:
                errors.append('%s: %s' % (name, r.stderr.strip()[-300:]))
    with open(os.path.join(folder, LIST), 'w', encoding='utf-8') as f:
        json.dump({'classes': classes, 'errors': errors}, f, indent=0)
    return {'classes': len(classes), 'errors': errors, 'folder': folder}


def listing(folder: str) -> dict:
    try:
        with open(os.path.join(folder, LIST), encoding='utf-8') as f:
            return json.load(f)
    except OSError:
        return {'classes': [], 'errors': []}


def source(folder: str, package: str, name: str) -> str:
    path = os.path.join(folder, package, name + '.uc')
    if os.path.dirname(os.path.dirname(os.path.abspath(path))) != os.path.abspath(folder) or not os.path.exists(path):
        raise ScriptError('There is no class %s.%s.' % (package, name))
    with open(path, encoding='utf-8') as f:
        return f.read()


def search(folder: str, text: str, limit: int = 300, regex: bool = False) -> dict:
    """Lines that contain `text`, in every class."""
    want = re.compile(text if regex else re.escape(text), re.I)
    out = []
    for c in listing(folder)['classes']:
        path = os.path.join(folder, c['package'], c['name'] + '.uc')
        if not os.path.exists(path):
            continue
        with open(path, encoding='utf-8') as f:
            for n, ln in enumerate(f, 1):
                if want.search(ln):
                    out.append({'package': c['package'], 'name': c['name'], 'line': n, 'text': ln.strip()[:300]})
                    if len(out) >= limit:
                        return {'rows': out, 'more': True}
    return {'rows': out, 'more': False}


def compare(a: str, b: str, package: str, name: str) -> str:
    """The difference of one class between two versions, as a unified diff."""
    import difflib
    pick = {}
    for folder in (a, b):
        hit = [c for c in listing(folder)['classes'] if c['name'].lower() == name.lower()]
        hit = [c for c in hit if c['package'].lower() == package.lower()] or hit
        pick[folder] = source(folder, hit[0]['package'], hit[0]['name']).splitlines() if hit else []
    return '\n'.join(difflib.unified_diff(pick[a], pick[b], os.path.basename(a), os.path.basename(b), lineterm='', n=3))
