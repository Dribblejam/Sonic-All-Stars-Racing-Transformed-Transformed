"""Frames of a video as SDR sRGB rgb24, whatever the video's encoding.

The owner's iPhone screen recordings are HDR: 10-bit PQ (SMPTE 2084) with BT.2020 primaries. Read as rgb24 directly,
the PQ code values pass for sRGB: the blacks come out at ~0.09 instead of ~0.01, contrast is squeezed and colours
shift. Here PQ -> nits, SDR white at 203 nits (BT.2408; the game's white HUD text measures PQ 0.55-0.58, ~200 nits),
BT.2020 -> BT.709, clipped, sRGB encoded. SDR videos (the PC clip, BT.709) pass through unchanged.
"""
import array
import subprocess

SDR_WHITE_NITS = 230.0  # (203 = BT.2408; 230 matches the capture PNGs of the 11-18-26 run - see room_match notes)
_M1, _M2, _C1, _C2, _C3 = 0.1593017578125, 78.84375, 0.8359375, 18.8515625, 18.6875
_B2020_TO_709 = ((1.6605, -0.5876, -0.0728), (-0.1246, 1.1329, -0.0083), (-0.0182, -0.1006, 1.1187))
_pq_cache = {}


def is_pq(path):
    if path not in _pq_cache:
        out = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=color_transfer',
                              '-of', 'csv=p=0', path], capture_output=True, text=True).stdout
        _pq_cache[path] = 'smpte2084' in out
    return _pq_cache[path]


def _pq_lut():
    lut = []
    for k in range(4096):
        e = (k / 4095.0) ** (1 / _M2)
        nits = 10000.0 * (max(e - _C1, 0.0) / (_C2 - _C3 * e)) ** (1 / _M1)
        lut.append(nits / SDR_WHITE_NITS)
    return lut


def _srgb_lut():
    out = bytearray(65537)
    for k in range(65537):
        x = k / 65536.0
        y = 12.92 * x if x <= 0.0031308 else 1.055 * x ** (1 / 2.4) - 0.055
        out[k] = max(0, min(255, int(y * 255 + 0.5)))
    return bytes(out)


_LUTS = None


def pq_to_srgb(raw16):
    """rgb48le (full-range PQ R'G'B', BT.2020) -> rgb24 sRGB BT.709."""
    global _LUTS
    if _LUTS is None:
        _LUTS = (_pq_lut(), _srgb_lut())
    pq, srgb = _LUTS
    v = array.array('H')
    v.frombytes(raw16)
    (a0, a1, a2), (b0, b1, b2), (c0, c1, c2) = _B2020_TO_709
    out = bytearray(len(v))
    for i in range(0, len(v), 3):
        r, g, b = pq[v[i] >> 4], pq[v[i + 1] >> 4], pq[v[i + 2] >> 4]
        for o, x in ((0, a0 * r + a1 * g + a2 * b), (1, b0 * r + b1 * g + b2 * b), (2, c0 * r + c1 * g + c2 * b)):
            out[i + o] = srgb[0 if x <= 0 else 65536 if x >= 1 else int(x * 65536)]
    return bytes(out)


def ffmpeg_rgb24(path, vf, pre=(), post=()):
    """ffmpeg [pre] -i path -vf vf [post] -> SDR rgb24 bytes (post: e.g. -frames:v 1, -fps_mode passthrough)."""
    if is_pq(path):
        raw = subprocess.run(['ffmpeg', '-loglevel', 'error', *pre, '-i', path, '-vf',
                              vf + ',scale=in_color_matrix=bt2020:in_range=limited:out_range=full,format=rgb48le', *post,
                              '-f', 'rawvideo', '-pix_fmt', 'rgb48le', '-'], capture_output=True, check=True).stdout
        return pq_to_srgb(raw)
    return subprocess.run(['ffmpeg', '-loglevel', 'error', *pre, '-i', path, '-vf', vf, *post,
                           '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True, check=True).stdout
