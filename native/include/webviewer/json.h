#pragma once

// Minimal JSON value / parser / serializer for the webviewer host.
// Bounded recursion, duplicate-key rejection, no external dependencies.

#include <string>
#include <utility>
#include <vector>

namespace wv::json {

class Value {
public:
    enum class Type { Null, Bool, Number, String, Array, Object };

    Type type = Type::Null;
    bool boolean = false;
    double number = 0.0;
    std::string string;
    std::vector<Value> array;
    std::vector<std::pair<std::string, Value>> object;

    Value() = default;

    static Value null() { return Value(); }
    static Value booleanValue(bool b);
    static Value numberValue(double n);
    static Value stringValue(std::string s);
    static Value arrayValue();
    static Value objectValue();

    bool isNull() const { return type == Type::Null; }
    bool isBool() const { return type == Type::Bool; }
    bool isNumber() const { return type == Type::Number; }
    bool isString() const { return type == Type::String; }
    bool isArray() const { return type == Type::Array; }
    bool isObject() const { return type == Type::Object; }

    // Object helpers (no-ops / nullptr when the type is wrong).
    Value& operator[](const std::string& key);
    const Value* find(const std::string& key) const;
    Value* find(const std::string& key);
    bool has(const std::string& key) const { return find(key) != nullptr; }

    // Array helper.
    void push(Value v);

    // Convenience typed accessors with defaults.
    double num(double fallback = 0.0) const { return type == Type::Number ? number : fallback; }
    bool flag(bool fallback = false) const { return type == Type::Bool ? boolean : fallback; }
    std::string text(const std::string& fallback = std::string()) const
    {
        return type == Type::String ? string : fallback;
    }

    std::string dump() const;

    // Strict parser: the whole text must be one JSON value.
    static bool parse(const std::string& text, Value& out, std::string& error);
};

// Free-function form of Value::parse.
inline bool parse(const std::string& text, Value& out, std::string& error)
{
    return Value::parse(text, out, error);
}

} // namespace wv::json