#include "webviewer/heightmap.h"

#include <zlib.h>

#include <algorithm>
#include <array>
#include <cstdlib>
#include <cstring>

namespace wv {

namespace {

constexpr uint32_t kMaxDim = 2048;
constexpr uint64_t kMaxPixels = 4ull * 1024 * 1024;
constexpr size_t kMaxPngBytes = 16ull * 1024 * 1024;

uint32_t readBE32(const uint8_t* p)
{
    return (static_cast<uint32_t>(p[0]) << 24) | (static_cast<uint32_t>(p[1]) << 16) |
           (static_cast<uint32_t>(p[2]) << 8) | static_cast<uint32_t>(p[3]);
}

int paeth(int a, int b, int c)
{
    const int p = a + b - c;
    const int pa = std::abs(p - a);
    const int pb = std::abs(p - b);
    const int pc = std::abs(p - c);
    if (pa <= pb && pa <= pc) return a;
    if (pb <= pc) return b;
    return c;
}

} // namespace

bool decodePngFirstChannel(const std::vector<uint8_t>& png_bytes,
                           uint32_t& out_width,
                           uint32_t& out_height,
                           std::vector<uint8_t>& out_first_channel,
                           std::string& out_error)
{
    static constexpr uint8_t kSig[8] = {0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A};
    if (png_bytes.size() < 33 || std::memcmp(png_bytes.data(), kSig, 8) != 0) {
        out_error = "Invalid PNG signature";
        return false;
    }
    if (png_bytes.size() > kMaxPngBytes) {
        out_error = "PNG exceeds maximum heightmap size";
        return false;
    }

    // IHDR must be the first chunk.
    if (readBE32(png_bytes.data() + 8) != 13 || std::memcmp(png_bytes.data() + 12, "IHDR", 4) != 0) {
        out_error = "PNG is missing a valid IHDR chunk";
        return false;
    }
    const uint32_t w = readBE32(png_bytes.data() + 16);
    const uint32_t h = readBE32(png_bytes.data() + 20);
    const uint8_t bit_depth = png_bytes[24];
    const uint8_t color_type = png_bytes[25];
    const uint8_t compression = png_bytes[26];
    const uint8_t filter = png_bytes[27];
    const uint8_t interlace = png_bytes[28];

    if (w < 2 || h < 2 || w > kMaxDim || h > kMaxDim ||
        static_cast<uint64_t>(w) * h > kMaxPixels) {
        out_error = "PNG dimensions are out of range";
        return false;
    }
    if (bit_depth != 8 || compression != 0 || filter != 0 || interlace != 0) {
        out_error = "PNG must be 8-bit, non-interlaced, with standard compression/filter methods";
        return false;
    }
    uint32_t channels = 0;
    switch (color_type) {
    case 0: channels = 1; break; // grayscale
    case 2: channels = 3; break; // RGB
    case 4: channels = 2; break; // gray + alpha
    case 6: channels = 4; break; // RGBA
    default:
        out_error = "PNG color type must be grayscale, RGB, gray+alpha or RGBA";
        return false;
    }

    // Collect IDAT payloads (skip the already validated 25-byte IHDR chunk).
    std::vector<uint8_t> idat;
    size_t pos = 8 + 12 + 13;
    bool seen_iend = false;
    while (pos + 12 <= png_bytes.size()) {
        const uint32_t len = readBE32(png_bytes.data() + pos);
        if (len > png_bytes.size() - pos - 12) {
            out_error = "PNG chunk length exceeds file size";
            return false;
        }
        const uint8_t* type = png_bytes.data() + pos + 4;
        const uint8_t* data = png_bytes.data() + pos + 8;
        if (std::memcmp(type, "IDAT", 4) == 0) {
            idat.insert(idat.end(), data, data + len);
            if (idat.size() > kMaxPngBytes) {
                out_error = "PNG compressed data exceeds limit";
                return false;
            }
        } else if (std::memcmp(type, "IEND", 4) == 0) {
            seen_iend = true;
            break;
        } else if (std::memcmp(type, "IHDR", 4) == 0) {
            out_error = "PNG has duplicate IHDR";
            return false;
        }
        pos += 12 + static_cast<size_t>(len);
    }
    if (!seen_iend || idat.empty()) {
        out_error = "PNG is missing IDAT data or IEND";
        return false;
    }

    const uint64_t stride = static_cast<uint64_t>(w) * channels;
    const uint64_t raw_size = (stride + 1) * h;
    if (raw_size > 64ull * 1024 * 1024) {
        out_error = "Decoded PNG exceeds size limit";
        return false;
    }
    std::vector<uint8_t> raw(static_cast<size_t>(raw_size));
    uLongf dest_len = static_cast<uLongf>(raw.size());
    const int zrc = uncompress(raw.data(), &dest_len, idat.data(), static_cast<uLong>(idat.size()));
    if (zrc != Z_OK || dest_len != raw.size()) {
        out_error = "PNG compressed data could not be inflated";
        return false;
    }

    // Unfilter scanlines in place.
    const size_t bpp = channels; // bytes per pixel for 8-bit samples
    std::vector<uint8_t> prev_row(static_cast<size_t>(stride), 0);
    std::vector<uint8_t> cur_row(static_cast<size_t>(stride), 0);
    out_first_channel.assign(static_cast<size_t>(w) * h, 0);
    for (uint32_t y = 0; y < h; ++y) {
        const uint8_t* src = raw.data() + static_cast<size_t>(y) * (stride + 1);
        const uint8_t filter_type = src[0];
        const uint8_t* row = src + 1;
        for (size_t x = 0; x < stride; ++x) {
            const int a = (x >= bpp) ? cur_row[x - bpp] : 0;
            const int b = prev_row[x];
            const int c = (x >= bpp) ? prev_row[x - bpp] : 0;
            int v = row[x];
            switch (filter_type) {
            case 0: break;
            case 1: v += a; break;
            case 2: v += b; break;
            case 3: v += (a + b) / 2; break;
            case 4: v += paeth(a, b, c); break;
            default:
                out_error = "PNG uses an unknown scanline filter";
                return false;
            }
            cur_row[x] = static_cast<uint8_t>(v & 0xFF);
        }
        for (uint32_t x = 0; x < w; ++x) {
            out_first_channel[static_cast<size_t>(y) * w + x] = cur_row[static_cast<size_t>(x) * channels];
        }
        prev_row.swap(cur_row);
    }

    out_width = w;
    out_height = h;
    return true;
}

bool decodeHeightmapPng(const std::vector<uint8_t>& png_bytes, HeightField& out, std::string& out_error)
{
    uint32_t w = 0, h = 0;
    std::vector<uint8_t> channel;
    if (!decodePngFirstChannel(png_bytes, w, h, channel, out_error)) return false;
    HeightField field;
    field.width = w;
    field.height = h;
    field.normalized.resize(channel.size());
    for (size_t i = 0; i < channel.size(); ++i) {
        field.normalized[i] = static_cast<float>(channel[i]) / 255.0f;
    }
    out = std::move(field);
    return true;
}

} // namespace wv