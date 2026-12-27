// WebAssembly entry points for the InRealm WebViewer shared core.
//
// The SAME C++ modules that power the native host — SceneRuntime
// (local_scene_pack + visibility_policy + heightmap), PlayerWorld and
// InteractionMap — are compiled with Emscripten into web/wasm/wvcore.{js,wasm}.
// The standalone (no PC) web mode loads this module in the browser and drives
// physics / visibility / sit-stand / touch / pay-validation through it instead
// of re-implementing the rules in JavaScript. Chat, the sandbox wallet balance
// and the UI stay in JS (see web/src/wasmcore.js / localhost.js).
//
// Memory model: the .inrealm pack and the optional interactions JSON are
// written into the Emscripten MEMFS by JS before calling wv_load(); returned
// strings are static buffers owned by the module and valid until the next call.

#include "webviewer/interactions.h"
#include "webviewer/json.h"
#include "webviewer/player_world.h"
#include "webviewer/scene.h"

#include <emscripten/emscripten.h>

#include <cmath>
#include <cstdio>
#include <fstream>
#include <iterator>
#include <memory>
#include <string>

namespace {

wv::SceneRuntime* g_scene = nullptr;
std::unique_ptr<wv::PlayerWorld> g_world;
wv::InteractionMap g_interactions;
std::string g_error;
std::string g_scene_json;
std::string g_interactions_json;
std::string g_result_json;

bool rayBox(const float o[3], const float d[3], const float mn[3], const float mx[3], float max_t, float& out_t)
{
    float tmin = 0.0f;
    float tmax = max_t;
    for (int i = 0; i < 3; ++i) {
        if (std::fabs(d[i]) < 1e-8f) {
            if (o[i] < mn[i] || o[i] > mx[i]) return false;
            continue;
        }
        float t1 = (mn[i] - o[i]) / d[i];
        float t2 = (mx[i] - o[i]) / d[i];
        if (t1 > t2) std::swap(t1, t2);
        tmin = std::max(tmin, t1);
        tmax = std::min(tmax, t2);
        if (tmin > tmax) return false;
    }
    out_t = tmin;
    return true;
}

float distanceToBox(const float p[3], const float mn[3], const float mx[3])
{
    float d2 = 0.0f;
    for (int i = 0; i < 3; ++i) {
        if (p[i] < mn[i]) d2 += (mn[i] - p[i]) * (mn[i] - p[i]);
        else if (p[i] > mx[i]) d2 += (p[i] - mx[i]) * (p[i] - mx[i]);
    }
    return std::sqrt(d2);
}

const char* setError(const std::string& e)
{
    g_error = e;
    return g_error.c_str();
}

void buildStateJson()
{
    using wv::json::Value;
    const wv::PlayerState& s = g_world->state();
    Value o = Value::objectValue();
    o["x"] = Value::numberValue(s.x);
    o["y"] = Value::numberValue(s.y);
    o["z"] = Value::numberValue(s.z);
    o["yaw"] = Value::numberValue(s.yaw);
    o["pitch"] = Value::numberValue(s.pitch);
    o["onGround"] = Value::booleanValue(s.on_ground);
    o["flying"] = Value::booleanValue(s.flying);
    o["sitting"] = Value::booleanValue(s.sitting);
    o["seatId"] = Value::stringValue(s.seat_id);
    o["eyeHeight"] = Value::numberValue(g_world->eyeHeight());
    o["seq"] = Value::numberValue(static_cast<double>(s.seq));
    o["groundZ"] = Value::numberValue(g_world->groundZAt(s.x, s.y));
    o["ceilingZ"] = Value::numberValue(g_world->ceilingZ());
    o["floorZ"] = Value::numberValue(g_world->floorZ());
    g_result_json = o.dump();
}

} // namespace

extern "C" {

EMSCRIPTEN_KEEPALIVE const char* wv_last_error()
{
    return g_error.c_str();
}

// Load a .inrealm pack from MEMFS. interactions_path may be "" (generic
// defaults). library_root is a writable MEMFS directory.
EMSCRIPTEN_KEEPALIVE int wv_load(const char* pack_path, const char* interactions_path, const char* library_root)
{
    try {
        std::unique_ptr<wv::SceneRuntime> scene(new wv::SceneRuntime());
        std::string err;
        if (!scene->loadPack(pack_path, library_root, err)) {
            setError(err);
            return -1;
        }
        wv::InteractionMap inter;
        std::string ipath = interactions_path ? interactions_path : "";
        std::error_code ec;
        if (!ipath.empty()) {
            std::ifstream in(ipath, std::ios::binary);
            if (!in) {
                setError("cannot open interactions file: " + ipath);
                return -1;
            }
            const std::string text((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
            wv::json::Value doc;
            std::string perr;
            if (text.size() > 1024 * 1024 || !wv::json::parse(text, doc, perr)) {
                setError("interactions file is not valid JSON (" + perr + ")");
                return -1;
            }
            if (!inter.loadFromJson(doc, *scene, err)) {
                setError(err);
                return -1;
            }
        } else {
            inter = wv::InteractionMap::defaultsForScene(*scene);
        }
        g_scene = scene.release();
        g_interactions = std::move(inter);
        g_scene_json = g_scene->toApiJson().dump();
        g_interactions_json = g_interactions.toApiJson().dump();
        g_error.clear();
        g_result_json.clear();
        g_world.reset();
        return 0;
    } catch (const std::exception& e) {
        setError(std::string("exception: ") + e.what());
        return -1;
    } catch (...) {
        setError("unknown exception in wv_load");
        return -1;
    }
}

EMSCRIPTEN_KEEPALIVE const char* wv_scene_json()
{
    return g_scene_json.c_str();
}

EMSCRIPTEN_KEEPALIVE const char* wv_interactions_json()
{
    return g_interactions_json.c_str();
}

// Init the authoritative player. Pass NaN for spawn_x to use the automatic
// spawn. Returns the spawn JSON {x,y,z,yaw} or "" on error.
EMSCRIPTEN_KEEPALIVE const char* wv_init_player(float spawn_x, float spawn_y, float spawn_yaw)
{
    if (!g_scene) return setError("scene not loaded");
    std::unique_ptr<wv::PlayerWorld> w(new wv::PlayerWorld());
    std::string err;
    if (!w->init(*g_scene, spawn_x, spawn_y, spawn_yaw, err)) {
        setError(err);
        return "";
    }
    const wv::PlayerState& s = w->state();
    g_world = std::move(w);
    using wv::json::Value;
    Value o = Value::objectValue();
    o["x"] = Value::numberValue(s.x);
    o["y"] = Value::numberValue(s.y);
    o["z"] = Value::numberValue(s.z);
    o["yaw"] = Value::numberValue(s.yaw);
    g_result_json = o.dump();
    g_error.clear();
    return g_result_json.c_str();
}

EMSCRIPTEN_KEEPALIVE void wv_queue_input(float move_forward, float move_strafe, int run, float look_dyaw,
                                         float look_dpitch, float vertical, int jump, int toggle_fly)
{
    if (!g_world) return;
    wv::PlayerInput in;
    in.move_forward = move_forward;
    in.move_strafe = move_strafe;
    in.run = run != 0;
    in.look_dyaw = look_dyaw;
    in.look_dpitch = look_dpitch;
    in.vertical = vertical;
    in.jump = jump != 0;
    in.toggle_fly = toggle_fly != 0;
    g_world->queueInput(in);
}

EMSCRIPTEN_KEEPALIVE void wv_clear_input()
{
    if (g_world) g_world->clearInput();
}

EMSCRIPTEN_KEEPALIVE void wv_step(float dt)
{
    if (!g_world) return;
    g_world->step(dt);
    buildStateJson();
}

EMSCRIPTEN_KEEPALIVE const char* wv_state_json()
{
    if (!g_world) return "";
    buildStateJson();
    return g_result_json.c_str();
}

EMSCRIPTEN_KEEPALIVE int wv_sit_at(float x, float y, float z, float yaw, float eye_height, const char* seat_id)
{
    if (!g_world) {
        setError("player not initialised");
        return -1;
    }
    std::string err;
    if (!g_world->sitAt(x, y, z, yaw, eye_height, seat_id ? seat_id : "", err)) {
        setError(err);
        return -1;
    }
    buildStateJson();
    g_error.clear();
    return 0;
}

EMSCRIPTEN_KEEPALIVE int wv_stand()
{
    if (!g_world) return 0;
    const int ok = g_world->standUp() ? 1 : 0;
    buildStateJson();
    return ok;
}

EMSCRIPTEN_KEEPALIVE float wv_ground_z(float x, float y)
{
    return g_scene ? g_scene->groundZAt(x, y) : 0.0f;
}

EMSCRIPTEN_KEEPALIVE int wv_point_visible(float x, float y, float z)
{
    return (g_scene && g_scene->pointVisible(x, y, z)) ? 1 : 0;
}

// Touch resolution (same logic as Host::handleTouch): has_entity != 0 checks
// the named entity's AABB distance, otherwise a ray from the player's eye
// along yaw/pitch is intersected with every touchable AABB.
EMSCRIPTEN_KEEPALIVE const char* wv_touch(int has_entity, const char* entity)
{
    using wv::json::Value;
    if (!g_world) return setError("player not initialised");
    const wv::PlayerState& st = g_world->state();
    const float eye[3] = {st.x, st.y, st.z + g_world->eyeHeight()};

    auto fail = [&](const char* reason, const std::string& ent, const std::string& label, float dist) {
        Value r = Value::objectValue();
        r["ok"] = Value::booleanValue(false);
        r["action"] = Value::stringValue("touch");
        r["reason"] = Value::stringValue(reason);
        if (!ent.empty()) r["entity"] = Value::stringValue(ent);
        if (!label.empty()) r["label"] = Value::stringValue(label);
        r["distance"] = Value::numberValue(dist);
        g_result_json = r.dump();
        return g_result_json.c_str();
    };
    auto deliver = [&](const wv::TouchSpec& t, float dist) {
        Value r = Value::objectValue();
        r["ok"] = Value::booleanValue(true);
        r["action"] = Value::stringValue("touch");
        r["entity"] = Value::stringValue(t.entity);
        r["label"] = Value::stringValue(t.label);
        r["say"] = Value::stringValue(t.say);
        r["distance"] = Value::numberValue(dist);
        g_result_json = r.dump();
        return g_result_json.c_str();
    };

    if (has_entity && entity && entity[0] != '\0') {
        const wv::TouchSpec* t = g_interactions.findTouch(entity);
        if (!t) return fail("not_touchable", entity, "", 0.0f);
        float dist = t->has_bounds ? distanceToBox(eye, t->bounds_min, t->bounds_max)
                                   : std::sqrt((eye[0] - t->center[0]) * (eye[0] - t->center[0]) +
                                               (eye[1] - t->center[1]) * (eye[1] - t->center[1]) +
                                               (eye[2] - t->center[2]) * (eye[2] - t->center[2]));
        if (dist > t->distance) return fail("out_of_reach", t->entity, t->label, dist);
        return deliver(*t, dist);
    }

    const float cp = std::cos(st.pitch);
    const float dir[3] = {cp * std::cos(st.yaw), cp * std::sin(st.yaw), std::sin(st.pitch)};
    const wv::TouchSpec* best = nullptr;
    float best_t = 1e30f;
    for (const auto& t : g_interactions.touchables()) {
        if (!t.has_bounds) continue;
        float th = 0.0f;
        if (rayBox(eye, dir, t.bounds_min, t.bounds_max, t.distance, th) && th < best_t) {
            best = &t;
            best_t = th;
        }
    }
    if (!best) return fail("nothing_in_reach", "", "", 0.0f);
    return deliver(*best, best_t);
}

// Payment validation (same rules as Host::handlePay minus the wallet mutation,
// which lives in JS together with the localStorage persistence).
// Returns {ok:true, entity, label, thank} or {ok:false, reason}.
EMSCRIPTEN_KEEPALIVE const char* wv_pay_check(const char* entity, double amount, int balance)
{
    using wv::json::Value;
    auto fail = [&](const char* reason) {
        Value r = Value::objectValue();
        r["ok"] = Value::booleanValue(false);
        r["reason"] = Value::stringValue(reason);
        g_result_json = r.dump();
        return g_result_json.c_str();
    };
    const wv::PayTargetSpec* t = (entity && entity[0]) ? g_interactions.findPayTarget(entity) : nullptr;
    if (!t) return fail("not_payable");
    if (!std::isfinite(amount) || amount < 1.0 || amount > static_cast<double>(t->max_amount) ||
        amount != std::floor(amount)) {
        return fail("bad_amount");
    }
    if (static_cast<int>(amount) > balance) return fail("insufficient_funds");
    Value r = Value::objectValue();
    r["ok"] = Value::booleanValue(true);
    r["entity"] = Value::stringValue(t->entity);
    r["label"] = Value::stringValue(t->label);
    r["thank"] = Value::stringValue(t->thank);
    g_result_json = r.dump();
    return g_result_json.c_str();
}

} // extern "C"