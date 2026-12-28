"""The engine's 32-bit name hash: Bob Jenkins' lookup2 with initval 0x04c11db7 (analysis/m9_frontend_menu.md: text
keys, track/racer references in GameData tables, resource type ids).

usage: python tools/sumo_hash.py <name> [...]   (prints the hash of each name as given)
"""
import struct
import sys

M = 0xffffffff
INIT = 0x04c11db7


def _mix(a, b, c):
    a = (a - b - c) & M; a ^= c >> 13
    b = (b - c - a) & M; b ^= (a << 8) & M
    c = (c - a - b) & M; c ^= b >> 13
    a = (a - b - c) & M; a ^= c >> 12
    b = (b - c - a) & M; b ^= (a << 16) & M
    c = (c - a - b) & M; c ^= b >> 5
    a = (a - b - c) & M; a ^= c >> 3
    b = (b - c - a) & M; b ^= (a << 10) & M
    c = (c - a - b) & M; c ^= b >> 15
    return a, b, c


def sumo_hash(key, init=INIT):
    """lookup2(key, len, init) of bytes or str."""
    if isinstance(key, str):
        key = key.encode()
    a = b = 0x9e3779b9
    c = init
    i, n = 0, len(key)
    while n - i >= 12:
        x, y, z = struct.unpack_from('<3I', key, i)
        a, b, c = _mix((a + x) & M, (b + y) & M, (c + z) & M)
        i += 12
    c = (c + n) & M
    r = key[i:]
    for j, ch in enumerate(r):  # the tail: bytes 0-3 -> a, 4-7 -> b, 8-10 -> c << 8 (the low byte of c is the length)
        if j < 4:
            a = (a + (ch << (8 * j))) & M
        elif j < 8:
            b = (b + (ch << (8 * (j - 4)))) & M
        else:
            c = (c + (ch << (8 * (j - 7)))) & M
    return _mix(a, b, c)[2]


if __name__ == '__main__':
    for name in sys.argv[1:]:
        print('%08x  %s' % (sumo_hash(name), name))
