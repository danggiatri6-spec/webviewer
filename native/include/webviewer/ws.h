#pragma once

// RFC 6455 WebSocket primitives (SHA-1 accept key, frame codec) used by the
// webviewer host. Transport-agnostic so they are unit-testable.

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace wv::ws {

constexpr uint8_t kOpContinuation = 0x0;
constexpr uint8_t kOpText = 0x1;
constexpr uint8_t kOpBinary = 0x2;
constexpr uint8_t kOpClose = 0x8;
constexpr uint8_t kOpPing = 0x9;
constexpr uint8_t kOpPong = 0xA;

constexpr size_t kMaxMessageBytes = 1 * 1024 * 1024;

std::string base64Encode(const uint8_t* data, size_t len);
std::string base64Encode(const std::string& bytes);

// Compute SHA-1 over a byte buffer (20-byte digest).
std::string sha1Raw(const uint8_t* data, size_t len);
std::string sha1Raw(const std::string& bytes);

// Sec-WebSocket-Accept for a client's Sec-WebSocket-Key.
std::string acceptKey(const std::string& client_key);

struct Frame {
    uint8_t opcode{kOpText};
    bool fin{true};
    std::string payload;
};

enum class DecodeResult { Ok, NeedMore, Error };

// Attempt to decode one frame from buf starting at offset. On Ok, advances
// offset and fills out. Enforces: client frames must be masked, RSV bits 0,
// control frames unfragmented and <= 125 bytes, payload <= kMaxMessageBytes.
DecodeResult decodeFrame(const std::vector<uint8_t>& buf, size_t& offset, Frame& out, std::string& error);

// Encode a server (unmasked) frame.
std::string encodeFrame(uint8_t opcode, const std::string& payload, bool fin = true);

// Encode a client (masked) frame. Used by tests and the protocol client.
std::string encodeClientFrame(uint8_t opcode, const std::string& payload, uint32_t mask, bool fin = true);

} // namespace wv::ws