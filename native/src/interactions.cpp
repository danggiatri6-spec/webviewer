#include "webviewer/interactions.h"

#include <algorithm>
#include <cmath>
#include <set>

namespace wv {

namespace {

constexpr double kPi = 3.14159265358979323846;

std::string trimText(const std::string& s)
{
    size_t a = 0;
    size_t b = s.size();
    while (a < b && (s[a] == ' ' || s[a] == '\t' || s[a] == '\r' || s[a] == '\n')) ++a;
    while (b > a && (s[b - 1] == ' ' || s[b - 1] == '\t' || s[b - 1] == '\r' || s[b - 1] == '\n')) --b;
    return s.substr(a, b - a);
}

bool readNumArray3(const json::Value* v, float out[3])
{
    if (!v || !v->isArray() || v->array.size() != 3) return false;
    for (int i = 0; i < 3; ++i) {
        if (!v->array[i].isNumber() || !std::isfinite(v->array[i].number)) return false;
        out[i] = static_cast<float>(v->array[i].number);
    }
    return true;
}

float numberOr(const json::Value& obj, const char* key, float fallback)
{
    const json::Value* v = obj.find(key);
    if (!v || !v->isNumber() || !std::isfinite(v->number)) return fallback;
    return static_cast<float>(v->number);
}

void fillBounds(const ModelSpec& m, TouchSpec& t)
{
    t.has_bounds = m.has_bounds;
    t.center[0] = m.world_center[0];
    t.center[1] = m.world_center[1];
    t.center[2] = m.world_center[2];
    for (int i = 0; i < 3; ++i) {
        t.bounds_min[i] = m.bounds_min[i];
        t.bounds_max[i] = m.bounds_max[i];
    }
}

bool hasTouchBlock(const json::Value& entry)
{
    const json::Value* tv = entry.find("touch");
    return tv && !(tv->isBool() && tv->boolean == false);
}

std::string modelLabel(const ModelSpec& m)
{
    if (!m.name.empty()) return m.name;
    return m.id;
}

} // namespace

InteractionMap InteractionMap::defaultsForScene(const SceneRuntime& scene)
{
    InteractionMap map;
    for (const auto& m : scene.models()) {
        if (m.id.empty()) continue;
        TouchSpec t;
        t.entity = m.id;
        t.label = modelLabel(m);
        t.say = "你触碰了「" + t.label + "」。";
        t.distance = 10.0f;
        fillBounds(m, t);
        map.touchables_.push_back(std::move(t));
    }
    return map;
}

bool InteractionMap::loadFromJson(const json::Value& doc, const SceneRuntime& scene, std::string& out_error)
{
    if (!doc.isObject()) {
        out_error = "interactions document must be a JSON object";
        return false;
    }
    InteractionMap result;
    result.from_sidecar_ = true;

    if (const json::Value* player = doc.find("player")) {
        if (!player->isObject()) {
            out_error = "interactions.player must be an object";
            return false;
        }
        if (const json::Value* n = player->find("name")) {
            if (!n->isString()) {
                out_error = "interactions.player.name must be a string";
                return false;
            }
            std::string name = trimText(n->string);
            if (name.empty() || name.size() > 64) {
                out_error = "interactions.player.name must be 1..64 bytes";
                return false;
            }
            result.player_name_ = name;
        }
    }
    if (const json::Value* wallet = doc.find("wallet")) {
        if (!wallet->isObject()) {
            out_error = "interactions.wallet must be an object";
            return false;
        }
        if (const json::Value* cur = wallet->find("currency")) {
            if (!cur->isString() || cur->string.empty() || cur->string.size() > 8) {
                out_error = "interactions.wallet.currency must be a short non-empty string";
                return false;
            }
            result.currency_ = cur->string;
        }
        if (const json::Value* bal = wallet->find("startingBalance")) {
            if (!bal->isNumber() || bal->number < 0 || bal->number > 1e9 || std::floor(bal->number) != bal->number) {
                out_error = "interactions.wallet.startingBalance must be a non-negative integer";
                return false;
            }
            result.starting_balance_ = static_cast<int>(bal->number);
        }
    }

    const json::Value* models = doc.find("models");
    if (models) {
        if (!models->isObject()) {
            out_error = "interactions.models must be an object keyed by model id";
            return false;
        }
        std::set<std::string> seat_ids;
        for (const auto& kv : models->object) {
            const std::string& entity = kv.first;
            const json::Value& entry = kv.second;
            const ModelSpec* model = nullptr;
            for (const auto& m : scene.models()) {
                if (m.id == entity) {
                    model = &m;
                    break;
                }
            }
            if (!model) {
                out_error = "interactions.models references unknown model id '" + entity + "'";
                return false;
            }
            if (!entry.isObject()) {
                out_error = "interactions.models['" + entity + "'] must be an object";
                return false;
            }
            std::string label = modelLabel(*model);
            if (const json::Value* lv = entry.find("label")) {
                if (!lv->isString() || lv->string.size() > 160) {
                    out_error = "interactions label for '" + entity + "' must be a string up to 160 bytes";
                    return false;
                }
                if (!lv->string.empty()) label = lv->string;
            }

            // ---- touch ----
            bool touch_enabled = false;
            TouchSpec touch;
            touch.entity = entity;
            touch.label = label;
            touch.distance = 10.0f;
            fillBounds(*model, touch);
            if (const json::Value* tv = entry.find("touch")) {
                if (tv->isString()) {
                    touch.say = tv->string;
                    touch_enabled = true;
                } else if (tv->isObject()) {
                    const json::Value* say = tv->find("say");
                    if (say && say->isString()) touch.say = say->string;
                    const float dist = numberOr(*tv, "distance", 10.0f);
                    if (!std::isfinite(dist) || dist < 1.0f || dist > 200.0f) {
                        out_error = "interactions touch.distance for '" + entity + "' must be in [1, 200]";
                        return false;
                    }
                    touch.distance = dist;
                    touch_enabled = true;
                } else if (tv->isBool() && tv->boolean == false) {
                    touch_enabled = false;
                } else {
                    out_error = "interactions.models['" + entity + "'].touch must be a string, object or false";
                    return false;
                }
            }
            if (touch.say.size() > 1000) {
                out_error = "interactions touch line for '" + entity + "' is too long (max 1000 bytes)";
                return false;
            }

            // ---- seat ----
            if (const json::Value* sv = entry.find("seat")) {
                if (!sv->isObject()) {
                    out_error = "interactions seat for '" + entity + "' must be an object";
                    return false;
                }
                SeatSpec seat;
                seat.entity = entity;
                seat.label = label;
                seat.seat_id = entity + "_seat";
                if (const json::Value* id = sv->find("id")) {
                    if (!id->isString() || id->string.empty() || id->string.size() > 64) {
                        out_error = "interactions seat.id for '" + entity + "' must be a short string";
                        return false;
                    }
                    seat.seat_id = id->string;
                }
                if (!seat_ids.insert(seat.seat_id).second) {
                    out_error = "duplicate seat id: " + seat.seat_id;
                    return false;
                }
                float offset[3] = {0.0f, 0.0f, 0.0f};
                if (const json::Value* off = sv->find("offset")) {
                    if (!readNumArray3(off, offset)) {
                        out_error = "interactions seat.offset for '" + entity + "' must be an array of 3 numbers";
                        return false;
                    }
                }
                for (int i = 0; i < 3; ++i) seat.pos[i] = model->world_center[i] + offset[i];
                float yaw_deg = 0.0f;
                if (const json::Value* yv = sv->find("yaw")) {
                    if (!yv->isNumber() || !std::isfinite(yv->number)) {
                        out_error = "interactions seat.yaw for '" + entity + "' must be a number (degrees)";
                        return false;
                    }
                    yaw_deg = static_cast<float>(yv->number);
                }
                seat.yaw = static_cast<float>(yaw_deg * kPi / 180.0);
                seat.eye_height = numberOr(*sv, "eyeHeight", 0.85f);
                if (!std::isfinite(seat.eye_height) || seat.eye_height < 0.3f || seat.eye_height > 2.5f) {
                    out_error = "interactions seat.eyeHeight for '" + entity + "' must be in [0.3, 2.5]";
                    return false;
                }
                seat.range = numberOr(*sv, "range", 2.5f);
                if (!std::isfinite(seat.range) || seat.range < 0.5f || seat.range > 10.0f) {
                    out_error = "interactions seat.range for '" + entity + "' must be in [0.5, 10]";
                    return false;
                }
                if (!scene.pointVisible(seat.pos[0], seat.pos[1], seat.pos[2])) {
                    out_error = "interactions seat target for '" + entity + "' is outside the scene layer bounds";
                    return false;
                }
                result.seats_.push_back(seat);
                if (!hasTouchBlock(entry)) {
                    touch.say = "「" + label + "」可以坐下。按 X 坐下或站起。";
                    touch_enabled = true;
                }
            }

            // ---- pay ----
            if (const json::Value* pv = entry.find("pay")) {
                if (!pv->isObject()) {
                    out_error = "interactions pay for '" + entity + "' must be an object";
                    return false;
                }
                PayTargetSpec pay;
                pay.entity = entity;
                pay.label = label;
                if (const json::Value* l = pv->find("label")) {
                    if (!l->isString() || l->string.size() > 160) {
                        out_error = "interactions pay.label for '" + entity + "' must be a string";
                        return false;
                    }
                    if (!l->string.empty()) pay.label = l->string;
                }
                pay.thank = "谢谢你的 " + result.currency_ + "%amount。";
                if (const json::Value* th = pv->find("thank")) {
                    if (!th->isString() || th->string.size() > 500) {
                        out_error = "interactions pay.thank for '" + entity + "' must be a string up to 500 bytes";
                        return false;
                    }
                    pay.thank = th->string;
                }
                if (const json::Value* ma = pv->find("maxAmount")) {
                    if (!ma->isNumber() || ma->number < 1 || ma->number > 1e9 || std::floor(ma->number) != ma->number) {
                        out_error = "interactions pay.maxAmount for '" + entity + "' must be a positive integer";
                        return false;
                    }
                    pay.max_amount = static_cast<int>(ma->number);
                }
                if (const json::Value* pr = pv->find("presets")) {
                    if (!pr->isArray() || pr->array.empty() || pr->array.size() > 6) {
                        out_error = "interactions pay.presets for '" + entity + "' must be 1..6 integers";
                        return false;
                    }
                    pay.presets.clear();
                    for (const auto& v : pr->array) {
                        if (!v.isNumber() || v.number < 1 || v.number > pay.max_amount ||
                            std::floor(v.number) != v.number) {
                            out_error = "interactions pay.presets for '" + entity + "' contains an invalid amount";
                            return false;
                        }
                        pay.presets.push_back(static_cast<int>(v.number));
                    }
                }
                result.pay_targets_.push_back(pay);
                if (!hasTouchBlock(entry)) {
                    touch.say = "「" + label + "」可以付款。按 P 打开付款窗口。";
                    touch_enabled = true;
                }
            }

            if (touch_enabled) result.touchables_.push_back(std::move(touch));
        }
    }

    *this = std::move(result);
    return true;
}

const TouchSpec* InteractionMap::findTouch(const std::string& entity) const
{
    for (const auto& t : touchables_) {
        if (t.entity == entity) return &t;
    }
    return nullptr;
}

const SeatSpec* InteractionMap::findSeat(const std::string& seat_id_or_entity) const
{
    for (const auto& s : seats_) {
        if (s.seat_id == seat_id_or_entity) return &s;
    }
    for (const auto& s : seats_) {
        if (s.entity == seat_id_or_entity) return &s;
    }
    return nullptr;
}

const PayTargetSpec* InteractionMap::findPayTarget(const std::string& entity) const
{
    for (const auto& p : pay_targets_) {
        if (p.entity == entity) return &p;
    }
    return nullptr;
}

json::Value InteractionMap::toApiJson() const
{
    using json::Value;
    Value root = Value::objectValue();
    {
        Value player = Value::objectValue();
        player["name"] = Value::stringValue(player_name_);
        root["player"] = std::move(player);
    }
    {
        Value wallet = Value::objectValue();
        wallet["currency"] = Value::stringValue(currency_);
        wallet["startingBalance"] = Value::numberValue(starting_balance_);
        root["wallet"] = std::move(wallet);
    }
    {
        Value arr = Value::arrayValue();
        for (const auto& t : touchables_) {
            Value tv = Value::objectValue();
            tv["entity"] = Value::stringValue(t.entity);
            tv["label"] = Value::stringValue(t.label);
            tv["say"] = Value::stringValue(t.say);
            tv["distance"] = Value::numberValue(t.distance);
            Value c = Value::arrayValue();
            for (int i = 0; i < 3; ++i) c.push(Value::numberValue(t.center[i]));
            tv["center"] = std::move(c);
            if (t.has_bounds) {
                Value b = Value::objectValue();
                Value bmin = Value::arrayValue();
                Value bmax = Value::arrayValue();
                for (int i = 0; i < 3; ++i) {
                    bmin.push(Value::numberValue(t.bounds_min[i]));
                    bmax.push(Value::numberValue(t.bounds_max[i]));
                }
                b["min"] = std::move(bmin);
                b["max"] = std::move(bmax);
                tv["bounds"] = std::move(b);
            }
            arr.push(std::move(tv));
        }
        root["touchables"] = std::move(arr);
    }
    {
        Value arr = Value::arrayValue();
        for (const auto& s : seats_) {
            Value sv = Value::objectValue();
            sv["seatId"] = Value::stringValue(s.seat_id);
            sv["entity"] = Value::stringValue(s.entity);
            sv["label"] = Value::stringValue(s.label);
            Value p = Value::arrayValue();
            for (int i = 0; i < 3; ++i) p.push(Value::numberValue(s.pos[i]));
            sv["pos"] = std::move(p);
            sv["yaw"] = Value::numberValue(s.yaw);
            sv["eyeHeight"] = Value::numberValue(s.eye_height);
            sv["range"] = Value::numberValue(s.range);
            arr.push(std::move(sv));
        }
        root["seats"] = std::move(arr);
    }
    {
        Value arr = Value::arrayValue();
        for (const auto& p : pay_targets_) {
            Value pv = Value::objectValue();
            pv["entity"] = Value::stringValue(p.entity);
            pv["label"] = Value::stringValue(p.label);
            Value pr = Value::arrayValue();
            for (int v : p.presets) pr.push(Value::numberValue(v));
            pv["presets"] = std::move(pr);
            pv["maxAmount"] = Value::numberValue(p.max_amount);
            pv["thank"] = Value::stringValue(p.thank);
            arr.push(std::move(pv));
        }
        root["payTargets"] = std::move(arr);
    }
    return root;
}

} // namespace wv