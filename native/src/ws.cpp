#include "webviewer/ws.h"

#include <array>
#include <cstring>

namespace wv::ws {

namespace {

std::string toBytes(const std::array<uint32_t, 5>& words)
{
    std::string out;
    out.resize(20);
    for (int i = 0; i < 5; ++i) {
        out[i * 4 + 0] = static_cast<char>((words[i] >> 24) & 0xFF);
        out[i * 4 + 1] = static_cast<char>((words[i] >> 16) & 0xFF);
        out[i * 4 + 2] = static_cast<char>((words[i] >> 8) & 0xFF);
        out[i * 4 + 3] = static_cast<char>(words[i] & 0xFF);
    }
    return out;
}

} // namespace

std::string base64Encode(const uint8_t* data, size_t len)
{
    static constexpr char kTable[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string out;
    out.reserve(((len + 2) / 3) * 4);
    size_t i = 0;
    while (i + 3 <= len) {
        const uint32_t v = (static_cast<uint32_t>(data[i]) << 16) | (static_cast<uint32_t>(data[i + 1]) << 8) |
                           data[i + 2];
        out.push_back(kTable[(v >> 18) & 0x3F]);
        out.push_back(kTable[(v >> 12) & 0x3F]);
        out.push_back(kTable[(v >> 6) & 0x3F]);
        out.push_back(kTable[v & 0x3F]);
        i += 3;
    }
    if (i < len) {
        const bool two = (i + 2 == len);
        uint32_t v = static_cast<uint32_t>(data[i]) << 16;
        if (two) v |= static_cast<uint32_t>(data[i + 1]) << 8;
        out.push_back(kTable[(v >> 18) & 0x3F]);
        out.push_back(kTable[(v >> 12) & 0x3F]);
        out.push_back(two ? kTable[(v >> 6) & 0x3F] : '=');
        out.push_back('=');
    }
    return out;
}

std::string base64Encode(const std::string& bytes)
{
    return base64Encode(reinterpret_cast<const uint8_t*>(bytes.data()), bytes.size());
}

std::string sha1Raw(const uint8_t* data, size_t len)
{
    uint32_t h[5] = {0x67452301u, 0xEFCDAB89u, 0x98BADCFEu, 0x10325476u, 0xC3D2E1F0u};
    const uint64_t bit_len = static_cast<uint64_t>(len) * 8;
    std::vector<uint8_t> msg(data, data + len);
    msg.push_back(0x80);
    while (msg.size() % 64 != 56) msg.push_back(0);
    for (int i = 7; i >= 0; --i) msg.push_back(static_cast<uint8_t>((bit_len >> (i * 8)) & 0xFF));

    auto rol = [](uint32_t v, int n) { return (v << n) | (v >> (32 - n)); };
    for (size_t chunk = 0; chunk < msg.size(); chunk += 64) {
        uint32_t w[80];
        for (int i = 0; i < 16; ++i) {
            const uint8_t* p = msg.data() + chunk + i * 4;
            w[i] = (static_cast<uint32_t>(p[0]) << 24) | (static_cast<uint32_t>(p[1]) << 16) |
                   (static_cast<uint32_t>(p[2]) << 8) | p[3];
        }
        for (int i = 16; i < 80; ++i) w[i] = rol(w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16], 1);
        uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4];
        for (int i = 0; i < 80; ++i) {
            uint32_t f = 0, k = 0;
            if (i < 20) { f = (b & c) | ((~b) & d); k = 0x5A827999u; }
            else if (i < 40) { f = b ^ c ^ d; k = 0x6ED9EBA1u; }
            else if (i < 60) { f = (b & c) | (b & d) | (c & d); k = 0x8F1BBCDCu; }
            else { f = b ^ c ^ d; k = 0xCA62C1D6u; }
            const uint32_t t = rol(a, 5) + f + e + k + w[i];
            e = d; d = c; c = rol(b, 30); b = a; a = t;
        }
        h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e;
    }
    return toBytes({h[0], h[1], h[2], h[3], h[4]});
}

std::string sha1Raw(const std::string& bytes)
{
    return sha1Raw(reinterpret_cast<const uint8_t*>(bytes.data()), bytes.size());
}

std::string acceptKey(const std::string& client_key)
{
    static const char kGuid[] = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
    const std::string combined = client_key + kGuid;
    const std::string digest = sha1Raw(combined);
    return base64Encode(reinterpret_cast<const uint8_t*>(digest.data()), digest.size());
}

DecodeResult decodeFrame(const std::vector<uint8_t>& buf, size_t& offset, Frame& out, std::string& error)
{
    if (buf.size() - offset < 2) return DecodeResult::NeedMore;
    const size_t start = offset;
    const uint8_t b0 = buf[start];
    const uint8_t b1 = buf[start + 1];
    const bool fin = (b0 & 0x80) != 0;
    const uint8_t rsv = static_cast<uint8_t>(b0 & 0x70);
    const uint8_t opcode = static_cast<uint8_t>(b0 & 0x0F);
    const bool masked = (b1 & 0x80) != 0;
    uint64_t plen = static_cast<uint64_t>(b1 & 0x7F);
    size_t header = 2;
    if (rsv != 0) {
        error = "RSV bits must be zero";
        return DecodeResult::Error;
    }
    if (!masked) {
        error = "client frames must be masked";
        return DecodeResult::Error;
    }
    if (plen == 126) {
        if (buf.size() - start < 4) return DecodeResult::NeedMore;
        plen = (static_cast<uint64_t>(buf[start + 2]) << 8) | buf[start + 3];
        header = 4;
    } else if (plen == 127) {
        if (buf.size() - start < 10) return DecodeResult::NeedMore;
        plen = 0;
        for (int i = 0; i < 8; ++i) plen = (plen << 8) | buf[start + 2 + i];
        header = 10;
    }
    const bool is_control = (opcode & 0x08) != 0;
    if (is_control) {
        if (!fin) {
            error = "control frames must not be fragmented";
            return DecodeResult::Error;
        }
        if (plen > 125) {
            error = "control frame payload too large";
            return DecodeResult::Error;
        }
    }
    if (plen > kMaxMessageBytes) {
        error = "frame payload exceeds limit";
        return DecodeResult::Error;
    }
    if (buf.size() - start < header + 4 + plen) return DecodeResult::NeedMore;

    const uint8_t* mask = buf.data() + start + header;
    const uint8_t* payload = mask + 4;
    out.opcode = opcode;
    out.fin = fin;
    out.payload.resize(static_cast<size_t>(plen));
    for (size_t i = 0; i < static_cast<size_t>(plen); ++i) {
        out.payload[i] = static_cast<char>(payload[i] ^ mask[i & 3]);
    }
    offset = start + header + 4 + static_cast<size_t>(plen);
    return DecodeResult::Ok;
}

std::string encodeFrame(uint8_t opcode, const std::string& payload, bool fin)
{
    std::string out;
    out.reserve(payload.size() + 10);
    out.push_back(static_cast<char>((fin ? 0x80 : 0x00) | (opcode & 0x0F)));
    const size_t n = payload.size();
    if (n < 126) {
        out.push_back(static_cast<char>(n));
    } else if (n <= 0xFFFF) {
        out.push_back(static_cast<char>(126));
        out.push_back(static_cast<char>((n >> 8) & 0xFF));
        out.push_back(static_cast<char>(n & 0xFF));
    } else {
        out.push_back(static_cast<char>(127));
        for (int i = 7; i >= 0; --i) out.push_back(static_cast<char>((static_cast<uint64_t>(n) >> (i * 8)) & 0xFF));
    }
    out += payload;
    return out;
}

std::string encodeClientFrame(uint8_t opcode, const std::string& payload, uint32_t mask, bool fin)
{
    std::string out;
    out.push_back(static_cast<char>((fin ? 0x80 : 0x00) | (opcode & 0x0F)));
    const size_t n = payload.size();
    if (n < 126) {
        out.push_back(static_cast<char>(0x80 | n));
    } else if (n <= 0xFFFF) {
        out.push_back(static_cast<char>(0x80 | 126));
        out.push_back(static_cast<char>((n >> 8) & 0xFF));
        out.push_back(static_cast<char>(n & 0xFF));
    } else {
        out.push_back(static_cast<char>(0x80 | 127));
        for (int i = 7; i >= 0; --i) out.push_back(static_cast<char>((static_cast<uint64_t>(n) >> (i * 8)) & 0xFF));
    }
    const uint8_t m[4] = {
        static_cast<uint8_t>(mask & 0xFF),
        static_cast<uint8_t>((mask >> 8) & 0xFF),
        static_cast<uint8_t>((mask >> 16) & 0xFF),
        static_cast<uint8_t>((mask >> 24) & 0xFF),
    };
    out.append(reinterpret_cast<const char*>(m), 4);
    for (size_t i = 0; i < n; ++i) {
        out.push_back(static_cast<char>(static_cast<uint8_t>(payload[i]) ^ m[i & 3]));
    }
    return out;
}

} // namespace wv::ws