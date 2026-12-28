// FSR 1 (see gl_fsr.h). The EASU and RCAS shaders are ported from AMD's ffx_fsr1.h (FidelityFX Super Resolution 1.0):
// Copyright (c) 2021 Advanced Micro Devices, Inc. All rights reserved. MIT licence: permission is hereby granted, free of
// charge, to any person obtaining a copy of this software and associated documentation files, to deal in the Software
// without restriction, including the rights to use, copy, modify, merge, publish, distribute, sublicense and/or sell copies,
// subject to including this notice. THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.
// GLES2 has no textureGather: EASU's 12 texels are 12 fetches, 4 on flat pixels. Colour maths in mediump, as AMD's mobile (16-bit) path. Colours are gamma-encoded here (after the tone map), as FSR asks.
#include "gl_fsr.h"

#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <string>
#include <algorithm>
#include <cstdlib>
#include <vector>

#include "gl_bridge.h"
#include "gl_shadows.h"
#include "gl_ssao.h"
#include "host_config.h"
#include "imports_internal.h"

#if defined(_WIN32) && !defined(_WIN64)
#define FS_CALL __stdcall
#else
#define FS_CALL
#endif

namespace guest {
namespace fsr {
namespace {

typedef uint32_t U;
typedef int32_t I;

#define FS_FUNCS(X)                                                      \
    X(void, glActiveTexture, (U))                                        \
    X(void, glAttachShader, (U, U))                                      \
    X(void, glBindAttribLocation, (U, U, const char*))                   \
    X(void, glBindBuffer, (U, U))                                        \
    X(void, glBindFramebuffer, (U, U))                                   \
    X(void, glBindTexture, (U, U))                                       \
    X(void, glBufferData, (U, intptr_t, const void*, U))                 \
    X(U, glCheckFramebufferStatus, (U))                                  \
    X(void, glCompileShader, (U))                                        \
    X(U, glCreateProgram, ())                                            \
    X(U, glCreateShader, (U))                                            \
    X(void, glDisable, (U))                                              \
    X(void, glDrawArrays, (U, I, I))                                     \
    X(void, glEnable, (U))                                               \
    X(void, glEnableVertexAttribArray, (U))                              \
    X(void, glFinish, ())                                                \
    X(void, glFramebufferTexture2D, (U, U, U, U, I))                     \
    X(void, glGenBuffers, (I, U*))                                       \
    X(void, glGenFramebuffers, (I, U*))                                  \
    X(void, glGenTextures, (I, U*))                                      \
    X(void, glGetIntegerv, (U, I*))                                      \
    X(void, glGetProgramInfoLog, (U, I, I*, char*))                      \
    X(void, glGetProgramiv, (U, U, I*))                                  \
    X(void, glGetShaderInfoLog, (U, I, I*, char*))                       \
    X(void, glGetShaderiv, (U, U, I*))                                   \
    X(I, glGetUniformLocation, (U, const char*))                         \
    X(void, glLinkProgram, (U))                                          \
    X(void, glShaderSource, (U, I, const char* const*, const I*))        \
    X(void, glTexImage2D, (U, I, I, I, I, I, U, U, const void*))         \
    X(void, glTexParameteri, (U, U, I))                                  \
    X(void, glUniform1f, (I, float))                                     \
    X(void, glUniform1i, (I, I))                                         \
    X(void, glUniform2f, (I, float, float))                              \
    X(void, glUniform4fv, (I, I, const float*))                          \
    X(void, glUniformMatrix4fv, (I, I, uint8_t, const float*))           \
    X(void, glUseProgram, (U))                                           \
    X(void, glVertexAttribPointer, (U, I, U, uint8_t, I, const void*))   \
    X(void, glViewport, (I, I, I, I))                                    \
    X(void, glGenVertexArraysOES, (I, U*))                               \
    X(void, glBindVertexArrayOES, (U))                                   \
    X(void, glDrawBuffers, (I, const U*))                                \
    X(void, glInvalidateFramebuffer, (U, I, const U*))                   \
    X(void, glReadPixels, (I, I, I, I, U, U, void*))

struct Gl {
#define DECL(ret, name, args) ret(FS_CALL* name) args = nullptr;
    FS_FUNCS(DECL)
#undef DECL
} gl;
bool g_ok = false, g_failed = false, g_active = false;
U g_taau = 0, g_htex[2] = {0, 0}, g_hfb[2] = {0, 0};  // TAA UPSCALE: program, history (screen size)
int g_hcur = 0, g_hsize[2] = {0, 0};
bool g_hvalid = false;
U g_easu = 0, g_rcas = 0, g_fxaa = 0, g_copy = 0, g_vao = 0, g_vbo = 0, g_tex[3] = {0, 0, 0}, g_fb[3] = {0, 0, 0};  // the final pass's, EASU's, FXAA's
constexpr bool kHalfTargets = false;  // see target()
float g_screen_k = 1.0f;  // HDR display: the screen holds the picture x this (1 / peak when it is 8-bit; set_screen_scale)
bool g_edr_live = false, g_half_failed = false;  // HDR display surface live; half-float targets refused
I g_size[3][2] = {{0, 0}, {0, 0}, {0, 0}};  // of g_tex
I g_scene_w = 0, g_scene_h = 0, g_vp[4] = {0, 0, 0, 0};  // this frame's (begin)

const char* kVs = R"(
attribute vec2 a_pos;
varying vec2 v_uv;
void main() { v_uv = a_pos * 0.5 + 0.5; gl_Position = vec4(a_pos, 0.0, 1.0); }
)";

// FsrEasuF. u_in = source size; f = the texel at or below this pixel's position, pp the position inside it.
//     b c
//   e f g h
//   i j k l
//     n o
const char* kFsEasu = R"(
precision highp float;
uniform sampler2D u_tex;
uniform vec2 u_in;
uniform float u_gain;  // HDR display: back to the final pass's range (it wrote x 1 / gain)
varying vec2 v_uv;
mediump vec3 at(vec2 fp, float x, float y) { return texture2D(u_tex, (fp + vec2(x, y) + 0.5) / u_in).rgb; }
mediump float lum(mediump vec3 c) { return c.b * 0.5 + (c.r * 0.5 + c.g); }
void set_(inout vec2 dir, inout float len, float w, float a, float b, float c, float d, float e) {
    float lx = max(abs(d - c), abs(c - b));
    lx = 1.0 / max(lx, 1e-5);
    float dx = d - b;
    dir.x += dx * w;
    lx = clamp(abs(dx) * lx, 0.0, 1.0);
    len += lx * lx * w;
    float ly = max(abs(e - c), abs(c - a));
    ly = 1.0 / max(ly, 1e-5);
    float dy = e - a;
    dir.y += dy * w;
    ly = clamp(abs(dy) * ly, 0.0, 1.0);
    len += ly * ly * w;
}
void tap(inout mediump vec3 ac, inout float aw, vec2 off, vec2 dir, vec2 len, float lob, float clp, mediump vec3 c) {
    vec2 v = vec2(off.x * dir.x + off.y * dir.y, off.x * -dir.y + off.y * dir.x) * len;
    float d2 = min(v.x * v.x + v.y * v.y, clp);
    float wb = 0.4 * d2 - 1.0;
    float wa = lob * d2 - 1.0;
    wb *= wb;
    wa *= wa;
    wb = 1.5625 * wb - 0.5625;
    float w = wb * wa;
    ac += c * w;
    aw += w;
}
void main() {
    vec2 q = v_uv * u_in - 0.5;
    vec2 fp = floor(q);
    vec2 pp = q - fp;
    // Flat here: a plain blend of the four nearest, 4 fetches instead of 12. EASU's result is clamped to these four's range (the
    // end of main), so this can differ from it by less than the threshold, in pixels already that flat.
    mediump vec3 f = at(fp, 0.0, 0.0), g = at(fp, 1.0, 0.0), j = at(fp, 0.0, 1.0), k = at(fp, 1.0, 1.0);
    mediump vec3 mn = min(min(f, g), min(j, k)), mx = max(max(f, g), max(j, k));
    mediump vec3 rng = mx - mn;
    if (max(rng.r, max(rng.g, rng.b)) < 6.0 / 255.0) {
        gl_FragColor = vec4(mix(mix(f, g, pp.x), mix(j, k, pp.x), pp.y) * u_gain, 1.0);
        return;
    }
    mediump vec3 b = at(fp, 0.0, -1.0), c = at(fp, 1.0, -1.0);
    mediump vec3 e = at(fp, -1.0, 0.0), h = at(fp, 2.0, 0.0);
    mediump vec3 i = at(fp, -1.0, 1.0), l = at(fp, 2.0, 1.0);
    mediump vec3 n = at(fp, 0.0, 2.0), o = at(fp, 1.0, 2.0);
    mediump float bl = lum(b), cl = lum(c), el = lum(e), fl = lum(f), ggl = lum(g), hl = lum(h);
    mediump float il = lum(i), jl = lum(j), kl = lum(k), ll = lum(l), nl = lum(n), ol = lum(o);
    vec2 dir = vec2(0.0);
    float len = 0.0;
    set_(dir, len, (1.0 - pp.x) * (1.0 - pp.y), bl, el, fl, ggl, jl);
    set_(dir, len, pp.x * (1.0 - pp.y), cl, fl, ggl, hl, kl);
    set_(dir, len, (1.0 - pp.x) * pp.y, fl, il, jl, kl, nl);
    set_(dir, len, pp.x * pp.y, ggl, jl, kl, ll, ol);
    float dr = dot(dir, dir);
    if (dr < 1.0 / 32768.0) {
        dir = vec2(1.0, 0.0);
    } else {
        dir *= 1.0 / sqrt(dr);
    }
    len *= 0.5;
    len *= len;
    float stretch = dot(dir, dir) / max(abs(dir.x), abs(dir.y));
    vec2 len2 = vec2(1.0 + (stretch - 1.0) * len, 1.0 - 0.5 * len);
    float lob = 0.5 + (0.21 - 0.5) * len;
    float clp = 1.0 / lob;
    mediump vec3 ac = vec3(0.0);
    float aw = 0.0;
    tap(ac, aw, vec2(0.0, -1.0) - pp, dir, len2, lob, clp, b);
    tap(ac, aw, vec2(1.0, -1.0) - pp, dir, len2, lob, clp, c);
    tap(ac, aw, vec2(-1.0, 1.0) - pp, dir, len2, lob, clp, i);
    tap(ac, aw, vec2(0.0, 1.0) - pp, dir, len2, lob, clp, j);
    tap(ac, aw, vec2(0.0, 0.0) - pp, dir, len2, lob, clp, f);
    tap(ac, aw, vec2(-1.0, 0.0) - pp, dir, len2, lob, clp, e);
    tap(ac, aw, vec2(1.0, 1.0) - pp, dir, len2, lob, clp, k);
    tap(ac, aw, vec2(2.0, 1.0) - pp, dir, len2, lob, clp, l);
    tap(ac, aw, vec2(2.0, 0.0) - pp, dir, len2, lob, clp, h);
    tap(ac, aw, vec2(1.0, 0.0) - pp, dir, len2, lob, clp, g);
    tap(ac, aw, vec2(1.0, 2.0) - pp, dir, len2, lob, clp, o);
    tap(ac, aw, vec2(0.0, 2.0) - pp, dir, len2, lob, clp, n);
    gl_FragColor = vec4(min(mx, max(mn, ac / aw)) * u_gain, 1.0);
}
)";

// FsrRcasF, with its noise attenuation. u_sharp = 2^-stops.
const char* kFsRcas = R"(
precision highp float;
uniform sampler2D u_tex;
uniform vec2 u_px;
uniform float u_sharp;
uniform float u_gain;
varying vec2 v_uv;
mediump float lum(mediump vec3 c) { return c.b * 0.5 + (c.r * 0.5 + c.g); }
void main() {
    mediump vec3 b = texture2D(u_tex, v_uv - vec2(0.0, u_px.y)).rgb;
    mediump vec3 d = texture2D(u_tex, v_uv - vec2(u_px.x, 0.0)).rgb;
    mediump vec3 e = texture2D(u_tex, v_uv).rgb;
    mediump vec3 f = texture2D(u_tex, v_uv + vec2(u_px.x, 0.0)).rgb;
    mediump vec3 h = texture2D(u_tex, v_uv + vec2(0.0, u_px.y)).rgb;
    mediump float bl = lum(b), dl = lum(d), el = lum(e), fl = lum(f), hl = lum(h);
    mediump float nz = 0.25 * (bl + dl + fl + hl) - el;
    mediump float range = max(max(max(bl, dl), max(el, fl)), hl) - min(min(min(bl, dl), min(el, fl)), hl);
    nz = clamp(abs(nz) / max(range, 1e-3), 0.0, 1.0);
    nz = -0.5 * nz + 1.0;
    mediump vec3 mn4 = min(min(b, d), min(f, h)), mx4 = max(max(b, d), max(f, h));
    mediump vec3 hit_min = min(mn4, e) / max(4.0 * mx4, vec3(1e-3));
    mediump vec3 hit_max = (1.0 - max(mx4, e)) / min(4.0 * mn4 - 4.0, vec3(-1e-3));
    mediump vec3 lobe3 = max(-hit_min, hit_max);
    mediump float lobe = max(-0.1875, min(max(lobe3.r, max(lobe3.g, lobe3.b)), 0.0)) * u_sharp;
    lobe *= nz;
    gl_FragColor = vec4((lobe * (b + d + h + f) + e) / (4.0 * lobe + 1.0) * u_gain, 1.0);
}
)";

// FXAA at the scene's size, ahead of FSR or of a plain enlargement (FXAA 3.11's quality path, Timothy Lottes / NVIDIA; search cut to 6 steps -
// 9 steps / 25 pixels each way tried 2026-12-27: a dotted pattern along long edges, no better elsewhere; u_min: the smallest edge smoothed, in the
// stored picture's range, x 1 / peak on an HDR display): removed
// 2026-11-10, back on the owner's word 2026-11-11 ("FXAA was doing more work to reduce jaggies than I thought") - with FSR on,
// on the FSR path (not MetalFX's); smoothing the edges before they are enlarged costs less than after
const char* kFsFxaa = R"(
precision highp float;
uniform sampler2D u_tex;
uniform vec2 u_px;
uniform float u_min;
varying vec2 v_uv;
mediump float lum(mediump vec3 c) { return dot(c, vec3(0.299, 0.587, 0.114)); }
mediump float lat(vec2 uv) { return lum(texture2D(u_tex, uv).rgb); }
void main() {
    mediump vec3 cm = texture2D(u_tex, v_uv).rgb;
    mediump float m = lum(cm);
    mediump float n = lat(v_uv + vec2(0.0, u_px.y)), s = lat(v_uv - vec2(0.0, u_px.y));
    mediump float e = lat(v_uv + vec2(u_px.x, 0.0)), w = lat(v_uv - vec2(u_px.x, 0.0));
    mediump float hi = max(m, max(max(n, s), max(e, w))), lo = min(m, min(min(n, s), min(e, w)));
    mediump float range = hi - lo;
    if (range < max(u_min, hi * 0.125)) { gl_FragColor = vec4(cm, 1.0); return; }
    mediump float nw = lat(v_uv + vec2(-u_px.x, u_px.y)), ne = lat(v_uv + u_px);
    mediump float sw = lat(v_uv - u_px), se = lat(v_uv + vec2(u_px.x, -u_px.y));
    float ns = n + s, we = w + e;
    float horiz = abs(sw + nw - 2.0 * w) + abs(ns - 2.0 * m) * 2.0 + abs(se + ne - 2.0 * e);
    float vert = abs(ne + nw - 2.0 * n) + abs(we - 2.0 * m) * 2.0 + abs(se + sw - 2.0 * s);
    bool is_h = horiz >= vert;
    float l1 = is_h ? s : w, l2 = is_h ? n : e;
    float g1 = abs(l1 - m), g2 = abs(l2 - m);
    float stp = is_h ? u_px.y : u_px.x;
    float lmid;
    float grad;
    if (g1 >= g2) { stp = -stp; lmid = 0.5 * (l1 + m); grad = g1; } else { lmid = 0.5 * (l2 + m); grad = g2; }
    vec2 uv = v_uv;
    if (is_h) uv.y += stp * 0.5; else uv.x += stp * 0.5;
    vec2 off = is_h ? vec2(u_px.x, 0.0) : vec2(0.0, u_px.y);
    float scale = grad * 0.25;
    vec2 p1 = uv - off, p2 = uv + off;
    float e1 = lat(p1) - lmid, e2 = lat(p2) - lmid;
    bool d1 = abs(e1) >= scale, d2 = abs(e2) >= scale;
    for (int i = 0; i < 5; i++) {
        if (d1 && d2) break;
        float q = i < 3 ? 1.5 : (i == 3 ? 2.0 : 4.0);
        if (!d1) { p1 -= off * q; e1 = lat(p1) - lmid; d1 = abs(e1) >= scale; }
        if (!d2) { p2 += off * q; e2 = lat(p2) - lmid; d2 = abs(e2) >= scale; }
    }
    float dist1 = is_h ? v_uv.x - p1.x : v_uv.y - p1.y;
    float dist2 = is_h ? p2.x - v_uv.x : p2.y - v_uv.y;
    bool near1 = dist1 < dist2;
    float dmin = min(dist1, dist2), span = dist1 + dist2;
    float offset = 0.5 - dmin / span;
    bool mless = m < lmid;
    bool good = ((near1 ? e1 : e2) < 0.0) != mless;
    float final_off = good ? offset : 0.0;
    float avg = (2.0 * (ns + we) + nw + ne + sw + se) / 12.0;
    float sub = clamp(abs(avg - m) / range, 0.0, 1.0);
    sub = (-2.0 * sub + 3.0) * sub * sub;
    final_off = max(final_off, sub * sub * 0.75);
    vec2 f = v_uv;
    if (is_h) f.y += final_off * stp; else f.x += final_off * stp;
    gl_FragColor = vec4(texture2D(u_tex, f).rgb, 1.0);
}
)";

// The enlargement after FXAA with FSR off: bilinear, as the final pass's own.
const char* kFsCopy = R"(
precision highp float;
uniform sampler2D u_tex;
uniform float u_gain;
varying vec2 v_uv;
void main() { gl_FragColor = vec4(texture2D(u_tex, v_uv).rgb * u_gain, 1.0); }
)";

// TAA UPSCALE (ANTI-ALIASING 5; owner, 2026-11-16: 60 fps at a lower render scale - FSR measured 1.9-3.2 ms and TAA's own
// resolve ran at the scene's size before it). The scene stays jittered (gl_ssao taa_jitter); the final pass's picture (scene
// size, gamma-encoded, screen orientation) is blended into a history at the SCREEN's size: each screen pixel takes this
// frame's nearest jittered sample, weighted by how close it lands (Gaussian of the distance in scene pixels), over its
// reprojected history (scene depth -> world -> last frame's view-projection; Catmull-Rom), the history clamped to the sample's
// 3 x 3 neighbourhood (mean +- spread) and rejected where its stored camera distance disagrees (moving racers). Where there
// is no history: this frame bilinearly enlarged. RCAS (the FSR sharpening setting) then puts the history on the screen.
// The scene's depth is in the scene's orientation: with dmr_BufferFlip y -1 a screen uv (x, y) is scene uv (x, 1 - y).
const char* kFsTaau = R"(
precision highp float;
uniform sampler2D u_cur;    // the final pass's picture, scene size
uniform sampler2D u_hist;   // the previous result, screen size (alpha: camera distance, encoded)
uniform sampler2D u_depth;  // the scene's depth
uniform sampler2D u_scene;  // the scene (alpha: gl_shadows tags; 3/255 = emissive); u_jit.w 1 = bound
uniform mat4 u_inv_vp;
uniform mat4 u_prev_vp;
uniform vec4 u_flip;
uniform vec4 u_in;    // scene w, h, 1 / w, 1 / h
uniform vec4 u_out;   // 1 / screen w, 1 / screen h, history valid, base blend
uniform vec4 u_jit;   // jitter (scene pixels) x, y; depth tolerance; -
uniform float u_hbil; // [perfab] 2: the history bilinear (one read) instead of Catmull-Rom (five)
uniform float u_lite; // 1: the neighbourhood and the LED test as a plus (centre + 4), not 3 x 3 - 26 -> 16 reads a pixel (owner, 2026-12-11,
                      // performance: TAA UPSCALE 3.3-3.9 ms); 0 (LIGHT DEBUG 41 "OLD EFFECTS / TAA"): as before
varying vec2 v_uv;
float enc(float w) { return w / (w + 16.0); }
float dec(float e) { return 16.0 * e / max(1.0 - e, 1e-4); }
vec2 to_scene(vec2 uv) { return u_flip.y < 0.0 ? vec2(uv.x, 1.0 - uv.y) : uv; }
vec3 hist_cr(vec2 uv) {
    vec2 res = 1.0 / u_out.xy, p = uv * res - 0.5, f = fract(p), t1 = floor(p) + 0.5;
    vec2 w0 = f * (-0.5 + f * (1.0 - 0.5 * f)), w1 = 1.0 + f * f * (-2.5 + 1.5 * f);
    vec2 w2 = f * (0.5 + f * (2.0 - 1.5 * f)), w3 = f * f * (-0.5 + 0.5 * f);
    vec2 w12 = w1 + w2, tc12 = (t1 + w2 / w12) * u_out.xy, tc0 = (t1 - 1.0) * u_out.xy, tc3 = (t1 + 2.0) * u_out.xy;
    vec3 r = texture2D(u_hist, vec2(tc12.x, tc0.y)).rgb * (w12.x * w0.y) + texture2D(u_hist, vec2(tc0.x, tc12.y)).rgb * (w0.x * w12.y) +
             texture2D(u_hist, tc12).rgb * (w12.x * w12.y) + texture2D(u_hist, vec2(tc3.x, tc12.y)).rgb * (w3.x * w12.y) +
             texture2D(u_hist, vec2(tc12.x, tc3.y)).rgb * (w12.x * w3.y);
    float n = w12.x * w0.y + w0.x * w12.y + w12.x * w12.y + w3.x * w12.y + w12.x * w3.y;
    return max(r / n, vec3(0.0));
}
// LED strips (owner, 2026-12-03: "the shimmer on distant strips ... it wasnt a problem before"; light breakdown on track: the
// PC strips are thin geometry, sub-pixel far away, in the scene on some frames and not others - and the history, clamped to
// this frame's 3 x 3 neighbourhood, went dark on every miss): a history pixel that was an emissive strip is marked (alpha 1,
// the 8-bit history's top value; its camera distance then not kept) and on a miss keeps its brightness, fading, instead of
// being clamped - the jittered hits average into a steady line. Everything else as before.
float em_near(vec2 uv) {
    if (u_jit.w < 0.5) return 0.0;
    float e = 0.0;
    for (int y = -1; y <= 1; y++)
        for (int x = -1; x <= 1; x++) {
            if (u_lite > 0.5 && x != 0 && y != 0) continue;
            float a = texture2D(u_scene, to_scene(uv + vec2(float(x), float(y)) * u_in.zw)).a;
            // (not the objects' glow tag 2.8 / 255 (0.0105-0.0114): a moving kart's light kept this way trailed - gl_shadows tagf)
            e = max(e, step(0.008, a) * step(a, 0.016) * (1.0 - step(0.0105, a) * step(a, 0.0114)));
        }
    return e;
}
void main() {
    // this frame's sample nearest to the pixel: scene texel n shows the (unjittered) point at its centre - jitter
    vec2 t = v_uv * u_in.xy - 0.5 + u_jit.xy;
    vec2 n = floor(t + 0.5), d = t - n;
    vec2 nuv = (n + 0.5) * u_in.zw;
    vec3 c = texture2D(u_cur, nuv).rgb;
    vec3 m1 = c, m2 = c * c, lo = c, hi = c;  // (the centre is c: not read twice)
    float nn = 1.0;
    for (int y = -1; y <= 1; y++) {
        for (int x = -1; x <= 1; x++) {
            if (x == 0 && y == 0) continue;
            if (u_lite > 0.5 && x != 0 && y != 0) continue;
            nn += 1.0;
            vec3 s = texture2D(u_cur, nuv + vec2(float(x), float(y)) * u_in.zw).rgb;
            m1 += s; m2 += s * s; lo = min(lo, s); hi = max(hi, s);
        }
    }
    vec3 cb = texture2D(u_cur, v_uv + u_jit.xy * u_in.zw).rgb;  // this frame, bilinear, unjittered
    vec2 suv = to_scene(v_uv);
    float dp = texture2D(u_depth, suv).r;
    vec4 w = vec4(suv * 2.0 - 1.0, dp * 2.0 - 1.0, 1.0) * u_flip * u_inv_vp;
    float cw = 1.0 / max(abs(w.w), 1e-6);
    float em = em_near(nuv);
    float ce = em > 0.5 ? 1.0 : min(enc(cw), 0.99);
    if (u_out.z < 0.5) { gl_FragColor = vec4(cb, ce); return; }
    vec4 p = vec4(w.xyz / w.w, 1.0) * u_prev_vp;
    vec2 puv = to_scene((p.xy * u_flip.xy / p.w) * 0.5 + 0.5);
    if (p.w <= 0.0 || puv.x < 0.0 || puv.y < 0.0 || puv.x > 1.0 || puv.y > 1.0) { gl_FragColor = vec4(cb, ce); return; }
    float ha = texture2D(u_hist, puv).a;
    bool led = ha > 0.996;
    float hw = dec(ha);
    if (!led && abs(hw - p.w) > u_jit.z * p.w) { gl_FragColor = vec4(cb, ce); return; }
    vec3 mu = m1 / nn, sd = sqrt(max(m2 / nn - mu * mu, 0.0));
    vec3 hr = u_hbil > 0.5 ? texture2D(u_hist, puv).rgb : hist_cr(puv);
    vec3 h = clamp(hr, max(lo, mu - sd), min(hi, mu + sd));
    // (x 0.6, was 0.85 - owner, 2026-12-03: "lighting / maybe reflections too seem to have ghosting now": the kept history trailed
    // behind bright lights while moving)
    // (only where an emissive texel is within a pixel this frame - owner, 2026-12-03: "lights still have ghosting ... also just
    // below my kart on left and right bottom corners", recording 16-26-10: a light that had moved on still kept 60 % of its old
    // brightness, marked LED from history alone, and trailed for frames)
    if (led && em > 0.5) h = max(h, hr * 0.6);              // (a strip pixel this frame missed: kept, fading)
    float wt = exp(-2.0 * dot(d, d));                       // 1 where the sample lands on the pixel, ~0.37 half a texel off
    float vel = length((puv - v_uv) / u_out.xy);
    float a = clamp(u_out.w * wt + vel * 0.004, 0.02, 0.5);
    vec3 r = mix(h, c, a);
    // (the mark carried while the kept light is still bright; a strip hit again renews it)
    // (no LED mark carried by history alone any more - see above; the mark comes from em_near, ce above)
    gl_FragColor = vec4(r, ce);
}
)";

// TAA UPSCALE in two steps (2026-12-24; kFsTaau's own picture for about two thirds of its GPU energy - analysis/gpu_energy_2026-12-24.md). The screen has ~6 pixels to one of
// the scene's, and each read the same 3 x 3 scene texels again: their clamp box (and the LED strip test) is made once a scene texel (kFsBox, two 10-bit targets), and the way back
// to the last frame is linear in the screen position and the depth: its two ends from the vertex shader, one multiply-add a pixel. kFsTaau stays for LIGHT DEBUG 41 and the bench's check.
const char* kVs3 = R"(#version 300 es
in vec2 a_pos;
void main() { gl_Position = vec4(a_pos, 0.0, 1.0); }
)";
const char* kFsBox = R"(#version 300 es
precision highp float;
uniform sampler2D u_cur, u_scene;
uniform vec4 u_flip;
uniform float u_led;
layout(location = 0) out vec4 o_lo;  // the box's low end; alpha: an emissive strip within a texel
layout(location = 1) out vec4 o_hi;
void main() {
    ivec2 n = ivec2(gl_FragCoord.xy), e = textureSize(u_cur, 0) - 1;
    vec3 c = texelFetch(u_cur, n, 0).rgb, m1 = c, m2 = c * c, lo = c, hi = c;
    float em = 0.0;
    for (int y = -1; y <= 1; y++)
        for (int x = -1; x <= 1; x++) {
            ivec2 q = clamp(n + ivec2(x, y), ivec2(0), e);
            if (u_led > 0.5) {
                float a = texelFetch(u_scene, u_flip.y < 0.0 ? ivec2(q.x, e.y - q.y) : q, 0).a;
                em = max(em, step(0.008, a) * step(a, 0.016) * (1.0 - step(0.0105, a) * step(a, 0.0114)));
            }
            if (x == 0 && y == 0) continue;
            vec3 s = texelFetch(u_cur, q, 0).rgb;
            m1 += s; m2 += s * s; lo = min(lo, s); hi = max(hi, s);
        }
    vec3 mu = m1 / 9.0, sd = sqrt(max(m2 / 9.0 - mu * mu, 0.0));
    o_lo = vec4(max(lo, mu - sd), em);
    o_hi = vec4(min(hi, mu + sd), 1.0);
}
)";
const char* kVsTaau2 = R"(#version 300 es
in vec2 a_pos;
uniform vec4 u_flip;
uniform mat4 u_back;   // this frame's clip -> the last frame's, times this frame's 1 / w
uniform vec4 u_inv_w;  // that 1 / w
out vec2 v_uv;
out vec4 v_p;
out float v_iw;
void main() {
    v_uv = a_pos * 0.5 + 0.5;
    vec4 q = vec4(a_pos.x, u_flip.y < 0.0 ? -a_pos.y : a_pos.y, -1.0, 1.0) * u_flip;  // (depth 0)
    v_p = q * u_back, v_iw = dot(q, u_inv_w);
    gl_Position = vec4(a_pos, 0.0, 1.0);
}
)";
const char* kFsTaau2 = R"(#version 300 es
precision highp float;
uniform sampler2D u_cur, u_hist, u_depth, u_lo, u_hi;
uniform vec4 u_flip;
uniform vec4 u_in, u_out, u_jit;  // (as kFsTaau)
uniform vec4 u_dp;                // the way back's change with the depth
uniform float u_dw;
in vec2 v_uv;
in vec4 v_p;
in float v_iw;
out vec4 o_c;
vec2 to_scene(vec2 uv) { return u_flip.y < 0.0 ? vec2(uv.x, 1.0 - uv.y) : uv; }
vec3 hist_cr(vec2 uv) {
    vec2 res = 1.0 / u_out.xy, p = uv * res - 0.5, f = fract(p), t1 = floor(p) + 0.5;
    vec2 w0 = f * (-0.5 + f * (1.0 - 0.5 * f)), w1 = 1.0 + f * f * (-2.5 + 1.5 * f);
    vec2 w2 = f * (0.5 + f * (2.0 - 1.5 * f)), w3 = f * f * (-0.5 + 0.5 * f);
    vec2 w12 = w1 + w2, tc12 = (t1 + w2 / w12) * u_out.xy, tc0 = (t1 - 1.0) * u_out.xy, tc3 = (t1 + 2.0) * u_out.xy;
    vec3 r = textureLod(u_hist, vec2(tc12.x, tc0.y), 0.0).rgb * (w12.x * w0.y) + textureLod(u_hist, vec2(tc0.x, tc12.y), 0.0).rgb * (w0.x * w12.y) +
             textureLod(u_hist, tc12, 0.0).rgb * (w12.x * w12.y) + textureLod(u_hist, vec2(tc3.x, tc12.y), 0.0).rgb * (w3.x * w12.y) +
             textureLod(u_hist, vec2(tc12.x, tc3.y), 0.0).rgb * (w12.x * w3.y);
    float n = w12.x * w0.y + w0.x * w12.y + w12.x * w12.y + w3.x * w12.y + w12.x * w3.y;
    return max(r / n, vec3(0.0));
}
void main() {
    vec2 t = v_uv * u_in.xy - 0.5 + u_jit.xy;
    vec2 n = floor(t + 0.5), d = t - n;
    ivec2 q = ivec2(clamp(n, vec2(0.0), u_in.xy - 1.0));
    float dp = textureLod(u_depth, to_scene(v_uv), 0.0).r;
    float iw = v_iw + dp * u_dw;
    vec4 p = v_p + dp * u_dp;
    float pw = p.w / iw;
    float cw = 1.0 / max(abs(iw), 1e-6);
    vec4 lo = texelFetch(u_lo, q, 0);
    float ce = lo.a > 0.5 ? 1.0 : min(cw / (cw + 16.0), 0.99);
    vec2 puv = to_scene((p.xy * u_flip.xy / p.w) * 0.5 + 0.5);
    bool ok = u_out.z >= 0.5 && pw > 0.0 && puv.x >= 0.0 && puv.y >= 0.0 && puv.x <= 1.0 && puv.y <= 1.0;
    bool led = false;
    if (ok) {
        float ha = textureLod(u_hist, puv, 0.0).a;
        led = ha > 0.996;
        ok = led || abs(16.0 * ha / max(1.0 - ha, 1e-4) - pw) <= u_jit.z * pw;
    }
    if (!ok) { o_c = vec4(textureLod(u_cur, v_uv + u_jit.xy * u_in.zw, 0.0).rgb, ce); return; }
    vec3 hr = hist_cr(puv);
    vec3 h = clamp(hr, lo.rgb, texelFetch(u_hi, q, 0).rgb);
    if (led && lo.a > 0.5) h = max(h, hr * 0.6);
    float a = clamp(u_out.w * exp(-2.0 * dot(d, d)) + length((puv - v_uv) / u_out.xy) * 0.004, 0.02, 0.5);
    o_c = vec4(mix(h, texelFetch(u_cur, q, 0).rgb, a), ce);
}
)";

// METALFX: each picture pixel's way from the last frame (uv, prev - now), 1 - its depth, and 1 - its depth in the last frame (negative: an object with its own motion), in the picture's orientation. The camera's motion from the
// depth; a moving object's own (gl_shadows object_motion) where one covers the pixel at its distance.
const char* kFsFxAux = R"(
precision highp float;
uniform sampler2D u_depth, u_obj;
uniform mat4 u_inv_vp, u_prev_vp, u_vp;
uniform vec4 u_flip;
uniform float u_has_obj;
varying vec2 v_uv;
void main() {
    vec2 suv = u_flip.y < 0.0 ? vec2(v_uv.x, 1.0 - v_uv.y) : v_uv;
    float dp = texture2D(u_depth, suv).r;
    vec4 w = vec4(v_uv * 2.0 - 1.0, min(dp, 0.99999) * 2.0 - 1.0, 1.0) * u_inv_vp;
    w /= w.w;
    vec4 p = w * u_prev_vp;
    vec2 m = p.w > 1e-4 ? p.xy / p.w * 0.5 + 0.5 - v_uv : vec2(0.0);
    float cw = (w * u_vp).w, pw = p.w, own = 1.0;
    if (u_has_obj > 0.5) {
        vec4 o = texture2D(u_obj, suv);
        if (o.a > 0.5 && abs(o.b - cw) < 0.75 + 0.015 * cw) m = o.rg, pw = o.a, own = -1.0;
    }
    float near = 1.0 - dp;
    gl_FragColor = vec4(m, near, own * clamp(near * cw / max(pw, 0.05), 0.0, 1.0));
}
)";

U compile(U type, const char* src) {
    U s = gl.glCreateShader(type);
    gl.glShaderSource(s, 1, &src, nullptr);
    gl.glCompileShader(s);
    I ok = 0;
    gl.glGetShaderiv(s, 0x8B81, &ok);
    if (!ok) {
        char log[600] = "";
        gl.glGetShaderInfoLog(s, sizeof log, nullptr, log);
        host_log((std::string("[fsr] shader compile failed: ") + log + "\n").c_str());
        return 0;
    }
    return s;
}
U link(const char* fs, const char* vs = nullptr) {
    U v = compile(0x8B31, vs ? vs : kVs), f = compile(0x8B30, fs);
    if (!v || !f) return 0;
    U p = gl.glCreateProgram();
    gl.glAttachShader(p, v);
    gl.glAttachShader(p, f);
    gl.glBindAttribLocation(p, 0, "a_pos");
    gl.glLinkProgram(p);
    I ok = 0;
    gl.glGetProgramiv(p, 0x8B82, &ok);
    if (!ok) {
        char log[600] = "";
        gl.glGetProgramInfoLog(p, sizeof log, nullptr, log);
        host_log((std::string("[fsr] link failed: ") + log + "\n").c_str());
        return 0;
    }
    return p;
}

struct Saved {
    I fb, prog, vao, abuf, active, tex0, cull, blend, depth, stencil, scissor;
};
void save(Saved& s) {
    gl.glGetIntegerv(0x8CA6, &s.fb);
    gl.glGetIntegerv(0x8B8D, &s.prog);
    gl.glGetIntegerv(0x85B5, &s.vao);
    gl.glGetIntegerv(0x8894, &s.abuf);
    gl.glGetIntegerv(0x84E0, &s.active);
    gl.glActiveTexture(0x84C0);
    gl.glGetIntegerv(0x8069, &s.tex0);
    gl.glGetIntegerv(0x0B44, &s.cull);
    gl.glGetIntegerv(0x0BE2, &s.blend);
    gl.glGetIntegerv(0x0B71, &s.depth);
    gl.glGetIntegerv(0x0B90, &s.stencil);
    gl.glGetIntegerv(0x0C11, &s.scissor);
}
void enable(U cap, I on) { on ? gl.glEnable(cap) : gl.glDisable(cap); }
void restore(const Saved& s) {
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, (U)s.tex0);
    gl.glActiveTexture((U)s.active);
    gl.glBindVertexArrayOES((U)s.vao);
    gl.glBindBuffer(0x8892, (U)s.abuf);
    gl.glUseProgram((U)s.prog);
    enable(0x0B44, s.cull);
    enable(0x0BE2, s.blend);
    enable(0x0B71, s.depth);
    enable(0x0B90, s.stencil);
    enable(0x0C11, s.scissor);
}

// a colour target of this size (EASU and RCAS read at texel centres)
bool target(int k, I w, I h) {
    if (g_size[k][0] == w && g_size[k][1] == h) return true;
    if (!g_tex[k]) {
        gl.glGenTextures(1, &g_tex[k]);
        gl.glGenFramebuffers(1, &g_fb[k]);
    }
    I prev = 0;
    gl.glGetIntegerv(0x8069, &prev);
    gl.glBindTexture(0x0DE1, g_tex[k]);
    // HDR display: the final pass writes x 1 / peak, so these hold 0..1 and stay RGBA8 (under one bit lost at peak 1.3 - 2).
    // Half-float doubled their traffic: FSR 3.4 -> 4.2-6.1 ms GPU and a drop to ~46 fps in heavy race scenes (owner, 2026-11-11)
    const bool half = kHalfTargets && host_config().edr_peak > 0.0f && !g_half_failed;
    gl.glTexImage2D(0x0DE1, 0, 0x1908, w, h, 0, 0x1908, half ? 0x8D61 : 0x1401, nullptr);
    gl.glTexParameteri(0x0DE1, 0x2801, 0x2601);
    gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
    gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
    gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
    gl.glBindTexture(0x0DE1, (U)prev);
    I fb = 0;
    gl.glGetIntegerv(0x8CA6, &fb);
    gl.glBindFramebuffer(0x8D40, g_fb[k]);
    gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_tex[k], 0);
    bool ok = gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5;
    if (!ok && half) {  // half-float not renderable: RGBA8 (the HDR display's highlights then in 8 bits)
        g_half_failed = true;
        host_log("[fsr] half-float target not complete: RGBA8\n");
        gl.glBindTexture(0x0DE1, g_tex[k]);
        gl.glTexImage2D(0x0DE1, 0, 0x1908, w, h, 0, 0x1908, 0x1401, nullptr);
        gl.glBindTexture(0x0DE1, (U)prev);
        ok = gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5;
    }
    gl.glBindFramebuffer(0x8D40, (U)fb);
    if (!ok) {
        host_log("[fsr] target not complete: off\n");
        return false;
    }
    g_size[k][0] = w;
    g_size[k][1] = h;
    return true;
}

// METALFX's shared textures: colour, motion + depth, result; made again when a size changes. False: TAA UPSCALE instead.
const External* g_ext = nullptr;
bool g_fx_failed = false, g_fx_now = false;  // (now: this frame's picture is in g_fxtex[0])
U g_fxtex[3] = {0, 0, 0}, g_fxfb[2] = {0, 0}, g_fxprog = 0;
I g_fxsize[4] = {0, 0, 0, 0};
bool fx_program() {  // motion + depth (METALFX and FRAME GENERATION)
    static bool tried = false;
    if (!tried) tried = true, g_fxprog = link(kFsFxAux);
    return g_fxprog != 0;
}
bool fx_targets(I w, I h, I ow, I oh) {
    if (!g_ext || g_fx_failed) return false;
    if (g_fxsize[0] == w && g_fxsize[1] == h && g_fxsize[2] == ow && g_fxsize[3] == oh) return true;
    bool ok = fx_program() && g_ext->targets(w, h, ow, oh, &g_fxtex[0], &g_fxtex[1], &g_fxtex[2]);
    if (ok) {
        I fb = 0;
        gl.glGetIntegerv(0x8CA6, &fb);
        for (int k = 0; k < 2; ++k) {
            if (!g_fxfb[k]) gl.glGenFramebuffers(1, &g_fxfb[k]);
            gl.glBindFramebuffer(0x8D40, g_fxfb[k]);
            gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_fxtex[k], 0);
            ok = ok && gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5;
        }
        gl.glBindFramebuffer(0x8D40, (U)fb);
    }
    g_hvalid = false;
    if (!ok) {
        g_fx_failed = true;
        host_log("[metalfx] not available: TAA UPSCALE instead\n");
        return false;
    }
    g_fxsize[0] = w, g_fxsize[1] = h, g_fxsize[2] = ow, g_fxsize[3] = oh;
    return true;
}

bool history(I w, I h) {  // the TAA UPSCALE history pair at the screen's size (RGBA8: the picture x 1 / peak, as the targets above)
    if (g_hsize[0] == w && g_hsize[1] == h && g_htex[0]) return true;
    I prev = 0, fb = 0;
    gl.glGetIntegerv(0x8069, &prev);
    gl.glGetIntegerv(0x8CA6, &fb);
    bool ok = true;
    for (int k = 0; k < 2; ++k) {
        if (!g_htex[k]) gl.glGenTextures(1, &g_htex[k]), gl.glGenFramebuffers(1, &g_hfb[k]);
        gl.glBindTexture(0x0DE1, g_htex[k]);
        gl.glTexImage2D(0x0DE1, 0, 0x1908, w, h, 0, 0x1908, 0x1401, nullptr);
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
        gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
        gl.glBindFramebuffer(0x8D40, g_hfb[k]);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_htex[k], 0);
        ok = ok && gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5;
    }
    gl.glBindTexture(0x0DE1, (U)prev);
    gl.glBindFramebuffer(0x8D40, (U)fb);
    char m[120];
    std::snprintf(m, sizeof m, "[aa] TAA UPSCALE: history %dx%d%s\n", w, h, ok ? "" : " INCOMPLETE - off");
    host_log(m);
    if (!ok) return false;
    g_hsize[0] = w, g_hsize[1] = h, g_hvalid = false;
    return true;
}

// kFsBox / kFsTaau2's programs and the box's two targets
U g_box = 0, g_taau2 = 0, g_boxtex[2] = {0, 0}, g_boxfb = 0;
I g_boxsize[2] = {0, 0};
bool box_ready(I w, I h) {
    static bool tried = false, bad = false;
    if (!tried) {
        tried = true;
        g_box = link(kFsBox, kVs3), g_taau2 = link(kFsTaau2, kVsTaau2);
        bad = !g_box || !g_taau2;
    }
    if (bad) return false;
    if (g_boxsize[0] == w && g_boxsize[1] == h) return true;
    I prev = 0, fb = 0;
    gl.glGetIntegerv(0x8069, &prev), gl.glGetIntegerv(0x8CA6, &fb);
    if (!g_boxfb) gl.glGenTextures(2, g_boxtex), gl.glGenFramebuffers(1, &g_boxfb);
    gl.glBindFramebuffer(0x8D40, g_boxfb);
    for (int k = 0; k < 2; ++k) {
        gl.glBindTexture(0x0DE1, g_boxtex[k]);
        gl.glTexImage2D(0x0DE1, 0, 0x8059, w, h, 0, 0x1908, 0x8368, nullptr);  // RGB10_A2
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2600), gl.glTexParameteri(0x0DE1, 0x2800, 0x2600);
        gl.glTexParameteri(0x0DE1, 0x2802, 0x812F), gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0 + k, 0x0DE1, g_boxtex[k], 0);
    }
    const U bufs[2] = {0x8CE0, 0x8CE1};
    gl.glDrawBuffers(2, bufs);
    bad = gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5;
    gl.glBindTexture(0x0DE1, (U)prev), gl.glBindFramebuffer(0x8D40, (U)fb);
    g_boxsize[0] = w, g_boxsize[1] = h;
    if (bad) host_log("[aa] TAA UPSCALE: the box targets are not complete - one step as before\n");
    return !bad;
}

// FRAME GENERATION
const FrameGen* g_fgen = nullptr;
bool g_fg_allowed = false, g_fg_drew = false;
U fg_target(U tex) {  // a framebuffer for one of the platform's textures (a handful, kept)
    static U ids[8][2] = {};
    for (auto& e : ids) {
        if (e[0] == tex) return e[1];
        if (e[0]) continue;
        I fb = 0;
        gl.glGetIntegerv(0x8CA6, &fb);
        gl.glGenFramebuffers(1, &e[1]);
        gl.glBindFramebuffer(0x8D40, e[1]);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, tex, 0);
        const U st = gl.glCheckFramebufferStatus(0x8D40);
        if (st != 0x8CD5) host_log("[fg] a target is not complete: " + std::to_string(st) + "\n");
        gl.glBindFramebuffer(0x8D40, (U)fb);
        e[0] = tex;
        return e[1];
    }
    return 0;
}
FrameInfo fg_info(const ssao::TaauIn& ti, bool reset) {
    FrameInfo o;
    const float* vp = ti.vp;  // a perspective view-projection (row-major): |row 0| = P00, |row 1| = P11, clip z = k w + c
    const float p00 = std::sqrt(vp[0] * vp[0] + vp[1] * vp[1] + vp[2] * vp[2]), p11 = std::sqrt(vp[4] * vp[4] + vp[5] * vp[5] + vp[6] * vp[6]);
    const float ww = vp[12] * vp[12] + vp[13] * vp[13] + vp[14] * vp[14];
    if (p00 > 1e-4f && p11 > 1e-4f && ww > 1e-8f) {
        const float k = (vp[8] * vp[12] + vp[9] * vp[13] + vp[10] * vp[14]) / ww, c = vp[11] - k * vp[15];
        o.fov_deg = 2.0f * std::atan(1.0f / p11) * 57.29578f, o.aspect = p11 / p00;
        if (std::fabs(k + 1.0f) > 1e-6f) o.near_z = std::max(1e-3f, -c / (k + 1.0f));
        if (std::fabs(1.0f - k) > 1e-6f) o.far_z = std::max(o.near_z * 2.0f, c / (1.0f - k));
    }
    float a[16], b[16], c0[3], c1[3], jump = 0.0f;  // the camera jumped (respawn, another view)
    if (!reset && shadows::invert_view_proj(vp, a, c1) && shadows::invert_view_proj(ti.prev_vp, b, c0))
        jump = std::sqrt((c1[0] - c0[0]) * (c1[0] - c0[0]) + (c1[1] - c0[1]) * (c1[1] - c0[1]) + (c1[2] - c0[2]) * (c1[2] - c0[2]));
    o.reset = reset || jump > 30.0f;
    static bool told = false;
    if (!told) {
        told = true;
        char m[160];
        std::snprintf(m, sizeof m, "[fg] camera: field of view %.1f, aspect %.2f, near %.3f, far %.0f\n", o.fov_deg, o.aspect, o.near_z, o.far_z);
        host_log(m);
    }
    return o;
}

float peak() { return g_edr_live && host_config().edr_peak > 1.0f ? host_config().edr_peak : 1.0f; }
float out_gain() {  // the last pass's gain: back to the screen's range (x peak on a half-float screen; x 1 on an 8-bit one,
    return peak() * g_screen_k;  // which holds the picture / peak like these targets)
}

bool create_shared() {
    if (g_vao) return true;
    g_easu = link(kFsEasu);
    g_rcas = link(kFsRcas);
    {  // FXAA's output x u_gain (1 ahead of FSR; the screen's gain when it is the last pass): its main wrapped
        std::string f = kFsFxaa;
        const size_t p = f.find("precision highp float;\n");
        const size_t m = f.find("void main()");
        if (p != std::string::npos && m != std::string::npos) {
            f.replace(m, 11, "void fxaa_main()");
            f.insert(p + 23, "vec4 saart_o;\n#define gl_FragColor saart_o\n");
            f += "\n#undef gl_FragColor\nuniform float u_gain;\nvoid main() { fxaa_main(); gl_FragColor = vec4(saart_o.rgb * u_gain, saart_o.a); }\n";
        }
        g_fxaa = link(f.c_str());
        g_copy = link(kFsCopy);
    }
    g_taau = link(kFsTaau);  // optional: without it TAA UPSCALE falls back to FSR (logged)
    if (!g_taau) host_log("[aa] TAA UPSCALE: shader failed - FSR instead\n");
    if (!g_easu || !g_rcas || !g_fxaa || !g_copy) return false;
    I vao = 0, abuf = 0;
    gl.glGetIntegerv(0x85B5, &vao);
    gl.glGetIntegerv(0x8894, &abuf);
    gl.glGenVertexArraysOES(1, &g_vao);
    gl.glGenBuffers(1, &g_vbo);
    gl.glBindVertexArrayOES(g_vao);
    gl.glBindBuffer(0x8892, g_vbo);
    static const float tri[6] = {-1, -1, 3, -1, -1, 3};
    gl.glBufferData(0x8892, sizeof tri, tri, 0x88E4);
    gl.glEnableVertexAttribArray(0);
    gl.glVertexAttribPointer(0, 2, 0x1406, 0, 0, nullptr);
    gl.glBindVertexArrayOES((U)vao);
    gl.glBindBuffer(0x8892, (U)abuf);
    return true;
}

}  // namespace

void init(void* (*get_proc)(const char*)) {
    if (!get_proc) return;  // (always loaded, whatever FSR and ANTI ALIASING say: begin() decides each frame. TAA UPSCALE runs here too; FXAA
    // and MSAA's fallback to it with FSR off as well: until 2026-12-27 nothing was loaded then, and FXAA without FSR drew no anti-aliasing at all)
    bool all = true;
#define LOAD(ret, name, args)                                                     \
    gl.name = reinterpret_cast<ret(FS_CALL*) args>(get_proc(#name));             \
    if (!gl.name) all = false;
    FS_FUNCS(LOAD)
#undef LOAD
    g_ok = all;
    if (!all) host_log("[fsr] GL functions missing: off\n");
}

// The last pass paints every pixel of the screen: what it holds before (the game's clear, saved and read back: 2 x 23 MB a frame) need not be kept. Colour only: the HUD may use the depth.
void screen_unneeded() {
    if (g_vp[0] != 0 || g_vp[1] != 0 || g_vp[2] != host_config().width || g_vp[3] != host_config().height || gl_perf_ab() == 23 || gl_perf_ab() == 20) return;
    const U colour = 0x1800;
    gl.glInvalidateFramebuffer(0x8D40, 1, &colour);
}
void begin(int32_t scene_w, int32_t scene_h) {
    g_active = false, g_fg_drew = false;
    if (!g_ok || g_failed || scene_w <= 0 || scene_h <= 0) return;
    I fb = 0;
    gl.glGetIntegerv(0x8CA6, &fb);
    if (fb != 0) return;
    gl.glGetIntegerv(0x0BA2, g_vp);
    const bool upscale = g_vp[2] > scene_w || g_vp[3] > scene_h;
    // FXAA (ANTI-ALIASING 1) needs the picture in a texture too, FSR or not (owner, 2026-11-16: no longer tied to FSR)
    const long aa = std::lround(host_config().aa_mode);
    if (!(upscale && host_config().fsr) && aa != 1 && aa < 5 && !host_config().aa_fxaa_fallback) return;
    if (!create_shared() || !target(0, scene_w, scene_h)) {
        g_failed = true;
        return;
    }
    g_scene_w = scene_w;
    g_scene_h = scene_h;
    screen_unneeded();
    g_fx_now = aa == 6 && upscale && fx_targets(scene_w, scene_h, g_vp[2], g_vp[3]);
    gl.glBindFramebuffer(0x8D40, g_fx_now ? g_fxfb[0] : g_fb[0]);
    gl.glViewport(0, 0, scene_w, scene_h);
    gl.glDisable(0x0C11);
    g_active = true;
}

void end() {
    if (!g_active) return;
    g_active = false;
    const HostConfig& cfg = host_config();
    Saved s;
    save(s);
    static bool logged = false;
    const bool timed = gl_gpu_timers() && gl_frame_count() % 600 == 300;  // (mid-block: [perfab]'s variants)
    std::chrono::steady_clock::time_point t0;
    if (timed) {
        gl.glFinish();
        t0 = std::chrono::steady_clock::now();
    }
    const bool upscale = g_vp[2] > g_scene_w || g_vp[3] > g_scene_h, fsr_on = upscale && cfg.fsr;
    const bool sharpen = fsr_on && cfg.fsr_sharpness > 0.0f && target(1, g_vp[2], g_vp[3]);
    const bool fxaa = (std::lround(cfg.aa_mode) == 1 || cfg.aa_fxaa_fallback) && (!upscale || target(2, g_scene_w, g_scene_h));
    gl.glBindVertexArrayOES(g_vao);
    gl.glDisable(0x0B44);
    gl.glDisable(0x0BE2);
    gl.glDisable(0x0B71);
    gl.glDisable(0x0B90);
    gl.glDisable(0x0C11);
    gl.glActiveTexture(0x84C0);
    auto output = [&](U fb, I w, I h) {  // this pass's target: a texture, or the screen at the final pass's viewport
        gl.glBindFramebuffer(0x8D40, fb);
        if (fb) gl.glViewport(0, 0, w, h);
        else gl.glViewport(g_vp[0], g_vp[1], g_vp[2], g_vp[3]);
    };
    U src = g_fx_now ? g_fxtex[0] : g_tex[0];
    ssao::TaauIn ti;
    const bool temporal = std::lround(cfg.aa_mode) >= 5 && ssao::taau_inputs(ti);
    bool fx = temporal && g_fx_now;
    U fg_tex = 0, fg_aux = 0;  // FRAME GENERATION: the picture stays at the scene's size, in the platform's texture
    const bool fg = temporal && !fx && g_taau && g_fgen && g_fg_allowed && fx_program() && g_fgen->targets(g_scene_w, g_scene_h, &fg_tex, &fg_aux);
    const I tw = fg ? g_scene_w : g_vp[2], th = fg ? g_scene_h : g_vp[3];
    const bool taau = temporal && !fx && g_taau && history(tw, th);
    if (std::lround(cfg.aa_mode) >= 5 && !taau && !fx) g_hvalid = false;
    if (gl_lightdiag_taa_off()) g_hvalid = false;  // (light breakdown: each frame its own mode, no history)
    auto motion_depth = [&](U fb) {  // each pixel's motion and depth for the platform (kFsFxAux)
        const U obj = shadows::object_motion(g_scene_w, g_scene_h, ti.vp, ti.prev_vp, ti.flip);
        gl.glBindVertexArrayOES(g_vao);
        I u1 = 0;
        gl.glActiveTexture(0x84C1), gl.glGetIntegerv(0x8069, &u1);
        output(fb, g_scene_w, g_scene_h);
        gl.glUseProgram(g_fxprog);
        gl.glBindTexture(0x0DE1, obj);
        gl.glActiveTexture(0x84C0), gl.glBindTexture(0x0DE1, ti.depth);
        gl.glUniform1i(gl.glGetUniformLocation(g_fxprog, "u_depth"), 0);
        gl.glUniform1i(gl.glGetUniformLocation(g_fxprog, "u_obj"), 1);
        gl.glUniform1f(gl.glGetUniformLocation(g_fxprog, "u_has_obj"), obj ? 1.0f : 0.0f);
        gl.glUniformMatrix4fv(gl.glGetUniformLocation(g_fxprog, "u_inv_vp"), 1, 0, ti.inv_vp);
        gl.glUniformMatrix4fv(gl.glGetUniformLocation(g_fxprog, "u_prev_vp"), 1, 0, ti.prev_ok ? ti.prev_vp : ti.vp);
        gl.glUniformMatrix4fv(gl.glGetUniformLocation(g_fxprog, "u_vp"), 1, 0, ti.vp);
        gl.glUniform4fv(gl.glGetUniformLocation(g_fxprog, "u_flip"), 1, ti.flip);
        gl.glDrawArrays(4, 0, 3);
        gl.glActiveTexture(0x84C1), gl.glBindTexture(0x0DE1, (U)u1);
        gl.glActiveTexture(0x84C0);
        gl.glBindFramebuffer(0x8D40, 0);
    };
    if (fx) {  // METALFX: motion + depth, the scaler (Metal, after this queue's work), then RCAS to the screen
        motion_depth(g_fxfb[1]);
        if (g_ext->run(ti.jit[0], ti.jit[1], !(g_hvalid && ti.prev_ok))) {
            output(0, 0, 0);
            gl.glUseProgram(g_rcas);
            gl.glBindTexture(0x0DE1, g_fxtex[2]);
            gl.glUniform1i(gl.glGetUniformLocation(g_rcas, "u_tex"), 0);
            gl.glUniform2f(gl.glGetUniformLocation(g_rcas, "u_px"), 1.0f / (float)g_vp[2], 1.0f / (float)g_vp[3]);
            gl.glUniform1f(gl.glGetUniformLocation(g_rcas, "u_sharp"), std::pow(2.0f, -2.0f * (1.0f - cfg.fsr_sharpness)));
            gl.glUniform1f(gl.glGetUniformLocation(g_rcas, "u_gain"), out_gain());
            gl.glDrawArrays(4, 0, 3);
            g_hvalid = true;
            ssao::taau_done();
        } else {  // (this frame by FSR / FXAA below, from the same picture)
            fx = false, g_hvalid = false, g_fx_failed = true;
            host_log("[metalfx] a frame failed: TAA UPSCALE from now on\n");
        }
    }
    if (taau) {  // TAA UPSCALE: this frame into the screen-size history, then RCAS to the screen
        const int out = g_hcur ^ 1;
        I u1 = 0, u2 = 0;
        gl.glActiveTexture(0x84C1), gl.glGetIntegerv(0x8069, &u1);
        gl.glActiveTexture(0x84C2), gl.glGetIntegerv(0x8069, &u2);
        const float in[4] = {(float)g_scene_w, (float)g_scene_h, 1.0f / (float)g_scene_w, 1.0f / (float)g_scene_h};
        const float o[4] = {1.0f / (float)tw, 1.0f / (float)th, g_hvalid && ti.prev_ok ? 1.0f : 0.0f, 0.1f};
        auto one_step = [&] {
            output(g_hfb[out], tw, th);
            gl.glUseProgram(g_taau);
            gl.glActiveTexture(0x84C0), gl.glBindTexture(0x0DE1, g_tex[0]);
            gl.glActiveTexture(0x84C1), gl.glBindTexture(0x0DE1, g_htex[g_hcur]);
            gl.glActiveTexture(0x84C2), gl.glBindTexture(0x0DE1, ti.depth);
            I u3 = 0;
            gl.glActiveTexture(0x84C3), gl.glGetIntegerv(0x8069, &u3), gl.glBindTexture(0x0DE1, ti.scene_tex);
            gl.glUniform1i(gl.glGetUniformLocation(g_taau, "u_cur"), 0);
            gl.glUniform1i(gl.glGetUniformLocation(g_taau, "u_hist"), 1);
            gl.glUniform1i(gl.glGetUniformLocation(g_taau, "u_depth"), 2);
            gl.glUniform1i(gl.glGetUniformLocation(g_taau, "u_scene"), 3);
            gl.glUniformMatrix4fv(gl.glGetUniformLocation(g_taau, "u_inv_vp"), 1, 0, ti.inv_vp);
            gl.glUniformMatrix4fv(gl.glGetUniformLocation(g_taau, "u_prev_vp"), 1, 0, ti.prev_vp);
            gl.glUniform4fv(gl.glGetUniformLocation(g_taau, "u_flip"), 1, ti.flip);
            // (the LED-strip test only where the strips are - Burning Rangers / AfterBurner (gl_led_strip_track); [perfab] 2026-12-12: it was
            // ~1-1.4 ms of the pass on every track - '[fsr] variant 1' 3.8 ms against ~5.1)
            const float jt[4] = {ti.jit[0], ti.jit[1], 0.12f, ti.scene_tex && gl_led_strip_track() ? 1.0f : 0.0f};  // (8-bit history alpha: distance kept coarsely, as TAA's)
            gl.glUniform4fv(gl.glGetUniformLocation(g_taau, "u_in"), 1, in);
            gl.glUniform4fv(gl.glGetUniformLocation(g_taau, "u_out"), 1, o);
            gl.glUniform4fv(gl.glGetUniformLocation(g_taau, "u_jit"), 1, jt);
            gl.glUniform1f(gl.glGetUniformLocation(g_taau, "u_hbil"), gl_perf_ab() == 2 ? 1.0f : 0.0f);  // ([perfab] 2: bilinear history)
            gl.glUniform1f(gl.glGetUniformLocation(g_taau, "u_lite"), std::lround(host_config().light_debug) == 41 ? 1.0f : 0.0f);  // (3 x 3 again: the plus saved nothing, [fsr] 3.95-4.18 ms; 41: the plus)
            gl.glDrawArrays(4, 0, 3);
            gl.glActiveTexture(0x84C3), gl.glBindTexture(0x0DE1, (U)u3);
            gl.glActiveTexture(0x84C2), gl.glBindTexture(0x0DE1, (U)u2);
            gl.glActiveTexture(0x84C1), gl.glBindTexture(0x0DE1, (U)u1);
            gl.glActiveTexture(0x84C0);
        };
        const U color0 = 0x8CE0, colors[2] = {0x8CE0, 0x8CE1};
        auto two_steps = [&] {
            struct L { I cur, scene, flip, led; };
            static const L b = {gl.glGetUniformLocation(g_box, "u_cur"), gl.glGetUniformLocation(g_box, "u_scene"), gl.glGetUniformLocation(g_box, "u_flip"), gl.glGetUniformLocation(g_box, "u_led")};
            const bool led = ti.scene_tex && gl_led_strip_track();
            output(g_boxfb, g_scene_w, g_scene_h);
            gl.glInvalidateFramebuffer(0x8D40, 2, colors);
            gl.glUseProgram(g_box);
            gl.glActiveTexture(0x84C0), gl.glBindTexture(0x0DE1, g_tex[0]);
            if (led) gl.glActiveTexture(0x84C1), gl.glBindTexture(0x0DE1, ti.scene_tex);
            gl.glUniform1i(b.cur, 0), gl.glUniform1i(b.scene, led ? 1 : 0), gl.glUniform4fv(b.flip, 1, ti.flip), gl.glUniform1f(b.led, led ? 1.0f : 0.0f);
            gl.glDrawArrays(4, 0, 3);
            // clip -> last clip x 1 / w (rows: prev_vp x inv_vp), its depth column apart (the depth 0..1 -> -1..1)
            float back[16], dp[4];
            for (int r = 0; r < 4; ++r)
                for (int c = 0; c < 4; ++c) {
                    double v = 0;
                    for (int k = 0; k < 4; ++k) v += (double)ti.prev_vp[r * 4 + k] * ti.inv_vp[k * 4 + c];
                    back[r * 4 + c] = (float)v;
                }
            for (int r = 0; r < 4; ++r) dp[r] = 2.0f * ti.flip[2] * back[r * 4 + 2];
            struct M { I cur, hist, depth, lo, hi, flip, back, inv_w, in, out, jit, dp, dw; };
            auto at = [](const char* n) { return gl.glGetUniformLocation(g_taau2, n); };
            static const M m = {at("u_cur"), at("u_hist"), at("u_depth"), at("u_lo"), at("u_hi"), at("u_flip"), at("u_back"), at("u_inv_w"), at("u_in"), at("u_out"), at("u_jit"), at("u_dp"), at("u_dw")};
            I u[5];
            const U tex[5] = {g_tex[0], g_htex[g_hcur], ti.depth, g_boxtex[0], g_boxtex[1]};
            output(g_hfb[out], tw, th);
            gl.glInvalidateFramebuffer(0x8D40, 1, &color0);
            gl.glUseProgram(g_taau2);
            for (int k = 0; k < 5; ++k) gl.glActiveTexture(0x84C0 + k), gl.glGetIntegerv(0x8069, &u[k]), gl.glBindTexture(0x0DE1, tex[k]);
            gl.glUniform1i(m.cur, 0), gl.glUniform1i(m.hist, 1), gl.glUniform1i(m.depth, 2), gl.glUniform1i(m.lo, 3), gl.glUniform1i(m.hi, 4);
            const float jt[4] = {ti.jit[0], ti.jit[1], 0.12f, 0.0f};
            gl.glUniform4fv(m.flip, 1, ti.flip), gl.glUniformMatrix4fv(m.back, 1, 0, back), gl.glUniform4fv(m.inv_w, 1, ti.inv_vp + 12);
            gl.glUniform4fv(m.in, 1, in), gl.glUniform4fv(m.out, 1, o), gl.glUniform4fv(m.jit, 1, jt);
            gl.glUniform4fv(m.dp, 1, dp), gl.glUniform1f(m.dw, 2.0f * ti.flip[2] * ti.inv_vp[14]);
            gl.glDrawArrays(4, 0, 3);
            for (int k = 4; k >= 3; --k) gl.glActiveTexture(0x84C0 + k), gl.glBindTexture(0x0DE1, (U)u[k]);  // (1 and 2: below)
            gl.glActiveTexture(0x84C2), gl.glBindTexture(0x0DE1, (U)u2);
            gl.glActiveTexture(0x84C1), gl.glBindTexture(0x0DE1, (U)u1);
            gl.glActiveTexture(0x84C0);
        };
        const int pick = gl_perf_ab();
        const bool two = pick != 20 && std::lround(cfg.light_debug) != 41 && box_ready(g_scene_w, g_scene_h);
        if (!two || pick == 21) one_step();
        if (two && pick == 21) {  // the bench's check: both on this frame, pixel by pixel
            static std::vector<uint8_t> x, y;
            static double worst = 0;
            x.resize((size_t)tw * th * 4), y.resize(x.size());
            gl.glReadPixels(0, 0, tw, th, 0x1908, 0x1401, x.data());
            two_steps();
            gl.glReadPixels(0, 0, tw, th, 0x1908, 0x1401, y.data());
            size_t n[6] = {}, na = 0;
            for (size_t i = 0; i < x.size(); i += 4) {
                int d = 0;
                for (int k = 0; k < 3; ++k) d = std::max(d, std::abs((int)x[i + k] - y[i + k]));
                ++n[d <= 1 ? d : d <= 2 ? 2 : d <= 4 ? 3 : d <= 16 ? 4 : 5], na += std::abs((int)x[i + 3] - y[i + 3]) > 1;
            }
            const double t = (double)tw * th / 100.0;
            worst = std::max(worst, (n[3] + n[4] + n[5]) / t);
            char b[240];
            std::snprintf(b, sizeof b, "[taau2] same %.3f %%, by 1 %.3f, by 2 %.4f, 3-4 %.4f, 5-16 %.4f, more %.4f; distance off by more than 1: %.4f; worst frame above 2: %.4f %%\n", n[0] / t, n[1] / t, n[2] / t,
                          n[3] / t, n[4] / t, n[5] / t, na / t, worst);
            host_log(b);
        } else if (two) two_steps();
        // RCAS from the history to the screen (sharpening 0 .. 100% = 2 .. 0 stops, as FSR's)
        output(fg ? fg_target(fg_tex) : 0, tw, th);
        if (!fg) screen_unneeded();
        gl.glUseProgram(g_rcas);
        gl.glBindTexture(0x0DE1, g_htex[out]);
        gl.glUniform1i(gl.glGetUniformLocation(g_rcas, "u_tex"), 0);
        gl.glUniform2f(gl.glGetUniformLocation(g_rcas, "u_px"), 1.0f / (float)tw, 1.0f / (float)th);
        gl.glUniform1f(gl.glGetUniformLocation(g_rcas, "u_sharp"), std::pow(2.0f, -2.0f * (1.0f - cfg.fsr_sharpness)));
        gl.glUniform1f(gl.glGetUniformLocation(g_rcas, "u_gain"), out_gain());
        gl.glDrawArrays(4, 0, 3);
        if (fg) {
            motion_depth(fg_target(fg_aux));
            g_fgen->ready(fg_info(ti, !(g_hvalid && ti.prev_ok)));
            g_fg_drew = true;
        }
        g_hcur = out, g_hvalid = true;
        ssao::taau_done();
    }
    if (!taau && !fx && fxaa) {  // the scene's edges smoothed at its own size, then enlarged by FSR - or, without FSR, by the plain copy
        if (upscale) output(g_fb[2], g_scene_w, g_scene_h);
        else output(0, 0, 0);
        gl.glUseProgram(g_fxaa);
        gl.glBindTexture(0x0DE1, src);
        gl.glUniform1i(gl.glGetUniformLocation(g_fxaa, "u_tex"), 0);
        gl.glUniform2f(gl.glGetUniformLocation(g_fxaa, "u_px"), 1.0f / (float)g_scene_w, 1.0f / (float)g_scene_h);
        gl.glUniform1f(gl.glGetUniformLocation(g_fxaa, "u_gain"), upscale ? 1.0f : out_gain());
        gl.glUniform1f(gl.glGetUniformLocation(g_fxaa, "u_min"), 0.0312f / peak());
        gl.glDrawArrays(4, 0, 3);
        src = g_tex[2];
        if (upscale && !fsr_on) {
            output(0, 0, 0);
            gl.glUseProgram(g_copy);
            gl.glBindTexture(0x0DE1, src);
            gl.glUniform1i(gl.glGetUniformLocation(g_copy, "u_tex"), 0);
            gl.glUniform1f(gl.glGetUniformLocation(g_copy, "u_gain"), out_gain());
            gl.glDrawArrays(4, 0, 3);
        }
    }
    if (!taau && !fx && (fsr_on || g_fx_now)) {
        // EASU
        output(sharpen ? g_fb[1] : 0, g_vp[2], g_vp[3]);
        gl.glUseProgram(g_easu);
        gl.glBindTexture(0x0DE1, src);
        gl.glUniform1i(gl.glGetUniformLocation(g_easu, "u_tex"), 0);
        gl.glUniform2f(gl.glGetUniformLocation(g_easu, "u_in"), (float)g_scene_w, (float)g_scene_h);
        gl.glUniform1f(gl.glGetUniformLocation(g_easu, "u_gain"), sharpen ? 1.0f : out_gain());
        gl.glDrawArrays(4, 0, 3);
        // RCAS: 0 .. 100% in the setting = 2 .. 0 stops (0 stops is RCAS's strongest)
        if (sharpen) {
            output(0, 0, 0);
            gl.glUseProgram(g_rcas);
            gl.glBindTexture(0x0DE1, g_tex[1]);
            gl.glUniform1i(gl.glGetUniformLocation(g_rcas, "u_tex"), 0);
            gl.glUniform2f(gl.glGetUniformLocation(g_rcas, "u_px"), 1.0f / (float)g_vp[2], 1.0f / (float)g_vp[3]);
            gl.glUniform1f(gl.glGetUniformLocation(g_rcas, "u_sharp"), std::pow(2.0f, -2.0f * (1.0f - cfg.fsr_sharpness)));
            gl.glUniform1f(gl.glGetUniformLocation(g_rcas, "u_gain"), out_gain());
            gl.glDrawArrays(4, 0, 3);
        }
    }
    char m[160];
    if (timed) {
        gl.glFinish();
        const double ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
        std::snprintf(m, sizeof m, "[fsr] variant %d GPU %.2f ms (%dx%d -> %dx%d, %s, sharpening %.0f%%)\n", gl_perf_ab(), ms, g_scene_w, g_scene_h, g_vp[2], g_vp[3],
                      fx ? "METALFX" : taau ? "TAA UPSCALE" : fsr_on ? (fxaa ? "FXAA + FSR 1" : "FSR 1") : (fxaa ? "FXAA" : "none"), cfg.fsr_sharpness * 100.0f);
        host_log(m);
    }
    if (!logged) {
        logged = true;
        std::snprintf(m, sizeof m, "[fsr] on: %dx%d -> %dx%d, %s, sharpening %.0f%%\n", g_scene_w, g_scene_h, g_vp[2], g_vp[3],
                      fx ? "METALFX" : taau ? "TAA UPSCALE" : fsr_on ? (fxaa ? "FXAA + FSR 1" : "FSR 1") : (fxaa ? "FXAA" : "none"), cfg.fsr_sharpness * 100.0f);
        host_log(m);
    }
    restore(s);
    // the final pass's own target and viewport, for the HUD
    gl.glBindFramebuffer(0x8D40, 0);
    gl.glViewport(g_vp[0], g_vp[1], g_vp[2], g_vp[3]);
}

void set_external(const External* e) { g_ext = e; }
void set_framegen(const FrameGen* f) { g_fgen = f; }
void framegen_frame(bool allowed) { g_fg_allowed = allowed; }
bool framegen_drew() { return g_fg_drew; }
void set_edr(bool live) { g_edr_live = live; }
void set_screen_scale(float k) { g_screen_k = k; }
float final_pass_scale() {
    if (!g_active) return g_screen_k;  // the final pass draws to the screen itself (x 1 / peak on an 8-bit screen)
    return 1.0f / peak();              // FSR: written x 1 / peak, the last FSR pass x out_gain()
}

}  // namespace fsr
}  // namespace guest
