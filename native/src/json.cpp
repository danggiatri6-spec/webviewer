#include "webviewer/json.h"

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace wv::json {

Value Value::booleanValue(bool b)
{
    Value v;
    v.type = Type::Bool;
    v.boolean = b;
    return v;
}

Value Value::numberValue(double n)
{
    Value v;
    v.type = Type::Number;
    v.number = n;
    return v;
}

Value Value::stringValue(std::string s)
{
    Value v;
    v.type = Type::String;
    v.string = std::move(s);
    return v;
}

Value Value::arrayValue()
{
    Value v;
    v.type = Type::Array;
    return v;
}

Value Value::objectValue()
{
    Value v;
    v.type = Type::Object;
    return v;
}

Value& Value::operator[](const std::string& key)
{
    if (type != Type::Object) {
        type = Type::Object;
        object.clear();
    }
    for (auto& kv : object) {
        if (kv.first == key) return kv.second;
    }
    object.emplace_back(key, Value());
    return object.back().second;
}

const Value* Value::find(const std::string& key) const
{
    if (type != Type::Object) return nullptr;
    for (const auto& kv : object) {
        if (kv.first == key) return &kv.second;
    }
    return nullptr;
}

Value* Value::find(const std::string& key)
{
    if (type != Type::Object) return nullptr;
    for (auto& kv : object) {
        if (kv.first == key) return &kv.second;
    }
    return nullptr;
}

void Value::push(Value v)
{
    if (type != Type::Array) {
        type = Type::Array;
        array.clear();
    }
    array.push_back(std::move(v));
}

namespace {

void dumpString(const std::string& s, std::string& out)
{
    out.push_back('"');
    for (unsigned char c : s) {
        switch (c) {
        case '"': out += "\\\""; break;
        case '\\': out += "\\\\"; break;
        case '\b': out += "\\b"; break;
        case '\f': out += "\\f"; break;
        case '\n': out += "\\n"; break;
        case '\r': out += "\\r"; break;
        case '\t': out += "\\t"; break;
        default:
            if (c < 0x20) {
                char buf[8];
                std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned>(c));
                out += buf;
            } else {
                out.push_back(static_cast<char>(c));
            }
        }
    }
    out.push_back('"');
}

void dumpValue(const Value& v, std::string& out)
{
    switch (v.type) {
    case Value::Type::Null: out += "null"; break;
    case Value::Type::Bool: out += v.boolean ? "true" : "false"; break;
    case Value::Type::Number: {
        if (!std::isfinite(v.number)) {
            out += "null";
            break;
        }
        char buf[48];
        if (v.number == std::floor(v.number) && std::fabs(v.number) < 1e15) {
            std::snprintf(buf, sizeof(buf), "%.0f", v.number);
        } else {
            std::snprintf(buf, sizeof(buf), "%.10g", v.number);
        }
        out += buf;
        break;
    }
    case Value::Type::String: dumpString(v.string, out); break;
    case Value::Type::Array: {
        out.push_back('[');
        for (size_t i = 0; i < v.array.size(); ++i) {
            if (i) out.push_back(',');
            dumpValue(v.array[i], out);
        }
        out.push_back(']');
        break;
    }
    case Value::Type::Object: {
        out.push_back('{');
        for (size_t i = 0; i < v.object.size(); ++i) {
            if (i) out.push_back(',');
            dumpString(v.object[i].first, out);
            out.push_back(':');
            dumpValue(v.object[i].second, out);
        }
        out.push_back('}');
        break;
    }
    }
}

class Parser {
public:
    Parser(const char* data, size_t size) : data_(data), size_(size) {}

    bool parse(Value& out)
    {
        skipWs();
        if (!parseValue(out, 0)) return false;
        skipWs();
        if (pos_ != size_) return fail("trailing characters after JSON value");
        return true;
    }

    const std::string& error() const { return error_; }

private:
    const char* data_;
    size_t size_;
    size_t pos_ = 0;
    std::string error_;

    bool fail(const char* msg)
    {
        if (error_.empty()) error_ = std::string(msg) + " at byte " + std::to_string(pos_);
        return false;
    }

    void skipWs()
    {
        while (pos_ < size_) {
            const char c = data_[pos_];
            if (c == ' ' || c == '\t' || c == '\n' || c == '\r') {
                ++pos_;
                continue;
            }
            break;
        }
    }

    bool parseValue(Value& out, int depth)
    {
        if (depth > 64) return fail("JSON nesting too deep");
        skipWs();
        if (pos_ >= size_) return fail("unexpected end of JSON");
        const char c = data_[pos_];
        if (c == '{') return parseObject(out, depth);
        if (c == '[') return parseArray(out, depth);
        if (c == '"') {
            out.type = Value::Type::String;
            return parseString(out.string);
        }
        if (matchLiteral("true")) { out.type = Value::Type::Bool; out.boolean = true; return true; }
        if (matchLiteral("false")) { out.type = Value::Type::Bool; out.boolean = false; return true; }
        if (matchLiteral("null")) { out.type = Value::Type::Null; return true; }
        if (c == '-' || (c >= '0' && c <= '9')) return parseNumber(out);
        return fail("unexpected character");
    }

    bool matchLiteral(const char* lit)
    {
        const size_t n = std::strlen(lit);
        if (size_ - pos_ < n || std::memcmp(data_ + pos_, lit, n) != 0) return false;
        pos_ += n;
        return true;
    }

    bool parseObject(Value& out, int depth)
    {
        out.type = Value::Type::Object;
        out.object.clear();
        ++pos_;
        skipWs();
        if (pos_ < size_ && data_[pos_] == '}') { ++pos_; return true; }
        while (true) {
            skipWs();
            if (pos_ >= size_ || data_[pos_] != '"') return fail("expected object key");
            std::string key;
            if (!parseString(key)) return false;
            skipWs();
            if (pos_ >= size_ || data_[pos_] != ':') return fail("expected ':'");
            ++pos_;
            Value value;
            if (!parseValue(value, depth + 1)) return false;
            for (const auto& kv : out.object) {
                if (kv.first == key) return fail("duplicate object key");
            }
            out.object.emplace_back(std::move(key), std::move(value));
            skipWs();
            if (pos_ >= size_) return fail("unterminated object");
            const char c = data_[pos_];
            if (c == ',') { ++pos_; continue; }
            if (c == '}') { ++pos_; return true; }
            return fail("expected ',' or '}'");
        }
    }

    bool parseArray(Value& out, int depth)
    {
        out.type = Value::Type::Array;
        out.array.clear();
        ++pos_;
        skipWs();
        if (pos_ < size_ && data_[pos_] == ']') { ++pos_; return true; }
        while (true) {
            Value value;
            if (!parseValue(value, depth + 1)) return false;
            out.array.push_back(std::move(value));
            skipWs();
            if (pos_ >= size_) return fail("unterminated array");
            const char c = data_[pos_];
            if (c == ',') { ++pos_; continue; }
            if (c == ']') { ++pos_; return true; }
            return fail("expected ',' or ']'");
        }
    }

    static void appendUtf8(std::string& out, unsigned cp)
    {
        if (cp <= 0x7F) {
            out.push_back(static_cast<char>(cp));
        } else if (cp <= 0x7FF) {
            out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else if (cp <= 0xFFFF) {
            out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else {
            out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        }
    }

    bool parseHex4(unsigned& out)
    {
        if (size_ - pos_ < 4) return fail("truncated \\u escape");
        unsigned v = 0;
        for (int i = 0; i < 4; ++i) {
            const char c = data_[pos_++];
            v <<= 4;
            if (c >= '0' && c <= '9') v |= static_cast<unsigned>(c - '0');
            else if (c >= 'a' && c <= 'f') v |= static_cast<unsigned>(c - 'a' + 10);
            else if (c >= 'A' && c <= 'F') v |= static_cast<unsigned>(c - 'A' + 10);
            else return fail("invalid \\u escape");
        }
        out = v;
        return true;
    }

    bool parseString(std::string& out)
    {
        out.clear();
        ++pos_; // opening quote
        while (pos_ < size_) {
            const unsigned char c = static_cast<unsigned char>(data_[pos_++]);
            if (c == '"') return true;
            if (c < 0x20) return fail("unescaped control character in string");
            if (c != '\\') {
                out.push_back(static_cast<char>(c));
                continue;
            }
            if (pos_ >= size_) return fail("unterminated escape");
            const char e = data_[pos_++];
            switch (e) {
            case '"': out.push_back('"'); break;
            case '\\': out.push_back('\\'); break;
            case '/': out.push_back('/'); break;
            case 'b': out.push_back('\b'); break;
            case 'f': out.push_back('\f'); break;
            case 'n': out.push_back('\n'); break;
            case 'r': out.push_back('\r'); break;
            case 't': out.push_back('\t'); break;
            case 'u': {
                unsigned cp = 0;
                if (!parseHex4(cp)) return false;
                if (cp >= 0xD800 && cp <= 0xDBFF) {
                    if (size_ - pos_ < 2 || data_[pos_] != '\\' || data_[pos_ + 1] != 'u') {
                        return fail("unpaired high surrogate");
                    }
                    pos_ += 2;
                    unsigned low = 0;
                    if (!parseHex4(low)) return false;
                    if (low < 0xDC00 || low > 0xDFFF) return fail("invalid low surrogate");
                    cp = 0x10000 + ((cp - 0xD800) << 10) + (low - 0xDC00);
                } else if (cp >= 0xDC00 && cp <= 0xDFFF) {
                    return fail("unpaired low surrogate");
                }
                appendUtf8(out, cp);
                break;
            }
            default: return fail("invalid escape sequence");
            }
        }
        return fail("unterminated string");
    }

    bool parseNumber(Value& out)
    {
        const size_t start = pos_;
        if (data_[pos_] == '-') ++pos_;
        if (pos_ >= size_) return fail("invalid number");
        if (data_[pos_] == '0') {
            ++pos_;
        } else if (data_[pos_] >= '1' && data_[pos_] <= '9') {
            while (pos_ < size_ && data_[pos_] >= '0' && data_[pos_] <= '9') ++pos_;
        } else {
            return fail("invalid number");
        }
        if (pos_ < size_ && data_[pos_] == '.') {
            ++pos_;
            if (pos_ >= size_ || data_[pos_] < '0' || data_[pos_] > '9') return fail("invalid number fraction");
            while (pos_ < size_ && data_[pos_] >= '0' && data_[pos_] <= '9') ++pos_;
        }
        if (pos_ < size_ && (data_[pos_] == 'e' || data_[pos_] == 'E')) {
            ++pos_;
            if (pos_ < size_ && (data_[pos_] == '+' || data_[pos_] == '-')) ++pos_;
            if (pos_ >= size_ || data_[pos_] < '0' || data_[pos_] > '9') return fail("invalid number exponent");
            while (pos_ < size_ && data_[pos_] >= '0' && data_[pos_] <= '9') ++pos_;
        }
        const std::string token(data_ + start, pos_ - start);
        char* end = nullptr;
        const double d = std::strtod(token.c_str(), &end);
        if (!end || *end != '\0' || !std::isfinite(d)) return fail("invalid or non-finite number");
        out.type = Value::Type::Number;
        out.number = d;
        return true;
    }
};

} // namespace

std::string Value::dump() const
{
    std::string out;
    out.reserve(256);
    dumpValue(*this, out);
    return out;
}

bool Value::parse(const std::string& text, Value& out, std::string& error)
{
    Parser p(text.data(), text.size());
    Value tmp;
    if (!p.parse(tmp)) {
        error = p.error();
        return false;
    }
    out = std::move(tmp);
    error.clear();
    return true;
}

} // namespace wv::json