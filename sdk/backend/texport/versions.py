"""The classes, properties and enum values of the editor and of both games, read from their script packages."""
from __future__ import annotations

import gzip
import json
import os
import struct

from .upk import Package

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'versions.json.gz')


def read(files) -> dict:
    classes, enums = {}, set()
    for f in files:
        p = Package.load(f, bulk=False)
        for i, e in enumerate(p.exports, 1):
            cls = p.class_of(e)
            if cls in ('Class', 'ScriptStruct'):
                own = classes.setdefault(p.obj_name(i), ['', []])
                own[0] = p.obj_name(e.super_ref) if e.super_ref else ''
            elif cls.endswith('Property') and e.outer > 0:
                owner = p.exports[e.outer - 1]
                if p.class_of(owner) in ('Class', 'ScriptStruct'):
                    classes.setdefault(p.obj_name(e.outer), ['', []])[1].append(p.obj_name(i))
            elif cls == 'Enum':
                n, = struct.unpack_from('<i', e.data, 16)
                enums.update(p.fname(e.data, 20 + 8 * i)[0] for i in range(n))
    return {'classes': classes, 'enums': sorted(enums)}


def build(files_of: dict, path: str = DATA) -> dict:
    d = {v: read(files) for v, files in files_of.items()}
    with gzip.open(path, 'wt', encoding='utf-8') as f:
        json.dump(d, f, separators=(',', ':'), sort_keys=True)
    return {v: (len(x['classes']), len(x['enums'])) for v, x in d.items()}


class Version:
    _all = None

    def __init__(self, name: str, path: str = DATA):
        if Version._all is None:
            with gzip.open(path, 'rt', encoding='utf-8') as f:
                Version._all = json.load(f)
        self.name, d = name, Version._all[name]
        self.classes, self.enums, self._props = d['classes'], set(d['enums']), {}

    def props(self, cls: str) -> set | None:
        """The properties of a class or struct with those of its parents. None when the version lacks the class."""
        if cls not in self.classes:
            return None
        if cls not in self._props:
            out, at, seen = set(), cls, set()
            while at in self.classes and at not in seen:
                seen.add(at)
                out.update(self.classes[at][1])
                at = self.classes[at][0]
            self._props[cls] = out
        return self._props[cls]

    def has_class(self, cls: str) -> bool:
        """The scripts do not show the classes that exist only in the engine code. These are the same in all versions."""
        return cls in self.classes or not any(cls in v['classes'] for v in Version._all.values())

    def has_prop(self, cls: str, name: str) -> bool:
        props = self.props(cls)
        return name in props if props is not None else self.has_class(cls)

    def has_enum_value(self, value: str) -> bool:
        return value in self.enums
