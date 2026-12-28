"""Wwise sounds: reads the sound banks of both games and builds a 1.40 bank from the sounds of 3.02.

3.02 keeps its banks (bank version 88) in AK_PACK_WIN_*.pck. 1.40 has one <bank>.bnk (version 62) for each bank."""
from __future__ import annotations

import collections
import glob
import math
import mmap
import os
import struct

from .net140 import tag_start
from .port import OBJ_FLAGS
from .upk import Export, Package, Prop, fstring

STATE, SOUND, ACTION, EVENT, RANSEQ, SWITCH, MIXER, LAYER, ATTENUATION = 1, 2, 3, 4, 5, 6, 7, 9, 14
NODES = (SOUND, RANSEQ, SWITCH, MIXER, LAYER)
PLAY, STOP, PAUSE, RESUME = 0x0403, 0x0103, 0x0203, 0x0303
VOLUME, LOOP_62, LOOP_88 = 0x00, 0x06, 0x07
PCM = 0x00010001
MASTER_140 = 0x115110F4
# The buses of the 3.02 level sounds and the buses that the 1.40 level banks use for the same sounds.
BUS_140 = {0x0D58C0C4: 0x35418524, 0xFC35AF89: 0x3F23FB16}
# 1.40 plays the same sound louder than 3.02.
GAIN_140 = -8.0
# The banks of the game itself. Another player does not have the bank of a mod.
STOCK_140 = frozenset('''
    a_td2_test align captureflag common controlpoint detonate hack init sb_barricade sb_com_foley sb_dlc_5 sb_elevator
    sb_hardsuit sb_inter_music sb_lobby001 sb_lobby002 sb_lvl_alley sb_lvl_centre sb_lvl_d sb_lvl_deadlock
    sb_lvl_dropzone2 sb_lvl_evac sb_lvl_hanger sb_lvl_heavymetal sb_lvl_hvymtl_cat sb_lvl_level_c sb_lvl_metro
    sb_lvl_netwar sb_lvl_nuken sb_lvl_piledriver sb_lvl_safehold sb_lvl_seaport sb_lvl_shelter sb_lvl_slumlord
    sb_lvl_training sb_lvl_trench sb_lvl_vertigo sb_lvl_vortex sb_menu sb_music002 sb_music_003 sb_music_004 sb_music_005
    sb_music_helodeck sb_music_netwar sb_music_netwar_intro sb_music_os_centre sb_music_seaport sb_music_seige_adapt
    sb_music_seige_intro sb_onslaught sb_ranked_lobby sb_seige sb_trainabove sb_ui sb_unlock sb_vertigomusic sb_weaponbank
'''.split())
INSIDE, OUTSIDE = ('Inside', 'Indoor', 'Indoors', 'Interior'), ('Outside', 'Outdoor', 'Outdoors', 'Exterior')


def wwise_id(name: str) -> int:
    h = 2166136261
    for c in name.lower().encode('latin-1', 'replace'):
        h = (h * 16777619) & 0xFFFFFFFF ^ c
    return h


def f32(v: float) -> float:
    return struct.unpack('<f', struct.pack('<f', v))[0]


def chunks(d, at: int = 0, end: int = 0) -> dict:
    """{tag: (offset, size)} of a bank"""
    out, end = {}, end or len(d)
    while at + 8 <= end:
        size, = struct.unpack_from('<I', d, at + 4)
        out[bytes(d[at:at + 4])] = (at + 8, size)
        at += 8 + size
    return out


def objects(d, at: int) -> dict:
    """{object id: (type, body)} of a HIRC chunk, in file order"""
    n, = struct.unpack_from('<I', d, at)
    out, q = {}, at + 4
    for _ in range(n):
        t, size, oid = struct.unpack_from('<BII', d, q)
        out[oid] = (t, bytes(d[q + 5:q + 5 + size]))
        q += 5 + size
    return out


class Banks140:
    """The sound banks in a 1.40 game folder."""

    def __init__(self, cooked: str):
        self.events, self.attenuations, self.groups = {}, {}, b''
        for f in sorted(glob.glob(os.path.join(cooked, '*.bnk'))):
            with open(f, 'rb') as h:
                d = h.read()
            c = chunks(d)
            objs = objects(d, c[b'HIRC'][0]) if b'HIRC' in c else {}
            name = os.path.splitext(os.path.basename(f))[0].lower()
            self.events[name] = {i for i, (t, _) in objs.items() if t == EVENT}
            for i, (t, b) in objs.items():
                if t == ATTENUATION:
                    self.attenuations.setdefault(i, b[4:])
            if name == 'init' and b'STMG' in c:
                self.groups = d[c[b'STMG'][0]:sum(c[b'STMG'])]

    def has(self, bank: str, event: str) -> bool:
        """The game has the event. The bank of a mod counts only for the sounds of that mod."""
        i = wwise_id(event)
        return i in self.events.get(bank.lower(), ()) or any(i in ev for b, ev in self.events.items() if b in STOCK_140)

    def has_group(self, group: int) -> bool:
        """A node with a state group that the Init bank does not define does not play."""
        return struct.pack('<I', group) in self.groups


class Packs302:
    """The sound packs in a 3.02 game folder."""

    def __init__(self, cooked: str):
        self.banks, self.streams, self.loaded = {}, {}, {}
        for f in sorted(glob.glob(os.path.join(cooked, 'AK_PACK_WIN_*.pck'))):
            with open(f, 'rb') as h:
                head = h.read(28)
                tag, _, version, languages, banks, streams, _ = struct.unpack('<4s6I', head)
                if tag != b'AKPK' or version != 1:
                    raise ValueError('%s is not a sound pack that the SDK knows' % f)
                h.seek(28 + languages)
                for table, size in ((self.banks, banks), (self.streams, streams)):
                    d = h.read(size)
                    for k in range(struct.unpack_from('<I', d)[0]):
                        i, block, length, first, _ = struct.unpack_from('<5I', d, 4 + 20 * k)
                        table.setdefault(i, (f, first * block, length))

    def _read(self, entry: tuple) -> bytes:
        f, at, size = entry
        with open(f, 'rb') as h, mmap.mmap(h.fileno(), 0, access=mmap.ACCESS_READ) as m:
            return m[at:at + size]

    def bank(self, i: int) -> tuple:
        """(objects, {media id: (offset, size)}, bank data, offset of the media) of a bank"""
        if i not in self.loaded:
            d = self._read(self.banks[i])
            c = chunks(d)
            media = {}
            if b'DIDX' in c:
                at, size = c[b'DIDX']
                for k in range(at, at + size - 11, 12):
                    m, o, n = struct.unpack_from('<III', d, k)
                    media[m] = (o, n)
            self.loaded[i] = (objects(d, c[b'HIRC'][0]) if b'HIRC' in c else {}, media, d, c.get(b'DATA', (0, 0))[0])
        return self.loaded[i]

    def stream(self, i: int) -> bytes | None:
        return self._read(self.streams[i]) if i in self.streams else None

    def find(self, bank: str, event: str) -> int:
        """The id of the bank that holds an event, 0 when no bank has it"""
        e, own = wwise_id(event), wwise_id(bank)
        for i in ([own] if own in self.banks else []) + [i for i in self.banks if i != own]:
            if self.bank(i)[0].get(e, (0,))[0] == EVENT:
                return i
        return 0


# Version 88 objects

def node(t: int, body: bytes) -> tuple:
    """Bus, parent id, {property: 4 bytes} and the offset after the properties of a sound, a container or a mixer."""
    start = 4
    if t == SOUND:
        plugin, stream = struct.unpack_from('<II', body, 4)
        start = 21 if stream == 1 else 29       # a sound that only streams has no offset and no size
        if plugin & 0xF == 2:
            start += 4 + struct.unpack_from('<I', body, start)[0]
    effects = body[start + 1]
    at = start + 2 + (1 + 7 * effects if effects else 0)
    bus, parent = struct.unpack_from('<II', body, at)
    n = body[at + 10]
    ids, values = body[at + 11:at + 11 + n], body[at + 11 + n:at + 11 + 5 * n]
    return bus, parent, {p: values[4 * k:4 * k + 4] for k, p in enumerate(ids)}, at + 11 + 5 * n


def positioning(t: int, body: bytes) -> tuple:
    """(the node has its own positioning, it is 3D, the attenuation id)"""
    end = node(t, body)[3]
    p = end + 1 + 9 * body[end]
    if not body[p]:
        return False, False, 0
    is_2d, is_3d = body[p + 1], body[p + 2]
    q = p + 3 + (1 if is_2d else 0)
    return True, bool(is_3d), struct.unpack_from('<I', body, q + 4)[0] if is_3d else 0


def state_chunk(body: bytes, states: set) -> bytes | None:
    """The state chunk of a node with one state group and one state. Version 62 has the same layout."""
    for q in range(15, len(body) - 3):
        if struct.unpack_from('<I', body, q)[0] in states:
            if struct.unpack_from('<I', body, q - 15)[0] == 1 and struct.unpack_from('<H', body, q - 6)[0] == 1:
                return body[q - 15:q + 4]
    return None


def children(body: bytes, objs: dict, types: set) -> list:
    """The child list of a container: the last list of ids that all name objects of `types`."""
    best, o = [], 4
    while o <= len(body) - 8:
        n, = struct.unpack_from('<I', body, o)
        end = o + 4 + 4 * n
        if 1 <= n <= 255 and end <= len(body):
            ids = struct.unpack_from('<%dI' % n, body, o + 4)
            if all(i in objs and objs[i][0] in types for i in ids):
                best, o = list(ids), end
                continue
        o += 1
    return best


# Version 62 objects

def pack(t: int, body: bytes) -> bytes:
    return struct.pack('<BI', t, len(body)) + body


def node_params(props: dict, attenuation: int) -> bytes:
    ids = sorted(props)
    out = b'\0\0' + bytes([len(ids)]) + bytes(ids) + b''.join(struct.pack('<f', props[i]) for i in ids) + b'\0'
    if attenuation:
        return out + bytes.fromhex('010103000000') + struct.pack('<I', attenuation) + b'\1\1' + bytes(15)
    return out + bytes(16)


def attenuation_62(body: bytes) -> bytes:
    """A version 88 attenuation without the id. Version 88 keeps the points of a dB curve as a share of -96.3 dB."""
    b = bytearray(body)
    p = 6 + (16 if b[0] else 0)
    count = b[p]
    p += 1
    for _ in range(count):
        scaling, size = b[p], struct.unpack_from('<H', b, p + 1)[0]
        p += 3
        for _ in range(size):
            if scaling == 2:
                struct.pack_into('<f', b, p + 4, struct.unpack_from('<f', b, p + 4)[0] * 96.3)
            p += 12
    return bytes(b)


def pcm_62(d: bytes) -> bytes:
    """An uncompressed sound with the header that 1.40 reads."""
    c = chunks(d, 12)
    (at, size), (start, length) = c[b'fmt '], c[b'data']
    form, channels, rate, _, _, bits = struct.unpack_from('<HHIIHH', d, at)
    align = channels * bits // 8
    if form != 0xFFFE or bits not in (8, 16) or channels not in (1, 2):
        return d
    head = struct.pack('<HHIIHHHHHH', 0xFFFE, channels, rate, rate * align, align, bits, 6, 0x18, 3 if channels == 2 else 4, 0)
    body = b'WAVEfmt ' + struct.pack('<I', len(head)) + head + b'JUNK\4\0\0\0\0\0\0\0' + b'data' + struct.pack('<I', length)
    body += d[start:start + length] + b'\0' * (length & 1)
    return b'RIFF' + struct.pack('<I', len(body)) + body


class BankBuilder:
    """Builds one 1.40 bank with some events of a 3.02 bank."""

    def __init__(self, packs: Packs302, target: Banks140, source: int, name: str, events=None, gain: float = GAIN_140, log=print):
        self.packs, self.target, self.name, self.gain, self.log = packs, target, name, gain, log
        self.objs, self.media, self.data, self.data_at = packs.bank(source)
        self.events = {i for i, (t, _) in self.objs.items() if t == EVENT and (events is None or i in events)}
        self.id = wwise_id(name)
        self.states = {i for i, (t, _) in self.objs.items() if t == STATE}
        self.known = {wwise_id(n): x for x in ('Inside', 'Outside') for n in (INSIDE if x == 'Inside' else OUTSIDE)}
        self.lost = {}

    def build(self) -> bytes:
        # The first run finds the media that the events use. Their sizes give the offsets for the second run.
        self.place = collections.defaultdict(lambda: (0, 0))
        self._objects()
        blobs, at = [], 0
        order = [m for m in self.media if m in self.used] + [m for m in self.used if m not in self.media]
        for m in order:
            at += -at % 16
            d = self._media(m)
            blobs.append((m, at, d))
            at += len(d)
        didx = b''.join(struct.pack('<III', m, o, len(d)) for m, o, d in blobs)
        data = bytearray(at)
        for _, o, d in blobs:
            data[o:o + len(d)] = d
        head = b'BKHD' + struct.pack('<IIIII', 16, 62, self.id, 0, 0) + b'DIDX' + struct.pack('<I', len(didx)) + didx
        self.place = {m: (len(head) + 8 + o, len(d)) for m, o, d in blobs}
        objs = self._objects()
        hirc = struct.pack('<I', len(objs)) + b''.join(objs)
        name = self.name.encode('ascii')
        stid = struct.pack('<IIIB', 1, 1, self.id, len(name)) + name
        return b''.join([head, b'DATA', struct.pack('<I', len(data)), bytes(data), b'HIRC', struct.pack('<I', len(hirc)), hirc,
                         b'STID', struct.pack('<I', len(stid)), stid])

    def _media(self, m: int) -> bytes:
        stream, plugin = self.used[m]
        if stream:
            d = self.packs.stream(m)
        else:
            o, n = self.media[m]
            d = self.data[self.data_at + o:self.data_at + o + n]
        return pcm_62(d) if plugin == PCM else d

    def lose(self, what: str, i: int):
        self.lost.setdefault((what, i))

    def _objects(self) -> list:
        self.sounds, self.containers, self.attenuations, self.used_states, self.used, self.made = [], [], {}, {}, {}, set()
        actions, events = [], []
        for eid in sorted(self.events):
            b, done = self.objs[eid][1], []
            for k in range(struct.unpack_from('<I', b, 4)[0]):
                aid, = struct.unpack_from('<I', b, 8 + 4 * k)
                if self.objs.get(aid, (0,))[0] != ACTION:
                    continue
                kind, target = struct.unpack_from('<HI', self.objs[aid][1], 4)
                play = kind in (PLAY, RESUME)
                if not play and kind not in (STOP, PAUSE):
                    self.lose('an action that is not Play or Stop', aid)
                    continue
                for j, t in enumerate(self._targets(target) if play else [target]):
                    new = (aid + 0x1000 * j) & 0xFFFFFFFF
                    actions.append(pack(ACTION, struct.pack('<IHIBBBI', new, PLAY if play else STOP, t, 0, 0, 4, self.id if play else 0)))
                    done.append(new)
            if done:
                events.append(pack(EVENT, struct.pack('<%dI' % (2 + len(done)), eid, len(done), *done)))
        self.made_events = len(events)
        return [pack(ATTENUATION, struct.pack('<I', a) + b) for a, b in sorted(self.attenuations.items())] + [
            pack(STATE, b) for _, b in sorted(self.used_states.items())] + self.sounds + self.containers + actions + events

    def _chain(self, oid: int):
        """An object with every parent"""
        seen = set()
        while oid not in seen and self.objs.get(oid, (0,))[0] in NODES:
            seen.add(oid)
            yield oid
            oid = node(*self.objs[oid])[1]

    def _volume(self, oid: int) -> float:
        v = node(*self.objs[oid])[2].get(VOLUME)
        return struct.unpack('<f', v)[0] if v else 0.0

    def _top(self, oid: int) -> tuple:
        """The 1.40 bus of an object without a parent, and the volumes of all the 3.02 parents together."""
        db, bus = 0.0, 0
        for x in self._chain(oid):
            db += self._volume(x)
            bus = bus or node(*self.objs[x])[0]
        return BUS_140.get(bus, MASTER_140), f32(round(db, 3))

    def _attenuation(self, oid: int) -> int:
        for x in self._chain(oid):
            own, is_3d, a = positioning(*self.objs[x])
            if not own:
                continue
            if not is_3d or self.objs.get(a, (0,))[0] != ATTENUATION:
                return 0
            new = wwise_id('port302_%08x' % a)
            self.attenuations[new] = attenuation_62(self.objs[a][1][4:])
            return new
        return 0

    def _with_states(self, body: bytes, oid: int, end: int) -> bytes:
        """`body` with the states of the nearest parent that has them, in the state group Area of 1.40."""
        for x in self._chain(oid):
            c = state_chunk(self.objs[x][1], self.states)
            if c is None:
                continue
            group, = struct.unpack_from('<I', c, 4)
            state, inst = struct.unpack_from('<II', c, 11)
            values = self.objs[inst][1]
            if not self.target.has_group(group):
                if state not in self.known:
                    self.lose('a state that 1.40 does not have', state)
                    return body
                c = c[:4] + struct.pack('<I', wwise_id('Area')) + c[8:11] + struct.pack('<I', wwise_id(self.known[state])) + c[15:]
            if any(p > 3 for p in values[5:5 + values[4]]):
                self.lose('a state with a property that 1.40 does not have', inst)
                return body
            self.used_states[inst] = values
            return body[:end - 6] + c + body[end - 2:]
        return body

    def _sound(self, oid: int, parent: int = 0) -> bool:
        if oid in self.made:
            return True
        b = self.objs[oid][1]
        plugin, stream, media = struct.unpack_from('<III', b, 4)
        if plugin & 0xF != 1 or not (media in self.packs.streams if stream else media in self.media):
            self.lose('a sound without a file', oid)
            return False
        self.used[media] = stream, plugin
        at, size = self.place[media]
        props = node(SOUND, b)[2]
        loop = props.get(LOOP_88)
        bus, db = (0, self._volume(oid)) if parent else self._top(oid)
        own = {VOLUME: db + self.gain} if db or self.gain else {}
        if loop is not None and struct.unpack('<i', loop)[0] == 0:
            own[LOOP_62] = 0.0
        body = struct.pack('<IIIIIIIBBBII', oid, plugin, 0, media, self.id, at, size, 0, 0, 0, bus, parent)
        body += node_params(own, 0 if parent else self._attenuation(oid))
        self.sounds.append(pack(SOUND, body if parent else self._with_states(body, oid, len(body))))
        self.made.add(oid)
        return True

    def _targets(self, oid: int, depth: int = 0) -> list:
        """The objects that a Play action starts. A layer container becomes one action for each child."""
        t, b = self.objs.get(oid, (0, b''))
        if t == SOUND:
            return [oid] if self._sound(oid) else []
        if t == LAYER and depth < 7:
            return [x for c in children(b, self.objs, {SOUND, RANSEQ, LAYER}) for x in self._targets(c, depth + 1)]
        if t == RANSEQ:
            return [oid] if self._container(oid, 0, depth) else []
        self.lose('an object of type %d' % t, oid)
        return []

    def _container(self, oid: int, parent: int, depth: int) -> bool:
        """A random or sequence container with its sounds and containers"""
        if oid in self.made:
            return True
        if depth > 6:
            return False
        kids = [c for c in children(self.objs[oid][1], self.objs, {SOUND, RANSEQ})
                if (self._sound(c, oid) if self.objs[c][0] == SOUND else self._container(c, oid, depth + 1))]
        if not kids:
            return False
        bus, db = (0, self._volume(oid)) if parent else self._top(oid)
        body = struct.pack('<IBBII', oid, 0, 0, bus, parent) + node_params({VOLUME: db} if db else {}, 0 if parent else self._attenuation(oid))
        end = len(body)
        kids.sort()
        body += struct.pack('<HfffHBBBBBBBB', 1, 1000.0, 0.0, 0.0, 1, 0, 0, 0, 0, 1, 0, 0, 1)
        body += struct.pack('<%dI' % (1 + len(kids)), len(kids), *kids) + struct.pack('<H', len(kids))
        body += b''.join(struct.pack('<Ii', c, 50000) for c in kids)
        self.containers.append(pack(RANSEQ, body if parent else self._with_states(body, oid, end)))
        self.made.add(oid)
        return True


# Packages

def text(value: bytes) -> str:
    n, = struct.unpack_from('<i', value)
    return value[4:3 + n].decode('latin-1') if n > 0 else value[4:2 - 2 * n].decode('utf-16-le') if n < 0 else ''


def properties(p: Package, e: Export) -> tuple:
    start = tag_start(p, e.data)
    props, end = p.props(e.data, start)
    return start, props, end


def rename(p: Package, e: Export, name: str):
    i, e.name_num = struct.unpack('<ii', p.name_ref(name))
    e.name = p.names[i][0]


def load_with_package(p: Package, e: Export):
    """Removes the setting of a bank object that leaves its load to Kismet."""
    start, props, end = properties(p, e)
    e.data = e.data[:start] + p.write_props([q for q in props if q.name != 'AutoLoad']) + e.data[end:]


def world_box(p: Package, i: int) -> tuple | None:
    """The lowest and the highest corner of a volume actor in the world"""
    values = {q.name: q.value for q in properties(p, p.exports[i - 1])[1]}
    points = []
    r = struct.unpack('<i', values.get('BrushComponent', bytes(4)))[0]
    if r > 0:
        shape = next((q.value for q in properties(p, p.exports[r - 1])[1] if q.name == 'BrushAggGeom'), None)
        convex = next((q.value for q in p.props(shape, 0)[0] if q.name == 'ConvexElems'), bytes(4)) if shape else bytes(4)
        at = 4
        for _ in range(struct.unpack_from('<i', convex)[0]):
            props, at = p.props(convex, at)
            d = next((q.value for q in props if q.name == 'VertexData'), bytes(4))
            points += [struct.unpack_from('<3f', d, 4 + 12 * k) for k in range(struct.unpack_from('<i', d)[0])]
    r = struct.unpack('<i', values.get('Brush', bytes(4)))[0]
    if not points and r > 0:
        e = p.exports[r - 1]
        x, y, z, a, b, c = struct.unpack_from('<6f', e.data, properties(p, e)[2])
        points = [(x + i * a, y + j * b, z + k * c) for i in (-1, 1) for j in (-1, 1) for k in (-1, 1)]
    if not points:
        return None
    place, pivot = (struct.unpack('<3f', values.get(n, bytes(12))) for n in ('Location', 'PrePivot'))
    scale = struct.unpack('<3f', values['DrawScale3D']) if 'DrawScale3D' in values else (1, 1, 1)
    size = struct.unpack('<f', values['DrawScale'])[0] if 'DrawScale' in values else 1
    turn = [a * math.pi / 32768 for a in struct.unpack('<3i', values.get('Rotation', bytes(12)))]
    (sp, sy, sr), (cp, cy, cr) = map(math.sin, turn), map(math.cos, turn)
    axes = ((cp * cy, cp * sy, sp), (sr * sp * cy - cr * sy, sr * sp * sy + cr * cy, -sr * cp),
            (-(cr * sp * cy + sr * sy), cy * sr - cr * sp * sy, cr * cp))
    points = [[(q[k] - pivot[k]) * scale[k] * size for k in range(3)] for q in points]
    points = [[place[k] + sum(q[a] * axes[a][k] for a in range(3)) for k in range(3)] for q in points]
    return [min(q[k] for q in points) for k in range(3)], [max(q[k] for q in points) for k in range(3)]


def order_volumes(p: Package) -> bool:
    """1.40 uses the first sound volume in the actor list that holds the listener. Puts each volume after the volumes inside
    it, and returns True when the order changed."""
    level = next((e for e in p.exports if p.class_of(e) == 'Level'), None)
    if not level:
        return False
    at = properties(p, level)[2] + 4
    n, = struct.unpack_from('<i', level.data, at)
    refs = list(struct.unpack_from('<%di' % n, level.data, at + 4))
    slots = [k for k, r in enumerate(refs) if r > 0 and p.class_of(p.exports[r - 1]) == 'AkEnvironmentalVolume']
    boxes = {refs[k]: world_box(p, refs[k]) for k in slots}

    def holds(a, b):
        a, b = boxes[a], boxes[b]
        return a and b and a != b and all(a[0][k] <= b[0][k] + 1 and a[1][k] >= b[1][k] - 1 for k in range(3))
    left, out = [refs[k] for k in slots], []
    while left:
        v = next((v for v in left if not any(holds(v, w) and not holds(w, v) for w in left)), left[0])
        left.remove(v)
        out.append(v)
    moved = out != [refs[k] for k in slots]
    for k, v in zip(slots, out):
        refs[k] = v
    level.data = level.data[:at + 4] + struct.pack('<%di' % n, *refs) + level.data[at + 4 + 4 * n:]
    return moved


class Sounds:
    """The sounds of one map or one package for a game: finds the events that no bank of the game has, and for 1.40 builds
    banks with them."""

    def __init__(self, target: str, cooked140: str, cooked302: str, name: str, log=print):
        self.target, self.name, self.log = target, name, log
        self.packs = Packs302(cooked302) if cooked302 else None
        self.banks = Banks140(cooked140) if target == '1.40' else None
        self.wanted = {}                        # {(3.02 bank id, name of the new bank): {event id: name}, or None for all}
        self.missing, self.report = set(), []

    def can(self, cls: str, path: str) -> bool:
        """The target can play a sound that comes from another game."""
        name = path.rpartition('.')[2]
        if self.banks and (self.banks.has('', name) if cls == 'AkEvent' else name.lower() in self.banks.events):
            return True
        return bool(self.packs) and (bool(self.packs.find('', name)) if cls == 'AkEvent' else wwise_id(name) in self.packs.banks)

    def fix(self, p: Package, where: str):
        """Points the events that 1.40 lacks at a new bank, and orders the sound volumes."""
        found = collections.defaultdict(list)   # {bank reference: [(event export, name)]}
        for i, e in enumerate(p.exports, 1):
            if p.class_of(e) == 'AkEvent' and not e.name.startswith('Default__'):
                bank = next((struct.unpack('<i', q.value)[0] for q in properties(p, e)[1] if q.name == 'RequiredBank'), 0)
                found[bank].append((e, p.obj_name(i)))
        self._whole_banks(p, found)
        for bank, events in found.items():
            name = p.obj_name(bank) if bank else ''
            new = collections.defaultdict(list)
            for e, event in events:
                if self.banks and self.banks.has(name, event):
                    continue
                source = self.packs.find(name, event) if self.packs else 0
                if not source:
                    self.missing.add(event)
                elif self.banks:
                    new[source].append((e, event))
            for source, items in new.items():
                self._move(p, bank, name or 'SB', source, items, len(items) == len(events))
        if self.banks:
            states = self._states(p)
            if states:
                self.report.append('%s: %d Kismet states now use the state group Area' % (where, states))
            if order_volumes(p):
                self.report.append('%s: the sound volumes around other volumes are now last in the list, because 1.40 uses the '
                                   'first volume around the player' % where)

    def _whole_banks(self, p: Package, found: dict):
        """A bank without an event in the package gets all the sounds of the 3.02 bank."""
        if not self.banks or not self.packs:
            return
        for i, e in enumerate(p.exports, 1):
            name = p.obj_name(i)
            if p.class_of(e) == 'AkBank' and i not in found and name.lower() not in self.banks.events and wwise_id(name) in self.packs.banks:
                self.wanted[wwise_id(name), self._new_name(name)] = None
                rename(p, e, self._new_name(name))
                load_with_package(p, e)

    def _new_name(self, bank: str) -> str:
        return '%s_%s' % (bank, self.name)

    def _move(self, p: Package, bank: int, name: str, source: int, items: list, all_of_them: bool):
        new = self._new_name(name)
        if wwise_id(name) != source and (source, new) not in self.wanted and any(n == new for _, n in self.wanted):
            new += '_%08x' % source
        want = self.wanted.setdefault((source, new), {})
        if want is not None:
            want.update({wwise_id(event): event for _, event in items})
        if bank > 0 and all_of_them:
            rename(p, p.exports[bank - 1], new)
            if not any(p.class_of(e) == 'Level' for e in p.exports):
                load_with_package(p, p.exports[bank - 1])       # no Kismet comes with single sounds
            return
        e = Export(p.import_path('Core', 'Class', 'AkAudio.AkBank'), 0, p.exports[bank - 1].outer if bank > 0 else 0, '', 0, 0,
                   OBJ_FLAGS, 0, [], b'\0' * 16, 0, struct.pack('<i', -1) + p.write_props([]))
        rename(p, e, new)
        p.exports.append(e)
        p.depends.append([])
        ref = struct.pack('<i', len(p.exports))
        for e, _ in items:
            start, props, end = properties(p, e)
            props = [q for q in props if q.name != 'RequiredBank'] + [Prop('RequiredBank', 'ObjectProperty', 0, ref)]
            e.data = e.data[:start] + p.write_props(props) + e.data[end:]

    def _states(self, p: Package) -> int:
        n = 0
        for e in p.exports:
            if p.class_of(e) != 'SeqAct_AkSetState':
                continue
            start, props, end = properties(p, e)
            values = {q.name: q for q in props}
            group, state = values.get('StateGroup'), values.get('State')
            if not group or not state or self.banks.has_group(wwise_id(text(group.value))):
                continue
            new = next((x[0] for x in (INSIDE, OUTSIDE) if text(state.value).lower() in [y.lower() for y in x]), '')
            if new:
                group.value, state.value = fstring('Area'), fstring(new)
                e.data = e.data[:start] + p.write_props(props) + e.data[end:]
                n += 1
        return n

    def write(self, folder: str) -> dict:
        """Builds the new banks. {name: file}"""
        out = {}
        for (source, name), events in sorted(self.wanted.items(), key=lambda x: x[0][1]):
            b = BankBuilder(self.packs, self.banks, source, name, set(events) if events is not None else None)
            d = b.build()
            have = {i for i, (t, _) in objects(d, chunks(d)[b'HIRC'][0]).items() if t == EVENT}
            silent = [x for i, x in (events or {}).items() if i not in have]
            self.missing.update(silent)
            os.makedirs(folder, exist_ok=True)
            out[name] = os.path.join(folder, name + '.bnk')
            with open(out[name], 'wb') as f:
                f.write(d)
            self.report.append('New sound bank %s with %d sounds of 3.02, %g dB quieter, because 1.40 plays them louder' % (
                name, len(have), -b.gain))
            for what, n in collections.Counter(w for w, _ in b.lost).items():
                self.report.append('%s: left out %s (%d times)' % (name, what, n))
        return out

    def hints(self) -> list:
        if not self.missing:
            return []
        names = sorted(self.missing)
        return ['%s has no sound for %d sound events: %s%s' % (self.target, len(names), ', '.join(names[:8]), ', ...' if len(names) > 8 else '')]
