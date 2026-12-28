"""A search index of every object in the packages of a game or of the editor."""
from __future__ import annotations

import os
import sqlite3
import time

from texport.upk import Package

from . import repair
from .objects import full_path, is_asset

PACKAGES = ('.upk', '.fmap', '.u', '.umap')
SKIP = ('refshadercache', 'localshadercache', 'guidcache', 'globalpersistentcookerdata')
ROOTS = {'1.40': (('FoxGame', 'CookedPCConsole'), ('FoxGame', 'DLC')),
         '3.02': (('FoxGame', 'CookedPCConsole'),),
         'editor': (('FoxGame', 'Content'), ('Engine', 'Content'), ('FoxGame', 'Script'))}
LAYOUT = 3
MEMORY = ':memory:'


def packages(folder: str, source: str) -> list:
    """[(path below `folder`, size, time)] of every package of a game ('1.40', '3.02') or of the editor ('editor')."""
    out = []
    for parts in ROOTS[source]:
        for root, dirs, files in os.walk(os.path.join(folder, *parts)):
            dirs[:] = sorted(d for d in dirs if d.lower() != 'autosaves')
            for f in sorted(files, key=str.lower):
                stem, ext = os.path.splitext(f.lower())
                if ext in PACKAGES and not stem.startswith(SKIP):
                    p = os.path.join(root, f)
                    st = os.stat(p)
                    out.append((os.path.relpath(p, folder), st.st_size, int(st.st_mtime)))
    return out


class Index:
    def __init__(self, path: str):
        if path != MEMORY:
            os.makedirs(os.path.dirname(path), exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        if self.db.execute('pragma user_version').fetchone()[0] != LAYOUT:
            self.db.executescript('drop table if exists objects; drop table if exists packages; pragma user_version = %d' % LAYOUT)
        self.db.executescript('''
            create table if not exists packages(id integer primary key, file text unique, size int, time int, version int,
                                                exports int, problem text);
            create table if not exists objects(package int, idx int, path text, class text, size int, name text, asset int);
            create index if not exists objects_package on objects(package);
            create index if not exists objects_path on objects(path);
            create index if not exists objects_name on objects(name collate nocase);''')

    def refresh(self, folder: str, source: str, progress=print) -> dict:
        """Reads the packages that are new or changed since the last call."""
        t = time.time()
        have = {f: (i, s, m) for i, f, s, m in self.db.execute('select id, file, size, time from packages')}
        now = packages(folder, source)
        gone = set(have) - {f for f, _, _ in now}
        todo = [x for x in now if x[0] not in have or have[x[0]][1:] != x[1:]]
        for f in gone | {x[0] for x in todo if x[0] in have}:
            self.db.execute('delete from objects where package = ?', (have[f][0],))
            self.db.execute('delete from packages where id = ?', (have[f][0],))
        for n, (f, size, mtime) in enumerate(todo, 1):
            progress('Reading package %d of %d: %s' % (n, len(todo), f))
            self._add(os.path.join(folder, f), f, size, mtime, source == 'editor')
            if n % 20 == 0:
                self.db.commit()
        self.db.commit()
        n, = self.db.execute('select count(*) from objects').fetchone()
        return {'packages': len(now), 'read': len(todo), 'removed': len(gone), 'objects': n, 'seconds': round(time.time() - t)}

    def add(self, folder: str, file: str):
        """Reads one package below `folder`."""
        self._add(os.path.join(folder, file), file, 0, 0, False)

    def _add(self, path: str, rel: str, size: int, mtime: int, check: bool):
        problem, rows, version = '', [], 0
        try:
            p = Package.load(path, bulk=False)
            version = p.version
            for i, e in enumerate(p.exports, 1):
                rows.append((i, p.path_of(i), p.class_of(e), len(e.data), full_path(p, i, rel), int(is_asset(p, i))))
            if check:
                problem = repair.problem(p)
        except Exception as ex:  # The index lists a damaged package with its problem.
            problem = '%s: %s' % (type(ex).__name__, ex)
        cur = self.db.execute('insert into packages(file, size, time, version, exports, problem) values (?,?,?,?,?,?)',
                              (rel, size, mtime, version, len(rows), problem))
        self.db.executemany('insert into objects values (?,?,?,?,?,?,?)', ((cur.lastrowid,) + r for r in rows))

    def packages(self) -> list:
        return [dict(zip(('file', 'size', 'version', 'exports', 'problem'), r)) for r in self.db.execute(
            'select file, size, version, exports, problem from packages order by file collate nocase')]

    def with_class(self, cls: str) -> list:
        """The packages that hold an object of a class."""
        return [{'file': f} for f, in self.db.execute(
            'select distinct p.file from packages p join objects o on o.package = p.id where o.class = ? order by p.file', (cls,))]

    def search(self, text: str, classes=(), limit: int = 500, assets: bool = False) -> dict:
        """Objects whose path or package contains every word of `text`. `assets`: each asset one time, from the package
        that owns it or from the first package that has a copy."""
        where, args = [], []
        for w in text.split():
            where.append("(o.name like ? escape '~' or p.file like ? escape '~')")
            like = '%' + w.replace('~', '~~').replace('%', '~%').replace('_', '~_') + '%'
            args += [like, like]
        if classes:
            where.append('o.class in (%s)' % ','.join('?' * len(classes)))
            args += list(classes)
        group = ''
        if assets:
            where.append('o.asset = 1')
            group = ' group by o.name collate nocase, o.class'
        # The path of an object in its own package has no package name.
        best = "min((o.name = o.path) || (p.file not like '%.upk') || p.file)" if assets else "''"
        rows = self.db.execute('select p.file, o.idx, o.name, o.class, o.size, o.asset, ' + best
                               + ' from objects o join packages p on p.id = o.package'
                               + (' where ' + ' and '.join(where) if where else '') + group + ' limit ?', args + [limit + 1]).fetchall()
        return {'rows': [dict(zip(('file', 'index', 'path', 'class', 'size', 'asset'), r)) for r in rows[:limit]],
                'more': len(rows) > limit}

    def at(self, path: str, cls: str) -> list:
        """[(file, export index)] of the objects with this path and class."""
        return self.db.execute('select p.file, o.idx from objects o join packages p on p.id = o.package'
                               ' where o.path = ? and o.class = ? order by p.file', (path, cls)).fetchall()

    def name(self, file: str, index: int) -> str:
        """The full path of an object."""
        row = self.db.execute('select o.name from objects o join packages p on p.id = o.package where p.file = ? and o.idx = ?',
                              (file, index)).fetchone()
        return row[0] if row else ''

    def named(self, name: str, cls: str = '') -> list:
        """[(file, export index, class)] of the objects with the full path `name`. The package of that name comes first."""
        rows = self.db.execute('select p.file, o.idx, o.class from objects o join packages p on p.id = o.package'
                               ' where o.name = ? collate nocase and (? = \'\' or o.class = ?) order by p.file', (name, cls, cls)).fetchall()
        head = name.split('.')[0].lower()
        return sorted(rows, key=lambda r: (os.path.splitext(os.path.basename(r[0]))[0].lower() != head, not r[0].lower().endswith('.upk')))

    def classes(self) -> list:
        return [{'class': c, 'count': n, 'assets': a} for c, n, a in self.db.execute(
            'select class, count(*) n, sum(asset) from objects group by class order by n desc')]
