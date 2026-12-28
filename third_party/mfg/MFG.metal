// MetalFX Multi Frame Generation. MIT License, see LICENSE.

#include <metal_stdlib>
using namespace metal;

struct Projection {
    float2 scale, jitter;
    float phase;
    uint reversed;
};

vertex float4 triangle(uint id [[vertex_id]]) {
    return float4(id == 1 ? 3 : -1, id == 2 ? 3 : -1, 0, 1);
}

// Motion in input pixels, and depth on its own. The visibility tests need only
// depth, so they fetch two bytes. A negative depth marks an unusable vector.
// Both are attachments: Metal cannot compress a texture with shader writes.
struct Field {
    half4 motion [[color(0)]];  // SAART+: zw: the surface's nearness (1 - depth) now and in the last frame
    half depth [[color(1)]];
};

// SAART+ (2026-12-23): surfaces come up to twice as near within one drawn frame (Seasonal Shrines' gate stairs), so everything below goes
// by where a point really is at a moment: a constant speed in space, not on the screen. d1, d0: its distance now and in the last frame.
inline float2 distances(float2 n) { return 1 / max(n, 1e-5f); }
// the part of the way back to the last frame's position at 'back' (0 now, 1 the last frame)
inline float wayBack(float2 d, float back) { return back * d.y / mix(d.x, d.y, back); }
inline uint nearKey(float dist, uint index) { return ((uint(as_type<ushort>(half(1 / dist))) >> 3) << 21) | (index + 1); }
// a surface of the last frame carried on at its own speed: d.x its distance then, d.y one frame before; 'on' 0 then, 1 now. The factor for
// its motion, and its distance at that moment
inline float2 wayOn(float2 d, float on) {
    float now = max(2 * d.x - d.y, 0.25f * d.x), at = mix(d.x, now, on);
    return float2(-on * d.y / at, at);
}

// Store both owners on the input grid. Use the actual input resolution to
// convert MetalFX pixel motion to UVs, even when the colour is upscaled.
template <typename D> inline Field projectSamples(texture2d<float, access::read> motion,
                    D depth, texture2d<float, access::read> lastMotion, texture2d<float, access::read> lastDepth,
                    device atomic_uint *owners, constant Projection &p, uint2 xy, uint2 size) {
    uint index = xy.y * size.x + xy.x;
    // SAART+: what the last frame showed and this one does not (gone past the screen's edge, or behind something): carried on
    float4 o = lastMotion.read(xy);
    if (lastDepth.read(xy).x > 0) {
        float2 d = distances(o.zw), on = wayOn(d, 1);
        int2 at = int2(floor(float2(xy) + 0.5f + o.xy * on.x));
        bool seen = all(at >= 0) && all(at < int2(size));
        if (seen) {
            float n = 1 - float4(depth.read(uint2(at))).r;
            seen = n <= 1.18f / on.y;  // (something nearer there now: hidden; else the surface itself, or it is really gone)
        }
        if (!seen) for (uint side = 0; side < 2; ++side) {
            float2 w = wayOn(d, side ? 1 - p.phase : p.phase);
            uint2 dst = uint2(int2(floor(float2(xy) + 0.5f + o.xy * w.x)));
            if (all(dst < size))
                atomic_fetch_max_explicit(owners + (dst.y * size.x + dst.x) * 4 + 2 + side, nearKey(w.y, index), memory_order_relaxed);
            // (which 16 x 16 tiles have any, with the cells next to them: only those are searched)
            uint2 lo = max(dst, 1u) - 1, hi = min(dst + 1, size - 1);
            if (all(dst < size)) for (uint c = 0; c < 4; ++c) {
                uint2 q = uint2(c & 1 ? hi.x : lo.x, c & 2 ? hi.y : lo.y) >> 4;
                device atomic_uint *tile = owners + size.x * size.y * 4 + q.y * ((size.x + 15) >> 4) + q.x;
                if (!atomic_load_explicit(tile, memory_order_relaxed)) atomic_store_explicit(tile, 1, memory_order_relaxed);
            }
        }
    }
    float4 m = motion.read(xy);
    float2 v = m.xy * p.scale;
    float z = float4(depth.read(xy)).r;
    if (!p.reversed) z = 1 - z;
    if (!(all(abs(v) < 4 * float2(size)) && z >= 0 && z <= 1)) return {half4(0), -1};
    // (0 or a two-channel motion's 1: unknown)
    // (negative: an object with its own motion - karts, racers. One of its pixels noted for each 16 x 16 tile)
    const bool own = m.w < 0;
    m.w = abs(m.w);
    float2 n = float2(z, m.w > 0 && m.w < 1 ? m.w : z), d = distances(n);
    if (own) {
        uint across = (size.x + 15) >> 4;
        atomic_fetch_max_explicit(owners + size.x * size.y * 4 + across * ((size.y + 15) >> 4) + (xy.y >> 4) * across + (xy.x >> 4), index + 1, memory_order_relaxed);
    }
    // A positive half sorts by its representation. Nearest depth wins at
    // crossings, even when a narrow object lies between both silhouettes.
    for (uint side = 0; side < 2; ++side) {
        float back = side ? p.phase : 1 - p.phase;
        // SAART+: nearest at that moment, not now: road that comes out from under a kart is nearer than its back now and was farther then
        uint2 dst = uint2(int2(xy) + int2(floor(0.5f + v * wayBack(d, back) - p.jitter)));
        // Both phases of a cell are adjacent, resolve always reads the pair.
        if (all(dst < size))
            atomic_fetch_max_explicit(owners + (dst.y * size.x + dst.x) * 4 + side, nearKey(mix(d.x, d.y, back), index), memory_order_relaxed);
    }
    return {half4(half2(v), half2(n)), half(z)};
}

fragment Field project(float4 position [[position]],
                    texture2d<float, access::read> motion [[texture(0)]],
                    texture2d<float, access::read> depth [[texture(1)]],
                    texture2d<float, access::read> lastMotion [[texture(2)]], texture2d<float, access::read> lastDepth [[texture(3)]],
                    device atomic_uint *owners [[buffer(0)]],
                    constant Projection &p [[buffer(1)]], constant uint2 &size [[buffer(2)]]) {
    return projectSamples(motion, depth, lastMotion, lastDepth, owners, p, uint2(position.xy), size);
}

fragment Field projectDepth(float4 position [[position]],
                    texture2d<float, access::read> motion [[texture(0)]],
                    depth2d<float, access::read> depth [[texture(1)]],
                    texture2d<float, access::read> lastMotion [[texture(2)]], texture2d<float, access::read> lastDepth [[texture(3)]],
                    device atomic_uint *owners [[buffer(0)]],
                    constant Projection &p [[buffer(1)]], constant uint2 &size [[buffer(2)]]) {
    return projectSamples(motion, depth, lastMotion, lastDepth, owners, p, uint2(position.xy), size);
}

constexpr sampler linearUV(coord::normalized, filter::linear, address::clamp_to_edge);
constexpr sampler nearestUV(coord::normalized, filter::nearest, address::clamp_to_edge);
inline bool inside(float2 uv) { return all(uv >= 0) && all(uv < 1); }
inline bool sameLayer(half a, half b) { return abs(a-b) <= max(0.00006h, max(a,b) * 0.18h); }

struct Resolve {
    float2 jitter, lastJitter;
    float phase;
    uint ui;
};

struct Inputs {
    texture2d<half> old [[texture(0)]], now [[texture(1)]];
    texture2d<half, access::read> mid [[texture(2)]], raw [[texture(3)]], ui [[texture(4)]];
    texture2d<half> motion [[texture(5)]], depth [[texture(6)]];
    texture2d<half> lastMotion [[texture(7)]], lastDepth [[texture(8)]];
};

// Around a kart: what goes along with it over the road - shadow, smoke, flames - has no motion of its own and lies on pixels that move as the
// road does. The nearest pixel of an object nearby (as far as a kart's flames reach: by its nearness), its motion, and how near it is (1 .. 0)
// (once an image, in the vertex stage: the four nearest such objects' boxes, from the tiles)
struct Ride { float2 way; float close; };
struct Karts {
    float4 position [[position]];
    float4 box0 [[flat]], box1 [[flat]], box2 [[flat]], box3 [[flat]];
    float3 way0 [[flat]], way1 [[flat]], way2 [[flat]], way3 [[flat]];  // z: nearness
};
vertex Karts resolveTriangle(uint id [[vertex_id]], texture2d<float, access::read> motion [[texture(0)]], device const uint *rides [[buffer(0)]]) {
    uint2 size(motion.get_width(), motion.get_height()), tiles = (size + 15) >> 4;
    float4 box[4];
    float3 way[4];
    for (int k = 0; k < 4; ++k) {
        box[k] = float4(0), way[k] = float3(0);
        if (k && way[k-1].z <= 0) continue;
        float2 seed = 0;
        for (int pass = 0; pass < 2; ++pass) {
            float4 grown = float4(1e6, 1e6, -1e6, -1e6);
            float3 sum = 0;
            float count = 0;
            for (uint i = 0; i < tiles.x * tiles.y; ++i) {
                uint r = rides[i];
                if (!r) continue;
                uint2 q((r - 1) % size.x, (r - 1) / size.x);
                float2 at = float2(q);
                bool taken = false;
                for (int j = 0; j < k; ++j) taken = taken || (all(at >= box[j].xy - 20) && all(at <= box[j].zw + 20));
                if (taken) continue;
                float4 m = motion.read(q);
                if (!pass) { if (m.z > way[k].z) way[k].z = m.z, seed = at; }
                else if (m.z > 0.6f * way[k].z && distance(at, seed) < 1500 * way[k].z) {
                    grown = float4(min(grown.xy, at), max(grown.zw, at));
                    sum += m.xyz, count += 1;
                }
            }
            if (pass && count > 0) box[k] = grown, way[k] = sum / count;
        }
        if (way[k].z < 0.02f) way[k].z = 0;  // (too far away to matter)
    }
    return {float4(id == 1 ? 3 : -1, id == 2 ? 3 : -1, 0, 1), box[0], box[1], box[2], box[3], way[0], way[1], way[2], way[3]};
}
inline void rideNear(thread Ride &best, float2 at, float4 box, float3 way) {
    if (way.z <= 0) return;
    float close = 1 - smoothstep(1000 * way.z, 1900 * way.z, length(max(max(box.xy - at, at - box.zw), 0.f)));
    if (close > best.close) best = {way.xy, close};
}
constant float2 kAround[9] = {{0,0},{7,0},{-7,0},{0,7},{0,-7},{5,5},{-5,5},{5,-5},{-5,-5}};
inline half3 around(texture2d<half> image, float2 uv, float2 inv) {
    half3 sum = 0;
    for (int i = 0; i < 9; ++i) sum += image.sample(linearUV, uv + kAround[i] * inv).rgb;
    return sum / 9;
}

inline half4 reconstruct(float2 uv, uint2 xy, float t, uint side, device const uint4 *owners, device const uint *tiles, thread const Ride &ride, uint2 cell, uint2 size, float2 inv,
                         constant Resolve &p, thread const Inputs &in) {
    // the picture here if it went along with the kart nearby (not where the kart itself was or is)
    half3 with = 0;
    bool rides = false;
    float2 a2 = uv + t*ride.way*inv, b2 = uv - (1-t)*ride.way*inv;
    if (ride.close > 0 && inside(a2) && inside(b2)) {
        rides = distance(float2(in.lastMotion.sample(nearestUV, a2).xy), ride.way) > 6 && distance(float2(in.motion.sample(nearestUV, b2).xy), ride.way) > 6;
        if (rides) with = t > .5f ? in.now.sample(linearUV, b2).rgb : in.old.sample(linearUV, a2).rgb;
    }
    // SAART+ (2026-12-23): rewritten. What is here at this moment: the nearest surface this frame shows, or the nearest one only the last
    // frame showed. Coming nearer spreads that one's pixels apart: the neighbouring cells too, each checked to be on the surface at this pixel
    uint owner = owners[cell.y * size.x + cell.x][side];
    uint best = owner >> 21;
    float2 oldAt = 0;
    bool old = false;
    const bool any = tiles[(cell.y >> 4) * ((size.x + 15) >> 4) + (cell.x >> 4)] != 0;
    if (any || !owner) {
        uint crack = 0xffffffffu;
        for (int y = -1; y <= 1; ++y) for (int x = -1; x <= 1; ++x) {
            int2 c = int2(cell) + int2(x, y);
            if (metal::any(c < 0) || metal::any(c >= int2(size))) continue;
            uint4 o = owners[c.y * size.x + c.x];
            if (o[side]) crack = min(crack, o[side]);
            uint k = o[2 + side];
            if (!k || (k >> 21) <= best) continue;
            uint i = (k & 0x1fffffu) - 1;
            uint2 from(i % size.x, i / size.x);
            float4 m = float4(in.lastMotion.read(from));
            float2 d = distances(m.zw), w = wayOn(d, t);
            float2 a = (float2(from) + 0.5f + (uv * float2(size) - (float2(from) + 0.5f + m.xy * w.x)) * w.y / d.x) * inv;
            if (!inside(a) || !sameLayer(in.lastDepth.sample(nearestUV, a).x, half(m.z))) continue;
            best = k >> 21, oldAt = a, old = true;
        }
        if (old) return half4(mix(in.old.sample(linearUV, oldAt).rgb, with, rides ? half(ride.close) : 0.h), 1);
        if (!owner && crack != 0xffffffffu) owner = crack;  // (a crack between two pixels of one surface; at an edge, what is behind)
    }
    if (!owner) {  // in neither frame (behind a kart in the last one, past the edge in this one): the farther of what they show right here
        half n = max(in.depth.sample(nearestUV, uv).x, 0.h), l = max(in.lastDepth.sample(nearestUV, uv).x, 0.h);
        return half4((l < n ? in.old : in.now).sample(linearUV, uv).rgb, 1);
    }
    uint index = (owner & 0x1fffffu) - 1;
    uint2 from(index % size.x, index / size.x);
    half4 motion = in.motion.read(from);
    half z = in.depth.read(from).x;
    float2 v = float2(motion.xy) * inv, dist = distances(float2(motion.zw));
    float w = wayBack(dist, 1 - t);
    float2 a = uv + (1-w)*v, b = uv - w*v;
    half prev = in.lastDepth.sample(nearestUV, a).x;
    half cur = in.depth.sample(nearestUV, b).x;
    half4 ma = in.lastMotion.sample(nearestUV, a), mb = in.motion.sample(nearestUV, b);
    bool fromA = inside(a) && prev >= 0 && sameLayer(prev, motion.w);  // (its distance then)
    bool fromB = inside(b) && cur >= 0 && sameLayer(cur, z);
    // The surface found there must also move like this one. A kart's back and the road just behind it are at the same
    // distance: the road the kart uncovers took the kart's pixels from the last frame, a second bumper below the first.
    float slack = max(6.0f, 0.35f * length(float2(motion.xy)));
    // (its motion one frame earlier, at a constant speed: smaller, it was farther away)
    float2 before = float2(motion.xy) * dist.x / max(2 * dist.y - dist.x, 0.25f * dist.y);
    if (fromA) fromA = distance(float2(ma.xy), before) <= slack;
    if (fromB) fromB = distance(float2(mb.xy), float2(motion.xy)) <= slack;
    half3 left = in.old.sample(linearUV, a).rgb, right = in.now.sample(linearUV, b).rgb;
    half3 gap = abs(left-right);
    half most = max(max(gap.r,gap.g),gap.b);
    bool both = fromA && fromB;
    // Along the road's way or with the kart: whichever way the two frames agree in, seen a little coarser than the road's own pattern
    if (rides && distance(float2(motion.xy), ride.way) > 6) {
        half take = half(ride.close);
        if (both) {
            half3 road = abs(around(in.old, a, inv) - around(in.now, b, inv)), kart = abs(around(in.old, a2, inv) - around(in.now, b2, inv));
            half bright = 0.02h + max(max(left.r, left.g), left.b);
            half more = (max(max(road.r, road.g), road.b) - max(max(kart.r, kart.g), kart.b)) / bright;
            take *= smoothstep(0.02h, 0.15h, more);
        }
        if (take > 0) {
            half3 along = both ? mix(left, right, half(t)) : fromA ? left : fromB ? right : with;
            return half4(mix(along, with, take), 1);
        }
    }
    if (!fromA && !fromB) return half4(in.mid.read(xy).rgb,0);
    if (fromA != fromB) return half4(fromA ? left : right,1);
    // Bias conflicting samples towards the closer time. Never sample a
    // neighbouring HUD pixel to recover detail from a MetalFX midpoint.
    half disagree = smoothstep(0.055h, 0.32h, most);
    return half4(mix(left, right, mix(half(t), half(t > .5f), disagree)),1);
}

// The clean midpoint is kept with the pair: red and green in their own target,
// blue in the unused alpha of the early phase. All bits survive, in HDR too.
struct Pair {
    half4 early [[color(0)]], late [[color(1)]];
    half2 clean [[color(2)]];
};

fragment Pair resolve(Karts karts [[stage_in]], Inputs in,
                    device const uint4 *owners [[buffer(0)]], constant Resolve &p [[buffer(1)]], device const uint *tiles [[buffer(2)]]) {
    float4 position = karts.position;
    uint2 xy = uint2(position.xy);
    float2 uv = position.xy / float2(in.mid.get_width(), in.mid.get_height());
    uint2 size(in.motion.get_width(), in.motion.get_height());
    uint2 cell = uint2(uv * float2(size));
    float2 inv = 1.0f / float2(size);
    Ride ride = {0, 0};
    float2 at = uv * float2(size);
    rideNear(ride, at, karts.box0, karts.way0), rideNear(ride, at, karts.box1, karts.way1);
    rideNear(ride, at, karts.box2, karts.way2), rideNear(ride, at, karts.box3, karts.way3);
    half4 a = reconstruct(uv, xy, p.phase, 0, owners, tiles, ride, cell, size, inv, p, in);
    half4 b = reconstruct(uv, xy, 1-p.phase, 1, owners, tiles, ride, cell, size, inv, p, in);
    if (p.ui) {
        half4 overlay = in.ui.read(xy);
        if (a.w) a.rgb = a.rgb * (1-overlay.a) + overlay.rgb;
        if (b.w) b.rgb = b.rgb * (1-overlay.a) + overlay.rgb;
    }
    half3 clean = in.raw.read(xy).rgb;
    return {half4(a.rgb,clean.b), half4(b.rgb,1), clean.rg};
}

// The app may draw its HUD onto the midpoint after the MetalFX encode. Compare
// raw samples, before colour management, so even one-LSB text survives.
fragment half4 composite(float4 position [[position]],
                        texture2d<half, access::read> phase [[texture(0)]],
                        texture2d<half, access::read> base [[texture(1)]],
                        texture2d<half, access::read> final [[texture(2)]],
                        texture2d<half, access::write> late [[texture(3)]]) {
    uint2 xy = uint2(position.xy);
    half4 overlay = final.read(xy), early = phase.read(xy);
    // The second phase already contains its reconstructed colour. Patch
    // only the HUD pixels while the app still owns the original midpoint.
    if (any(half3(base.read(xy).rg, early.a) != overlay.rgb)) {
        late.write(overlay,xy);
        return overlay;
    }
    return half4(early.rgb,1);
}
