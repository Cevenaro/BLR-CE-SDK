"""The 1.40 class schema (properties per class, enum values) taken from the decompiled 1.40 scripts."""
from __future__ import annotations

import gzip
import json
import os

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'schema140.json.gz')


class Schema:
    def __init__(self, path: str = PATH):
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            raw = json.load(f)
        self.classes = raw['classes']
        self.enums = {k: set(v) for k, v in raw['enums'].items()}
        self._props: dict[str, set] = {}

    def props(self, cls: str) -> set | None:
        if cls in self._props:
            return self._props[cls]
        if cls not in self.classes:
            return None
        out, cur, seen = set(), cls, set()
        while cur and cur in self.classes and cur not in seen:
            seen.add(cur)
            out |= set(self.classes[cur]['props'])
            cur = self.classes[cur]['super']
        self._props[cls] = out
        return out

    def has_prop(self, cls: str, name: str) -> bool:
        props = self.props(cls)
        return True if props is None else name in props

    def has_enum_value(self, value: str) -> bool:
        return any(value in vals for vals in self.enums.values())
