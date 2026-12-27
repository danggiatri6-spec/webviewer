#pragma once

// Heightmap PNG decoding for the webviewer host: 8-bit grayscale / RGB /
// grayscale+alpha / RGBA, non-interlaced, all five PNG scanline filters.
// The first channel / 255 becomes the normalized height, row-major with
// row 0 = top PNG row (= grid y 0 = min Y), matching the InRealm Viewer's
// InRealmAssetLoader::decodeHeightmapPng convention.

#include <cstdint>
#include <string>
#include <vector>

namespace wv {

struct HeightField {
    uint32_t width{0};
    uint32_t height{0};
    std::vector<float> normalized; // size = width * height, [0, 1]
};

// Decode an 8-bit PNG and return every pixel's first (red / gray) channel.
bool decodePngFirstChannel(const std::vector<uint8_t>& png_bytes,
                           uint32_t& out_width,
                           uint32_t& out_height,
                           std::vector<uint8_t>& out_first_channel,
                           std::string& out_error);

// Decode a terrain heightmap PNG into normalized heights.
bool decodeHeightmapPng(const std::vector<uint8_t>& png_bytes, HeightField& out, std::string& out_error);

} // namespace wv