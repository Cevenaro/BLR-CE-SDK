"""Runs a compiled 1.40 material pixel shader (D3D9 ps_3_0 from the RefShaderCache) on the CPU, in texture space, so a
material can be checked without the game. Windows only: the bytecode is disassembled with d3dcompiler_47.dll.

The surface is flat and faces the camera: tangent (1,0,0), normal (0,0,1), camera vector (tangent space) as given.
"""
from __future__ import annotations

import ctypes
import re
import struct

import numpy as np

from .shadercache import Cache, ShaderMap

BASE_PASS = 'TBasePassPixelShaderFNoLightMapPolicyNoSkyLight'


# Uniform expressions with their stored values

def read_uniform_sets(cache: Cache, m: ShaderMap) -> list[list]:
    b = cache.body(m)
    _, at = cache.param_set(b['after_name'])
    r = _ValueReader(cache, at)
    return [[r.expr() for _ in range(r.i32())] for _ in range(4)]


class _ValueReader:
    def __init__(self, cache, o):
        self.c, self.d, self.o = cache, cache.d, o

    def i32(self):
        v, = struct.unpack_from('<i', self.d, self.o)
        self.o += 4
        return v

    def f4(self):
        v = struct.unpack_from('<4f', self.d, self.o)
        self.o += 16
        return v

    def fname(self):
        s, self.o = self.c.p.fname(self.d, self.o)
        return s

    def expr(self):
        t = self.fname().replace('FMaterialUniformExpression', '')
        if t == 'VectorParameter':
            return ('vector', self.fname(), self.f4())
        if t == 'ScalarParameter':
            name = self.fname()
            v, = struct.unpack_from('<f', self.d, self.o)
            self.o += 4
            return ('scalar', name, v)
        if t == 'TextureParameter':
            return ('textureparam', self.fname(), self.i32())
        if t in ('Texture', 'FlipBookTextureParameter'):
            return ('texture', self.i32())
        if t == 'Constant':
            v = self.f4()
            self.o += 1
            return ('const', v)
        if t in ('Time', 'RealTime'):
            return ('const', (0.0, 0.0, 0.0, 0.0))
        if t in ('Abs', 'Ceil', 'Floor', 'Frac', 'Periodic', 'SquareRoot', 'Length'):
            return (t.lower(), self.expr())
        if t == 'Sine':
            a = self.expr()
            cos = self.i32()
            return ('sine', a, cos)
        if t in ('Max', 'Min', 'Fmod'):
            return (t.lower(), self.expr(), self.expr())
        if t == 'FoldedMath':
            a, b = self.expr(), self.expr()
            op = self.d[self.o]
            self.o += 1
            return ('math', a, b, op)
        if t == 'AppendVector':
            a, b = self.expr(), self.expr()
            return ('append', a, b, self.i32())
        if t == 'Clamp':
            return ('clamp', self.expr(), self.expr(), self.expr())
        raise ValueError('unknown uniform expression %s' % t)


def evaluate(e, vectors: dict, scalars: dict) -> np.ndarray:
    k = e[0]
    if k == 'vector':
        return np.array(vectors.get(e[1], e[2]), np.float32)
    if k == 'scalar':
        v = scalars.get(e[1], e[2])
        return np.array([v, v, v, v], np.float32)
    if k == 'const':
        return np.array(e[1], np.float32)
    if k in ('abs', 'ceil', 'floor', 'frac', 'periodic', 'squareroot', 'length'):
        a = evaluate(e[1], vectors, scalars)
        fn = {'abs': np.abs, 'ceil': np.ceil, 'floor': np.floor, 'frac': lambda x: x - np.floor(x),
              'periodic': lambda x: x - np.floor(x), 'squareroot': lambda x: np.sqrt(np.maximum(x, 0)),
              'length': lambda x: np.full(4, np.sqrt((x[:3] ** 2).sum()), np.float32)}[k]
        return fn(a).astype(np.float32)
    if k == 'sine':
        a = evaluate(e[1], vectors, scalars)
        return (np.cos(a) if e[2] else np.sin(a)).astype(np.float32)
    if k in ('max', 'min', 'fmod'):
        a, b = evaluate(e[1], vectors, scalars), evaluate(e[2], vectors, scalars)
        return {'max': np.maximum, 'min': np.minimum, 'fmod': np.fmod}[k](a, b).astype(np.float32)
    if k == 'math':
        a, b = evaluate(e[1], vectors, scalars), evaluate(e[2], vectors, scalars)
        op = e[3]
        if op == 0:
            return a + b
        if op == 1:
            return a - b
        if op == 2:
            return a * b
        if op == 3:
            return a / np.where(b == 0, 1e-6, b)
        return np.full(4, float((a[:3] * b[:3]).sum()), np.float32)
    if k == 'append':
        a, b = evaluate(e[1], vectors, scalars), evaluate(e[2], vectors, scalars)
        n = e[3]
        return np.concatenate([a[:n], b[:4 - n]]).astype(np.float32)
    if k == 'clamp':
        x, lo, hi = (evaluate(e[i], vectors, scalars) for i in (1, 2, 3))
        return np.clip(x, lo, hi)
    raise ValueError(k)


# Bytecode

def pixel_shader_code(cache: Cache, m: ShaderMap, type_name: str = BASE_PASS, vf_hint: str = 'GPUSkin') -> bytes:
    """Bytecode of one pixel shader of a map; prefers the vertex factory whose name contains `vf_hint`."""
    d = cache.d
    entries = {}
    o = cache.p.exports[0].old_offset + 12
    n, = struct.unpack_from('<i', d, o + 9)
    q = o + 13
    for _ in range(n):
        _, q2 = cache.p.fname(d, q)
        end, = struct.unpack_from('<i', d, q2 + 36)
        entries[bytes(d[q2:q2 + 16])] = (q2 + 40, end)
        q = end
    refs = _refs(cache, m)
    refs.sort(key=lambda r: 0 if r[0] and vf_hint in r[0] else 1)
    for vf, t, g in refs:
        if t == type_name and g in entries:
            start, end = entries[g]
            blob = bytes(d[start:end])
            for i in range(len(blob) - 4):
                if blob[i + 2:i + 4] == b'\xff\xff' and blob[i + 1] == 3 and blob[i] == 0:
                    return blob[i:]
    raise ValueError('no %s in this shader map' % type_name)


def _refs(cache: Cache, m: ShaderMap):
    d, p = cache.d, cache.p
    o = m.body

    def i32():
        nonlocal o
        v, = struct.unpack_from('<i', d, o)
        o += 4
        return v

    def fn():
        nonlocal o
        s, o = p.fname(d, o)
        return s
    out = []
    for _ in range(i32()):
        t = fn()
        g = bytes(d[o:o + 16])
        o += 16
        fn()
        out.append((None, t, g))
    for _ in range(i32()):
        tmp = []
        for _ in range(i32()):
            t = fn()
            g = bytes(d[o:o + 16])
            o += 16
            fn()
            tmp.append((t, g))
        vf = fn()
        out += [(vf, t, g) for t, g in tmp]
    return out


def disassemble(code: bytes) -> str:
    lib = ctypes.WinDLL('d3dcompiler_47.dll')
    blob = ctypes.c_void_p()
    hr = lib.D3DDisassemble(ctypes.c_char_p(code), ctypes.c_size_t(len(code)), 0, None, ctypes.byref(blob))
    if hr != 0:
        raise OSError('D3DDisassemble failed %#x' % (hr & 0xffffffff))
    vt = ctypes.cast(ctypes.cast(blob, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    ptr = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)(vt[3])(blob)
    size = ctypes.WINFUNCTYPE(ctypes.c_size_t, ctypes.c_void_p)(vt[4])(blob)
    return ctypes.string_at(ptr, size).decode('latin-1').replace('\0', '')


# Interpreter

_SRC = re.compile(r'^(-)?([a-zA-Z]+)(\d*)(_abs)?(?:\.([xyzw]{1,4}))?$')
_IDX = {'x': 0, 'y': 1, 'z': 2, 'w': 3}


class Program:
    def __init__(self, asm: str):
        self.registers = {}
        self.consts = {}
        self.code = []
        self.inputs = {}
        for line in asm.splitlines():
            s = line.strip()
            m = re.match(r'^//\s+(\w+)\s+([cs])(\d+)\s+(\d+)$', s)
            if m:
                self.registers[m.group(1)] = (m.group(2), int(m.group(3)), int(m.group(4)))
                continue
            m = re.match(r'^dcl_(\w+?)(?:_\w+)?\s+(v\d+)', s)
            if m:
                self.inputs[m.group(1)] = m.group(2)
                continue
            if not s or s.startswith('//') or s.startswith('ps_') or s.startswith('dcl'):
                continue
            op, _, rest = s.partition(' ')
            args = [a.strip() for a in rest.split(',')]
            if op == 'def':
                self.consts[args[0]] = np.array([float(a) for a in args[1:5]], np.float32)
                continue
            self.code.append((op, args))

    def run(self, inputs: dict, consts: dict, samplers: dict, n: int) -> np.ndarray:
        reg = {}
        for k, v in inputs.items():
            reg[k] = np.asarray(v, np.float32).reshape(n, 4)
        for k, v in list(self.consts.items()) + list(consts.items()):
            reg[k] = np.broadcast_to(np.asarray(v, np.float32), (n, 4))

        def src(a):
            m = _SRC.match(a)
            if not m:
                raise ValueError('operand %s' % a)
            neg, kind, num, absf, sw = m.groups()
            name = kind + num
            v = reg.get(name)
            if v is None:
                v = np.zeros((n, 4), np.float32)
            if sw:
                sw = (sw + sw[-1] * 4)[:4]
                v = v[:, [_IDX[c] for c in sw]]
            if absf:
                v = np.abs(v)
            return -v if neg else v

        killed = np.zeros(n, bool)
        for op, args in self.code:
            base, *mods = op.split('_')
            if base == 'texkill':
                killed |= (src(args[0])[:, :3] < 0).any(1)
                continue
            sat = 'sat' in mods
            dst = args[0]
            dname, _, mask = dst.partition('.')
            mask = mask or 'xyzw'
            s = [src(a) for a in args[1:]] if base != 'texld' else None
            if base == 'mov':
                r = s[0]
            elif base == 'add':
                r = s[0] + s[1]
            elif base == 'mul':
                r = s[0] * s[1]
            elif base == 'mad':
                r = s[0] * s[1] + s[2]
            elif base == 'lrp':
                r = s[0] * s[1] + (1 - s[0]) * s[2]
            elif base == 'dp3':
                r = np.repeat((s[0][:, :3] * s[1][:, :3]).sum(1, keepdims=True), 4, 1)
            elif base == 'dp4':
                r = np.repeat((s[0] * s[1]).sum(1, keepdims=True), 4, 1)
            elif base == 'dp2add':
                r = np.repeat((s[0][:, :2] * s[1][:, :2]).sum(1, keepdims=True) + s[2][:, :1], 4, 1)
            elif base == 'nrm':
                ln = np.sqrt((s[0][:, :3] ** 2).sum(1, keepdims=True))
                r = s[0] / np.where(ln == 0, 1, ln)
            elif base == 'rcp':
                x = s[0][:, :1]
                r = np.repeat(1 / np.where(x == 0, 1e-20, x), 4, 1)
            elif base == 'rsq':
                x = np.abs(s[0][:, :1])
                r = np.repeat(1 / np.sqrt(np.where(x == 0, 1e-20, x)), 4, 1)
            elif base == 'pow':
                r = np.repeat(np.power(np.abs(s[0][:, :1]), s[1][:, :1]), 4, 1)
            elif base == 'exp':
                r = np.repeat(np.exp2(s[0][:, :1]), 4, 1)
            elif base == 'log':
                x = np.abs(s[0][:, :1])
                r = np.repeat(np.log2(np.where(x == 0, 1e-20, x)), 4, 1)
            elif base == 'max':
                r = np.maximum(s[0], s[1])
            elif base == 'min':
                r = np.minimum(s[0], s[1])
            elif base == 'cmp':
                r = np.where(s[0] >= 0, s[1], s[2])
            elif base == 'frc':
                r = s[0] - np.floor(s[0])
            elif base == 'abs':
                r = np.abs(s[0])
            elif base == 'texld':
                uv = src(args[1])
                r = samplers[args[2]](uv[:, 0], uv[:, 1])
            else:
                raise ValueError('opcode %s is not emulated' % op)
            if sat:
                r = np.clip(r, 0, 1)
            cur = reg.get(dname)
            cur = np.zeros((n, 4), np.float32) if cur is None else np.array(cur)
            for c in mask:
                cur[:, _IDX[c]] = r[:, _IDX[c]]
            reg[dname] = cur
        out = np.array(reg['oC0'])
        out[killed] = 0
        return out


def sampler(img: np.ndarray, srgb: bool):
    """Bilinear, wrapping sampler over an RGBA uint8 image; sRGB textures are returned in linear space."""
    t = img.astype(np.float32) / 255.0
    if srgb:
        t[:, :, :3] = t[:, :, :3] ** 2.2
    h, w = t.shape[:2]

    def sample(u, v):
        x = u * w - 0.5
        y = v * h - 0.5
        x0 = np.floor(x).astype(np.int64)
        y0 = np.floor(y).astype(np.int64)
        fx = (x - x0)[:, None]
        fy = (y - y0)[:, None]
        x0m, x1m = x0 % w, (x0 + 1) % w
        y0m, y1m = y0 % h, (y0 + 1) % h
        a = t[y0m, x0m] * (1 - fx) + t[y0m, x1m] * fx
        b = t[y1m, x0m] * (1 - fx) + t[y1m, x1m] * fx
        return a * (1 - fy) + b * fy
    return sample


def render(cache: Cache, m: ShaderMap, textures: dict, vectors: dict, scalars: dict, size: int = 512,
           camera=(0.35, 0.25, 0.9), ambient=(1, 1, 1, 1), type_name: str = BASE_PASS) -> np.ndarray:
    """RGB float image of one shader map's pixel shader over the texture space [0,1)^2.

    `textures` maps a texture slot index to (RGBA uint8 image, sRGB flag); `vectors`/`scalars` are parameter values.
    """
    code = pixel_shader_code(cache, m, type_name)
    prog = Program(disassemble(code))
    sets = read_uniform_sets(cache, m)
    consts = {}
    for i, e in enumerate(sets[0]):
        if 'UniformPixelVector_%d' % i in prog.registers:
            consts['c%d' % prog.registers['UniformPixelVector_%d' % i][1]] = evaluate(e, vectors, scalars)
    for i, e in enumerate(sets[1]):
        reg = prog.registers.get('UniformPixelScalars_%d' % (i // 4))
        if reg:
            key = 'c%d' % reg[1]
            cur = consts.setdefault(key, np.zeros(4, np.float32))
            cur[i % 4] = evaluate(e, vectors, scalars)[0]
    fixed = {'CameraWorldPos': (0, 0, 0, 0), 'MinZ_MaxZRatio': (1, 1, 1, 1), 'DiffuseOverrideParameter': (0, 0, 0, 1),
             'AmbientColorAndSkyFactor': ambient, 'ScreenPositionScaleBias': (1, 1, 0, 0)}
    for name, val in fixed.items():
        if name in prog.registers:
            consts['c%d' % prog.registers[name][1]] = np.array(val, np.float32)
    samplers = {}
    for name, (kind, idx, _) in prog.registers.items():
        mt = re.match(r'PixelTexture2D_(\d+)$', name)
        if kind == 's' and mt:
            slot = int(mt.group(1))
            img, srgb = textures[slot]
            samplers['s%d' % idx] = sampler(img, srgb)
    ys, xs = np.mgrid[0:size, 0:size]
    u = ((xs + 0.5) / size).ravel()
    v = ((ys + 0.5) / size).ravel()
    n = u.size
    cam = np.array(camera, np.float32)
    cam = cam / np.linalg.norm(cam)
    by_semantic = {
        'color': np.tile([1, 0, 0, 0], (n, 1)),                       # TangentToWorld0: tangent
        'color1': np.tile([0, 0, 1, 1], (n, 1)),                      # TangentToWorld2: normal, w = basis sign
        'texcoord': np.stack([u, v, np.zeros(n), np.zeros(n)], 1),     # TexCoords[0]
        'texcoord6': np.tile([cam[0], cam[1], cam[2], 0], (n, 1)),     # CameraVector, tangent space
        'texcoord5': np.stack([u * 100, v * 100, np.zeros(n), np.full(n, 100.0)], 1),  # PixelPosition
    }
    unknown = [s for s in prog.inputs if s not in by_semantic]
    if unknown:
        raise ValueError('shader inputs not emulated: %s' % ', '.join(unknown))
    inputs = {reg: by_semantic[sem] for sem, reg in prog.inputs.items()}
    out = prog.run(inputs, consts, samplers, n)
    return out[:, :3].reshape(size, size, 3)


def to_png(rgb: np.ndarray) -> np.ndarray:
    return (np.clip(rgb, 0, 1) ** (1 / 2.2) * 255 + 0.5).astype(np.uint8)
