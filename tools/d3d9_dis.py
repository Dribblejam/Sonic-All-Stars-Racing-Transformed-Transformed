"""Direct3D 9 shader bytecode (shader model 1.x-3.0) disassembler, for the owner's PC build (analysis only).

Finds shaders in a binary blob (a version token vs_x_y 0xFFFExxyy / ps_x_y 0xFFFFxxyy followed by instructions up
to END 0x0000FFFF), reads the CTAB constant table from the comment block (uniform names -> registers) and prints
assembly with the constants' names next to their registers. Token format: the D3D9 driver documentation
(instruction token: opcode bits 0-15, controls 16-23, length 24-27; parameter tokens: register number 0-10, type
28-30 + 11-12, write mask 16-19, swizzle 16-23, source modifier 24-27, result modifier 20-23, relative 13).

Output is derived from the owner's game files: it goes to out/ (gitignored), never into the repo.

usage: python tools/d3d9_dis.py <file> <out dir>        (every shader -> <out dir>/<offset>_<vs|ps>.asm + index.txt)
       python tools/d3d9_dis.py <file> <out dir> <name>  (only shaders whose constants mention <name>)
"""
import os
import re
import struct
import sys

OPS = {0: 'nop', 1: 'mov', 2: 'add', 3: 'sub', 4: 'mad', 5: 'mul', 6: 'rcp', 7: 'rsq', 8: 'dp3', 9: 'dp4', 10: 'min',
       11: 'max', 12: 'slt', 13: 'sge', 14: 'exp', 15: 'log', 16: 'lit', 17: 'dst', 18: 'lrp', 19: 'frc', 20: 'm4x4',
       21: 'm4x3', 22: 'm3x4', 23: 'm3x3', 24: 'm3x2', 25: 'call', 26: 'callnz', 27: 'loop', 28: 'ret', 29: 'endloop',
       30: 'label', 31: 'dcl', 32: 'pow', 33: 'crs', 34: 'sgn', 35: 'abs', 36: 'nrm', 37: 'sincos', 38: 'rep',
       39: 'endrep', 40: 'if', 41: 'ifc', 42: 'else', 43: 'endif', 44: 'break', 45: 'breakc', 46: 'mova', 47: 'defb',
       48: 'defi', 64: 'texcoord', 65: 'texkill', 66: 'texld', 67: 'texbem', 68: 'texbeml', 69: 'texreg2ar',
       70: 'texreg2gb', 71: 'texm3x2pad', 72: 'texm3x2tex', 73: 'texm3x3pad', 74: 'texm3x3tex', 76: 'texm3x3spec',
       77: 'texm3x3vspec', 78: 'expp', 79: 'logp', 80: 'cnd', 81: 'def', 82: 'texreg2rgb', 83: 'texdp3tex',
       84: 'texm3x2depth', 85: 'texdp3', 86: 'texm3x3', 87: 'texdepth', 88: 'cmp', 89: 'bem', 90: 'dp2add', 91: 'dsx',
       92: 'dsy', 93: 'texldd', 94: 'setp', 95: 'texldl', 96: 'breakp'}
REG = {0: 'r', 1: 'v', 2: 'c', 3: 'a', 4: 'oRast', 5: 'oD', 6: 'o', 7: 'i', 8: 'oC', 9: 'oDepth', 10: 's', 11: 'c',
       12: 'c', 13: 'c', 14: 'b', 15: 'aL', 16: 'h', 17: 'vMisc', 18: 'l', 19: 'p'}
USAGE = {0: 'position', 1: 'blendweight', 2: 'blendindices', 3: 'normal', 4: 'psize', 5: 'texcoord', 6: 'tangent',
         7: 'binormal', 8: 'tessfactor', 9: 'positiont', 10: 'color', 11: 'fog', 12: 'depth', 13: 'sample'}
CMP = {1: 'gt', 2: 'eq', 3: 'ge', 4: 'lt', 5: 'ne', 6: 'le'}
SRCMOD = {0: '{}', 1: '-{}', 2: '{}_bias', 3: '-{}_bias', 4: '{}_bx2', 5: '-{}_bx2', 6: '1-{}', 7: '{}_x2',
          8: '-{}_x2', 9: '{}_dz', 10: '{}_dw', 11: '|{}|', 12: '-|{}|', 13: '!{}'}


def reg_name(tok, consts, kind):
    num = tok & 0x7ff
    typ = ((tok >> 28) & 7) | (((tok >> 11) & 3) << 3)
    if typ == 3:
        r = ('a%d' if kind == 'vs' else 't%d') % num
    elif typ == 6 and kind == 'vs':
        r = 'o%d' % num
    elif typ == 17:
        r = 'vPos' if num == 0 else 'vFace'
    else:
        r = '%s%d' % (REG.get(typ, '?%d_' % typ), num)
    if typ in (2, 10, 7, 14):
        nm = consts.get((typ, num))
        if nm:
            r += '<%s>' % nm
    return r


def dst(tok, consts, kind):
    r = reg_name(tok, consts, kind)
    mask = (tok >> 16) & 0xf
    if mask != 0xf:
        r += '.' + ''.join(c for i, c in enumerate('xyzw') if mask >> i & 1)
    mod = (tok >> 20) & 0xf
    pre = ('_sat' if mod & 1 else '') + ('_pp' if mod & 2 else '') + ('_centroid' if mod & 4 else '')
    return r, pre


def src(tok, consts, kind, rel=None):
    r = reg_name(tok, consts, kind)
    if rel is not None:
        r += '[%s]' % rel
    sw = (tok >> 16) & 0xff
    comps = ''.join('xyzw'[(sw >> (2 * i)) & 3] for i in range(4))
    if comps != 'xyzw':
        comps = comps[0] if len(set(comps)) == 1 else comps.rstrip(comps[-1]) + comps[-1] if False else comps
        r += '.' + (comps[0] if len(set(comps)) == 1 else comps)
    return SRCMOD.get((tok >> 24) & 0xf, '{}?').format(r)


def ctab(words):
    """{(register type, index): name} and [(name, set, index, count)] from a CTAB comment's words."""
    raw = struct.pack('<%dI' % len(words), *words)
    if raw[:4] != b'CTAB':
        return {}, []
    d = raw[4:]
    _size, _creator, _ver, n, info = struct.unpack_from('<5I', d, 0)
    regs, lst = {}, []
    rtype = {0: 14, 1: 7, 2: 2, 3: 10}
    for k in range(n):
        o = info + 20 * k
        if o + 20 > len(d):
            break
        name_o, rset, ridx, rcnt = struct.unpack_from('<IHHH', d, o)
        nm = d[name_o:d.index(b'\0', name_o)].decode('latin-1') if name_o < len(d) else '?'
        lst.append((nm, rset, ridx, rcnt))
        for j in range(rcnt):
            regs[(rtype.get(rset, 2), ridx + j)] = nm if rcnt == 1 else '%s+%d' % (nm, j)
    return regs, lst


def disassemble(data, at):
    """-> (kind, text, constants list, end offset) of the shader at byte offset at, or None."""
    ver = struct.unpack_from('<I', data, at)[0]
    kind = 'vs' if ver >> 16 == 0xfffe else 'ps'
    major, minor = (ver >> 8) & 0xff, ver & 0xff
    pos = at + 4
    out, consts, clist = ['%s_%d_%d' % (kind, major, minor)], {}, []
    while pos + 4 <= len(data):
        tok = struct.unpack_from('<I', data, pos)[0]
        pos += 4
        if tok == 0x0000ffff:
            return kind, '\n'.join(out) + '\n', clist, pos
        op = tok & 0xffff
        if op == 0xfffe:  # comment
            n = (tok >> 16) & 0x7fff
            words = list(struct.unpack_from('<%dI' % n, data, pos))
            pos += 4 * n
            c, l = ctab(words)
            if l:
                consts.update(c)
                clist = l
                out.append('// constants: ' + ', '.join('%s %s%d%s' % (nm, 'bics'[s] if s < 4 else '?', i, '' if cnt == 1 else '..%d' % (i + cnt - 1))
                                                         for nm, s, i, cnt in l))
            continue
        length = (tok >> 24) & 0xf if major >= 2 else None
        name = OPS.get(op)
        if name is None:
            return None
        ctrl = (tok >> 16) & 0xff
        args = []
        if length is None:
            return None  # shader model 1.x not handled
        toks = list(struct.unpack_from('<%dI' % length, data, pos))
        pos += 4 * length
        if name == 'dcl':
            usage, d = toks[0], toks[1]
            if ((d >> 28) & 7) | (((d >> 11) & 3) << 3) == 10:
                st = {2: '_2d', 3: '_cube', 4: '_volume'}.get((usage >> 27) & 0xf, '')
                out.append('dcl%s %s' % (st, dst(d, consts, kind)[0]))
            else:
                u = USAGE.get(usage & 0x1f, '?')
                ui = (usage >> 16) & 0xf
                out.append('dcl_%s%s %s' % (u, ui if ui else '', dst(d, consts, kind)[0]))
            continue
        if name == 'def':
            r = dst(toks[0], consts, kind)[0]
            out.append('def %s, %s' % (r, ', '.join('%.6g' % struct.unpack('<f', struct.pack('<I', t))[0] for t in toks[1:5])))
            continue
        if name in ('defi', 'defb'):
            out.append('%s %s, %s' % (name, dst(toks[0], consts, kind)[0], ', '.join(str(struct.unpack('<i', struct.pack('<I', t))[0]) for t in toks[1:])))
            continue
        nodst = name in ('if', 'ifc', 'rep', 'loop', 'break', 'breakc', 'breakp', 'call', 'callnz', 'label', 'texkill', 'else',
                         'endif', 'endrep', 'endloop', 'ret')
        i = 0
        pre = ''
        if not nodst and toks:
            r, pre = dst(toks[0], consts, kind)
            args.append(r)
            i = 1
            if toks[0] & (1 << 13) and i < len(toks):
                i += 1
        while i < len(toks):
            t = toks[i]
            rel = None
            if t & (1 << 13) and i + 1 < len(toks):
                rel = src(toks[i + 1], consts, kind)
                i += 1
            args.append(src(t, consts, kind, rel))
            i += 1
        suffix = ''
        if name in ('ifc', 'breakc', 'setp'):
            suffix = '_' + CMP.get(ctrl, '?')
        elif name == 'texld' and ctrl:
            suffix = {1: 'p', 2: 'b'}.get(ctrl, '')
        out.append('%s%s%s %s' % (name, suffix, pre, ', '.join(args)))
    return None


def find_shaders(data):
    for m in re.finditer(rb'[\x00-\x03][\x02\x03](\xfe|\xff)\xff', data):
        at = m.start()
        if at % 4:
            continue
        try:
            r = disassemble(data, at)
        except (struct.error, ValueError, IndexError):
            r = None
        if r and len(r[1]) > 40:
            yield at, r


def main(argv):
    if len(argv) < 3:
        sys.exit(__doc__)
    data = open(argv[1], 'rb').read()
    os.makedirs(argv[2], exist_ok=True)
    want = argv[3].lower() if len(argv) > 3 else None
    index = []
    for at, (kind, text, clist, end) in find_shaders(data):
        names = [c[0] for c in clist]
        if want and not any(want in n.lower() for n in names):
            continue
        fn = '%08x_%s.asm' % (at, kind)
        open(os.path.join(argv[2], fn), 'w').write(text)
        index.append('%s %5d lines  %s' % (fn, text.count('\n'), ' '.join(names)))
    open(os.path.join(argv[2], 'index.txt'), 'w').write('\n'.join(index) + '\n')
    print('%d shaders -> %s' % (len(index), argv[2]))


if __name__ == '__main__':
    main(sys.argv)
