#pragma once
// BC (DXT) texture blocks as ASTC 4x4 blocks, for GPUs that cannot read BC (iPhones before the A17 Pro): bc_astc.cpp
#include <cstddef>
#include <cstdint>
#include <vector>
namespace guest {
// fmt: GL_COMPRESSED_RGB(A)_S3TC_DXTn_EXT, 0x83F0 .. 0x83F3; empty when n is too short for w x h
std::vector<uint8_t> bc_to_astc4x4(unsigned fmt, int w, int h, const void* data, size_t n);
}  // namespace guest
