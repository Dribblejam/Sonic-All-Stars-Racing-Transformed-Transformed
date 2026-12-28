MetalFX Multi Frame Generation, github.com/elixss/metalfx-multi-frame-generation, commit 01e8de4 (MIT, see LICENSE). From
Sources/MFG.metal, MFGKernels.h, MFGKernels.m. Used by FRAME GENERATION (platform/ios/ios_framegen.mm) and the cost test (ios_replay.mm, perf=11).
Changed here (marked SAART+, 2026-12-23): 4-channel motion (zw: 1 - depth now and in the last frame, w negative: an object with its own motion);
points move at a constant speed in space, not on the screen; surfaces only the last frame showed are carried on; around karts the picture goes
along with the kart where that matches better (shadow, smoke, flames); the larger scratch set these need.
