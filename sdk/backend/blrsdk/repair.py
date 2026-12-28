"""Finds and repairs packages of the editor that stop the editor when it loads them."""
from __future__ import annotations

import os
import shutil
import struct

from texport import native
from texport.upk import Package

from .build import BuildError

WRONG_POSITION = '%d objects hold a wrong file position. The editor stops when it loads them. Repair the package first.'


def _wrong(p: Package) -> list:
    """[(file offset, right value)] of the wrong positions, one list for each object."""
    out = []
    for e in p.exports:
        try:
            wrong = native.wrong_positions(p, e)
        except (ValueError, struct.error):      # an object of an older version of the engine
            continue
        if wrong:
            out.append([(e.old_offset + o, right) for o, right in wrong])
    return out


def problem(p: Package) -> str:
    n = len(_wrong(p))
    return WRONG_POSITION % n if n else ''


def repair(path: str, backup: str) -> dict:
    """Writes the right positions into a package. `backup`: the folder that gets the old file."""
    p = Package.load(path, bulk=False)
    wrong = _wrong(p)
    if not wrong:
        return {'objects': 0, 'backup': ''}
    with open(path, 'rb') as f:
        data = bytearray(f.read())
    if bytes(p.data) != bytes(data):
        raise BuildError('%s is compressed. Open it in the editor of its author and save it again.' % os.path.basename(path))
    for o, right in (x for w in wrong for x in w):
        struct.pack_into('<i', data, o, right)
    os.makedirs(backup, exist_ok=True)
    old = os.path.join(backup, os.path.basename(path))
    n = 1
    while os.path.exists(old):
        n += 1
        old = os.path.join(backup, '%s-%d%s' % (os.path.splitext(os.path.basename(path))[0], n, os.path.splitext(path)[1]))
    shutil.copy2(path, old)
    with open(path + '.new', 'wb') as f:
        f.write(data)
    try:
        os.replace(path + '.new', path)
    except OSError:
        os.remove(path + '.new')
        raise BuildError('Another program holds %s open. Close the editor and try again.' % os.path.basename(path)) from None
    return {'objects': len(wrong), 'backup': old}
