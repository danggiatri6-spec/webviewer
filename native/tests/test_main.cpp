// Native unit tests for the webviewer host core (no test framework; each
// TEST(name) registers a function, main runs all and reports failures).

#include "webviewer/heightmap.h"
#include "webviewer/interactions.h"
#include "webviewer/json.h"
#include "webviewer/module_manager.h"
#include "webviewer/player_world.h"
#include "webviewer/scene.h"
#include "webviewer/ws.h"

#include "local_scene_pack.h"
#include "visibility_policy.h"

#include <zlib.h>

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <functional>
#include <limits>
#include <string>
#include <vector>

#include <signal.h>
#include <unistd.h>

namespace fs = std::filesystem;

namespace {

int g_failures = 0;
int g_checks = 0;
const char* g_current = "";

#define CHECK(cond)                                                                  \
    do {                                                                             \
        ++g_checks;                                                                  \
        if (!(cond)) {                                                               \
            ++g_failures;                                                            \
            std::fprintf(stderr, "  FAIL %s:%d [%s] %s\n", __FILE__, __LINE__, g_current, #cond); \
        }                                                                            \
    } while (0)

#define CHECK_NEAR(a, b, eps) CHECK(std::fabs(static_cast<double>(a) - static_cast<double>(b)) <= (eps))

struct TestCase {
    const char* name;
    std::function<void()> fn;
};
std::vector<TestCase>& registry()
{
    static std::vector<TestCase> r;
    return r;
}
struct Registrar {
    Registrar(const char* name, std::function<void()> fn) { registry().push_back({name, std::move(fn)}); }
};
#define TEST(name)                                  \
    static void test_##name();                      \
    static Registrar reg_##name(#name, test_##name); \
    static void test_##name()

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------

std::string testPng(uint32_t w, uint32_t h, int colorType, const std::vector<uint8_t>& pixels, int filterType)
{
    const uint32_t channels = colorType == 0 ? 1 : colorType == 2 ? 3 : 4;
    const size_t stride = static_cast<size_t>(w) * channels;
    std::vector<uint8_t> raw;
    std::vector<uint8_t> prev(stride, 0);
    for (uint32_t y = 0; y < h; ++y) {
        raw.push_back(static_cast<uint8_t>(filterType));
        for (size_t x = 0; x < stride; ++x) {
            const uint8_t cur = pixels[static_cast<size_t>(y) * stride + x];
            uint8_t enc = cur;
            if (filterType == 1) { // Sub
                const int a = x >= channels ? pixels[static_cast<size_t>(y) * stride + x - channels] : 0;
                enc = static_cast<uint8_t>(cur - a);
            } else if (filterType == 2) { // Up
                enc = static_cast<uint8_t>(cur - prev[x]);
            }
            raw.push_back(enc);
        }
        std::memcpy(prev.data(), pixels.data() + static_cast<size_t>(y) * stride, stride);
    }
    uLongf clen = compressBound(static_cast<uLong>(raw.size()));
    std::vector<uint8_t> comp(clen);
    compress2(comp.data(), &clen, raw.data(), static_cast<uLong>(raw.size()), 6);
    comp.resize(clen);

    auto be32 = [](uint32_t v) {
        return std::string{static_cast<char>((v >> 24) & 0xFF), static_cast<char>((v >> 16) & 0xFF),
                           static_cast<char>((v >> 8) & 0xFF), static_cast<char>(v & 0xFF)};
    };
    auto chunk = [&](const char* tag, const std::string& data) {
        const std::string body = std::string(tag) + data;
        return be32(static_cast<uint32_t>(data.size())) + body + be32(static_cast<uint32_t>(crc32(0, reinterpret_cast<const Bytef*>(body.data()), static_cast<uInt>(body.size()))));
    };
    std::string out = "\x89PNG\r\n\x1a\n";
    std::string ihdr = be32(w) + be32(h);
    ihdr.push_back(8);
    ihdr.push_back(static_cast<char>(colorType));
    ihdr += std::string("\x00\x00\x00", 3);
    out += chunk("IHDR", ihdr);
    out += chunk("IDAT", std::string(comp.begin(), comp.end()));
    out += chunk("IEND", "");
    return out;
}

std::vector<uint8_t> toBytes(const std::string& s)
{
    return std::vector<uint8_t>(s.begin(), s.end());
}

fs::path makeTempDir(const std::string& tag)
{
    const fs::path dir = fs::temp_directory_path() / ("webviewer_test_" + tag);
    std::error_code ec;
    fs::remove_all(dir, ec);
    fs::create_directories(dir, ec);
    return dir;
}

const fs::path kRepoRoot = fs::path(WEBVIEWER_SOURCE_DIR);

// Build a small footprint-only v2 pack (no terrain, flat ground at z=0) with
// explicit layer bounds and a footprint polygon [[0,0],[20,0],[20,20],[0,20]].
fs::path writeFootprintPack(const fs::path& dir)
{
    using namespace wv;
    const std::vector<uint8_t> sky_png = toBytes(testPng(4, 2, 0, std::vector<uint8_t>(8, 128), 0));
    const std::string manifest = R"({
      "format": "inrealm-scene-pack", "formatVersion": 2,
      "scene": {"id": "scene_footprint", "title": "Footprint Only"},
      "content": {"environment": {"type": "equirectangular", "image": "assets/environment/sky.png"}},
      "min_z": -5, "max_z": 20,
      "footprint_xy": [[0, 0], [20, 0], [20, 20], [0, 20]]
    })";
    std::vector<hybridworld::inrealm::local_pack::LocalPackFile> files;
    files.push_back({"assets/environment/sky.png", sky_png});
    const fs::path out = dir / "footprint.inrealm";
    std::string err;
    if (!hybridworld::inrealm::local_pack::writePackFile(out.string(), manifest, files, err)) {
        std::fprintf(stderr, "writePackFile failed: %s\n", err.c_str());
        return fs::path();
    }
    return out;
}

} // namespace

// ---------------------------------------------------------------------------
// JSON
// ---------------------------------------------------------------------------

TEST(json_roundtrip_and_errors)
{
    using namespace wv;
    json::Value v;
    std::string err;
    CHECK(json::parse(R"({"type":"input","move":[1,-0.5],"run":true,"look":[0.1,0],"nested":{"s":"a\"b\u00e9\n"}})", v, err));
    CHECK(v.find("type")->text() == "input");
    CHECK(v.find("move")->array.size() == 2);
    CHECK_NEAR(v.find("move")->array[1].number, -0.5, 1e-12);
    CHECK(v.find("run")->flag() == true);
    const std::string dumped = v.dump();
    json::Value again;
    CHECK(json::parse(dumped, again, err));
    CHECK(again.dump() == dumped);
    CHECK(again.find("nested")->find("s")->text() == "a\"b\xC3\xA9\n");

    CHECK(!json::parse("{\"a\":1,}", v, err));
    CHECK(!json::parse("{\"a\":1} extra", v, err));
    CHECK(!json::parse("{\"a\":1,\"a\":2}", v, err));
    CHECK(!json::parse("[1,2", v, err));
    CHECK(!json::parse("\"\\ud800\"", v, err));
    CHECK(!json::parse("NaN", v, err));
    CHECK(json::parse("-12.5e2", v, err));
    CHECK_NEAR(v.number, -1250.0, 1e-9);
}

// ---------------------------------------------------------------------------
// WebSocket primitives
// ---------------------------------------------------------------------------

TEST(ws_accept_key_rfc6455_vector)
{
    CHECK(wv::ws::acceptKey("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=");
    CHECK(wv::ws::base64Encode("f") == "Zg==");
    CHECK(wv::ws::base64Encode("fo") == "Zm8=");
    CHECK(wv::ws::base64Encode("foo") == "Zm9v");
    CHECK(wv::ws::sha1Raw("abc").size() == 20);
}

TEST(ws_frame_codec)
{
    using namespace wv;
    // Client -> server masked frame decode.
    {
        const std::string payload = R"({"type":"hello"})";
        const std::string frame = ws::encodeClientFrame(ws::kOpText, payload, 0x12345678u);
        std::vector<uint8_t> buf(frame.begin(), frame.end());
        size_t off = 0;
        ws::Frame f;
        std::string err;
        CHECK(ws::decodeFrame(buf, off, f, err) == ws::DecodeResult::Ok);
        CHECK(f.opcode == ws::kOpText && f.fin && f.payload == payload);
        CHECK(off == buf.size());
    }
    // Partial frame -> NeedMore.
    {
        const std::string frame = ws::encodeClientFrame(ws::kOpText, "hello", 1);
        std::vector<uint8_t> buf(frame.begin(), frame.end() - 2);
        size_t off = 0;
        ws::Frame f;
        std::string err;
        CHECK(ws::decodeFrame(buf, off, f, err) == ws::DecodeResult::NeedMore);
    }
    // Unmasked client frame -> Error.
    {
        const std::string frame = ws::encodeFrame(ws::kOpText, "hello");
        std::vector<uint8_t> buf(frame.begin(), frame.end());
        size_t off = 0;
        ws::Frame f;
        std::string err;
        CHECK(ws::decodeFrame(buf, off, f, err) == ws::DecodeResult::Error);
    }
    // 16-bit and 64-bit length encodings, both directions.
    for (size_t len : {size_t(0), size_t(125), size_t(126), size_t(65535), size_t(70000)}) {
        const std::string payload(len, 'x');
        const std::string sframe = ws::encodeFrame(ws::kOpBinary, payload);
        CHECK(sframe.size() == len + (len < 126 ? 2 : len <= 65535 ? 4 : 10));
        const std::string cframe = ws::encodeClientFrame(ws::kOpBinary, payload, 0xDEADBEEFu);
        std::vector<uint8_t> buf(cframe.begin(), cframe.end());
        size_t off = 0;
        ws::Frame f;
        std::string err;
        CHECK(ws::decodeFrame(buf, off, f, err) == ws::DecodeResult::Ok);
        CHECK(f.payload == payload && off == buf.size());
    }
    // Control frame must not be fragmented or oversized.
    {
        std::string cframe = ws::encodeClientFrame(ws::kOpPing, "x", 1, false);
        std::vector<uint8_t> buf(cframe.begin(), cframe.end());
        size_t off = 0;
        ws::Frame f;
        std::string err;
        CHECK(ws::decodeFrame(buf, off, f, err) == ws::DecodeResult::Error);
    }
}

// ---------------------------------------------------------------------------
// PNG heightmap decode
// ---------------------------------------------------------------------------

TEST(heightmap_png_decode_filters)
{
    using namespace wv;
    // 3x2 RGB image (width 3, height 2); channels: R,G,B per pixel.
    std::vector<uint8_t> rgb = {
        10, 1, 1,  20, 2, 2,  30, 3, 3,
        40, 4, 4,  50, 5, 5,  60, 6, 6,
    };
    for (int filter : {0, 1, 2}) {
        const std::string png = testPng(3, 2, 2, rgb, filter);
        uint32_t w = 0, h = 0;
        std::vector<uint8_t> first;
        std::string err;
        CHECK(decodePngFirstChannel(toBytes(png), w, h, first, err));
        CHECK(w == 3 && h == 2);
        CHECK(first.size() == 6);
        if (first.size() == 6) {
            const uint8_t expect[6] = {10, 20, 30, 40, 50, 60};
            for (int i = 0; i < 6; ++i) CHECK(first[i] == expect[i]);
        }
    }
    // Grayscale heightmap -> normalized floats.
    {
        std::vector<uint8_t> gray = {0, 51, 102, 153, 204, 255};
        const std::string png = testPng(3, 2, 0, gray, 1);
        HeightField field;
        std::string err;
        CHECK(decodeHeightmapPng(toBytes(png), field, err));
        CHECK(field.width == 3 && field.height == 2);
        CHECK_NEAR(field.normalized[0], 0.0f, 1e-6);
        CHECK_NEAR(field.normalized[3], 0.6f, 1e-6);
        CHECK_NEAR(field.normalized[5], 1.0f, 1e-6);
    }
    // Corrupt / non-PNG rejected.
    {
        HeightField field;
        std::string err;
        CHECK(!decodeHeightmapPng(toBytes("not a png"), field, err));
    }
}

// ---------------------------------------------------------------------------
// Unified visibility policy
// ---------------------------------------------------------------------------

TEST(visibility_policy_concave_polygon)
{
    using namespace hybridworld::inrealm::visibility;
    // L-shaped (concave) polygon.
    std::vector<std::array<float, 2>> poly = {{0, 0}, {10, 0}, {10, 4}, {4, 4}, {4, 10}, {0, 10}, {0, 0}};
    CHECK(sanitizePolygon(poly));
    CHECK(poly.size() == 6);
    CHECK(pointInPolygon(poly, 2, 8));
    CHECK(pointInPolygon(poly, 8, 2));
    CHECK(!pointInPolygon(poly, 8, 8)); // inside the notch
    Layer layer;
    layer.polygon_xy = poly;
    layer.min_z = 0;
    layer.max_z = 20;
    CHECK(layerContainsPoint(layer, 2, 2, 5));
    CHECK(!layerContainsPoint(layer, 2, 2, 25));
    CHECK(!layerContainsPoint(layer, 8, 8, 5));
    // Empty polygon = no XY restriction beyond the layer Z range.
    Layer open;
    open.min_z = -1;
    open.max_z = 1;
    CHECK(layerContainsPoint(open, 999, -999, 0));
    CHECK(!layerContainsPoint(open, 0, 0, 2));
    std::vector<std::array<float, 2>> bad = {{0, 0}, {1, 1}};
    CHECK(!sanitizePolygon(bad));
    CHECK(!pointInPolygon(bad, 0.5f, 0.5f));
}

// ---------------------------------------------------------------------------
// Scene Pack loading (demo pack + synthetic footprint pack)
// ---------------------------------------------------------------------------

TEST(scene_pack_demo_loads_and_derives_layer)
{
    using namespace wv;
    const fs::path pack = kRepoRoot / "demo" / "coastal-demo.inrealm";
    CHECK(fs::exists(pack));
    const fs::path lib = makeTempDir("demo_lib");
    SceneRuntime scene;
    std::string err;
    CHECK(scene.loadPack(pack.string(), lib.string(), err, nullptr));
    CHECK(err.empty());
    CHECK(scene.formatVersion() == 2);
    CHECK(scene.sceneId() == "scene_webviewer_coast");
    CHECK(scene.hasTerrain());
    CHECK(scene.gridWidth() == 129 && scene.gridHeight() == 129);
    CHECK(scene.heights().size() == 129u * 129u);
    CHECK_NEAR(scene.terrainSizeX(), 256.0f, 1e-4);
    CHECK_NEAR(scene.heightMin(), -4.0f, 1e-4);
    CHECK(scene.water().present);
    CHECK(scene.models().size() == 7); // lighthouse, dock, 3 trees, bench, tip jar
    CHECK(scene.layers().size() == 1);
    // Layer Z range derived from terrain (anchor 0 + heightRange + skirt) and water pad.
    CHECK_NEAR(scene.layers()[0].min_z, -12.0f, 1e-4); // -4 - 8 skirt
    CHECK_NEAR(scene.layers()[0].max_z, 28.0f, 1e-4);
    CHECK(scene.layers()[0].polygon_xy.empty());
    // Terrain height sampling: summit area, shoreline and out-of-bounds clamp.
    const float z_center = scene.groundZAt(0.0f, 0.0f);
    CHECK(z_center > 20.0f && z_center < 28.0f);
    CHECK_NEAR(scene.groundZAt(-128.0f, -128.0f), scene.groundZAt(-127.0f, -127.0f), 0.5f);
    CHECK(scene.groundZAt(-128, -128) < 0.0f);
    // Visibility policy: ground point at centre is visible; far outside is not.
    CHECK(scene.pointVisible(0, 0, z_center));
    CHECK(!scene.pointVisible(500, 0, z_center));
    CHECK(!scene.pointVisible(0, 0, 100.0f));
    // Asset lookup.
    hybridworld::inrealm::local_pack::LocalSceneAsset a;
    CHECK(scene.findAsset("assets/models/lighthouse.glb", a));
    CHECK(!scene.findAsset("assets/models/nope.glb", a));
    CHECK(!scene.findAsset("../../etc/passwd", a));
}

TEST(scene_pack_rejects_corrupt_and_invalid_manifests)
{
    using namespace wv;
    const fs::path dir = makeTempDir("bad_pack");
    std::string err;
    // Not a zip at all.
    const fs::path junk = dir / "junk.inrealm";
    {
        std::FILE* f = std::fopen(junk.string().c_str(), "wb");
        std::fputs("this is not a zip archive", f);
        std::fclose(f);
    }
    {
        SceneRuntime scene;
        CHECK(!scene.loadPack(junk.string(), (dir / "lib").string(), err, nullptr));
        CHECK(!err.empty());
    }
    // Manifest validation rules mirror the Viewer: malformed manifest rejected.
    hybridworld::inrealm::local_pack::LocalScenePack parsed;
    CHECK(!hybridworld::inrealm::local_pack::parseManifestJson("{}", parsed, err));
    CHECK(!hybridworld::inrealm::local_pack::parseManifestJson(
        R"({"format":"inrealm-scene-pack","formatVersion":3,"scene":{"id":"x","title":"y"}})", parsed, err));
    // Path traversal in a pack is rejected by the shared validator.
    const std::vector<std::string> evil_manifests = {
        R"({"format":"inrealm-scene-pack","formatVersion":2,"scene":{"id":"x","title":"y"},
            "content":{"environment":{"type":"equirectangular","image":"assets/environment/../../../x.png"}}})",
        R"({"format":"inrealm-scene-pack","formatVersion":2,"scene":{"id":"x","title":"y"},
            "terrain":{"heightmap":"terrain/../../evil.png"}})",
    };
    for (const auto& m : evil_manifests) {
        CHECK(!hybridworld::inrealm::local_pack::parseManifestJson(m, parsed, err));
    }
}

TEST(scene_pack_footprint_policy_confines_world)
{
    using namespace wv;
    const fs::path dir = makeTempDir("footprint");
    const fs::path pack = writeFootprintPack(dir);
    CHECK(!pack.empty());
    SceneRuntime scene;
    std::string err;
    CHECK(scene.loadPack(pack.string(), (dir / "lib").string(), err, nullptr));
    CHECK(!scene.hasTerrain());
    CHECK(scene.layers().size() == 1);
    CHECK(scene.layers()[0].polygon_xy.size() == 4);
    CHECK_NEAR(scene.layers()[0].min_z, -5.0f, 1e-5);
    CHECK_NEAR(scene.layers()[0].max_z, 20.0f, 1e-5);
    // Bounds come from the footprint polygon.
    CHECK_NEAR(scene.minX(), 0.0f, 1e-5);
    CHECK_NEAR(scene.maxX(), 20.0f, 1e-5);
    CHECK_NEAR(scene.minY(), 0.0f, 1e-5);
    CHECK_NEAR(scene.maxY(), 20.0f, 1e-5);
    // Flat ground at anchor Z without terrain.
    CHECK_NEAR(scene.groundZAt(10, 10), 0.0f, 1e-6);
    CHECK(scene.pointVisible(10, 10, 0));
    CHECK(!scene.pointVisible(25, 10, 0));
    CHECK(!scene.pointVisible(10, 10, 25));
}

// ---------------------------------------------------------------------------
// PlayerWorld: authoritative movement rules
// ---------------------------------------------------------------------------

TEST(player_world_walk_jump_fly_and_bounds)
{
    using namespace wv;
    const fs::path lib = makeTempDir("world_lib");
    SceneRuntime scene;
    std::string err;
    CHECK(scene.loadPack((kRepoRoot / "demo" / "coastal-demo.inrealm").string(), lib.string(), err, nullptr));
    PlayerWorld world;
    const float nan = std::numeric_limits<float>::quiet_NaN();
    CHECK(world.init(scene, nan, nan, 0.0f, err));
    const PlayerState s0 = world.state();
    CHECK_NEAR(s0.x, 0.0f, 1e-4);
    CHECK_NEAR(s0.y, 0.0f, 1e-4);
    CHECK_NEAR(s0.z, scene.groundZAt(0, 0), 1e-4);
    CHECK(s0.on_ground && !s0.flying);

    // Walk forward (+X at yaw 0) for 1 second: 30 ticks at 3 m/s → ~3 m, terrain-following Z.
    PlayerInput in;
    in.move_forward = 1.0f;
    world.queueInput(in);
    for (int i = 0; i < 30; ++i) world.step(1.0f / 30.0f);
    PlayerState s1 = world.state();
    CHECK(s1.x > 2.7f && s1.x < 3.2f);
    CHECK_NEAR(s1.y, 0.0f, 1e-4);
    CHECK_NEAR(s1.z, scene.groundZAt(s1.x, s1.y), 1e-3);
    CHECK(s1.on_ground);

    // Run is faster than walk.
    PlayerInput run;
    run.move_forward = 1.0f;
    run.run = true;
    world.queueInput(run);
    const float x_before = world.state().x;
    for (int i = 0; i < 15; ++i) world.step(1.0f / 30.0f);
    CHECK(world.state().x - x_before > 2.6f); // 0.5 s * 6 m/s = 3 m

    // Stop: clearInput releases continuous movement.
    world.clearInput();
    const float x_stop = world.state().x;
    for (int i = 0; i < 10; ++i) world.step(1.0f / 30.0f);
    CHECK_NEAR(world.state().x, x_stop, 1e-5);

    // Look: yaw integrates, pitch clamps.
    PlayerInput look;
    look.look_dyaw = 0.5f;
    look.look_dpitch = 100.0f;
    world.queueInput(look);
    world.step(1.0f / 30.0f);
    CHECK_NEAR(world.state().yaw, 0.5f, 1e-4);
    CHECK_NEAR(world.state().pitch, 1.45f, 1e-4);

    // Jump: leaves ground, apex ~1.27 m, lands back on the ground.
    PlayerInput jump;
    jump.jump = true;
    world.queueInput(jump);
    const float ground_z = world.state().z;
    float apex = ground_z;
    world.step(1.0f / 30.0f);
    CHECK(!world.state().on_ground);
    for (int i = 0; i < 60; ++i) {
        world.step(1.0f / 30.0f);
        apex = std::max(apex, world.state().z);
    }
    CHECK(apex > ground_z + 1.0f && apex < ground_z + 1.6f);
    CHECK(world.state().on_ground);
    CHECK_NEAR(world.state().z, ground_z, 1e-3);

    // Fly: toggle on, ascend clamps at the layer ceiling (28 m), descend clamps at ground.
    PlayerInput fly;
    fly.toggle_fly = true;
    world.queueInput(fly);
    world.step(1.0f / 30.0f);
    CHECK(world.state().flying);
    PlayerInput up;
    up.vertical = 1.0f;
    world.queueInput(up);
    for (int i = 0; i < 120; ++i) world.step(1.0f / 30.0f);
    CHECK_NEAR(world.state().z, world.ceilingZ(), 1e-3);
    CHECK_NEAR(world.ceilingZ(), 28.0f, 1e-3);
    // Flying cannot leave the layer bounds horizontally either.
    PlayerInput sideways;
    sideways.move_strafe = 1.0f;
    sideways.run = true;
    world.queueInput(sideways);
    for (int i = 0; i < 200; ++i) world.step(1.0f / 30.0f);
    CHECK(scene.pointVisible(world.state().x, world.state().y, world.state().z));
    // Back to ground.
    PlayerInput down;
    down.vertical = -1.0f;
    world.queueInput(down);
    for (int i = 0; i < 300; ++i) world.step(1.0f / 30.0f);
    CHECK_NEAR(world.state().z, scene.groundZAt(world.state().x, world.state().y), 1e-3);
    PlayerInput land;
    land.toggle_fly = true;
    world.queueInput(land);
    world.step(1.0f / 30.0f);
    CHECK(!world.state().flying);
    CHECK(world.state().on_ground);
}

TEST(player_world_footprint_polygon_blocks_exit)
{
    using namespace wv;
    const fs::path dir = makeTempDir("world_footprint");
    const fs::path pack = writeFootprintPack(dir);
    CHECK(!pack.empty());
    SceneRuntime scene;
    std::string err;
    CHECK(scene.loadPack(pack.string(), (dir / "lib").string(), err, nullptr));
    PlayerWorld world;
    // Explicit spawn near the east edge (x=20), facing +X → walking must stop at the polygon edge.
    CHECK(world.init(scene, 19.2f, 10.0f, 0.0f, err));
    PlayerInput in;
    in.move_forward = 1.0f;
    in.run = true;
    world.queueInput(in);
    for (int i = 0; i < 90; ++i) world.step(1.0f / 30.0f);
    const PlayerState s = world.state();
    CHECK(s.x <= 20.0f);
    CHECK(s.x >= 19.5f);
    // Spawn outside the layer polygon is rejected (fail-closed).
    PlayerWorld bad;
    CHECK(!bad.init(scene, 25.0f, 10.0f, 0.0f, err));
    // Explicit spawn inside is accepted.
    PlayerWorld ok;
    CHECK(ok.init(scene, 10.0f, 10.0f, 0.0f, err));
    CHECK_NEAR(ok.state().z, 0.0f, 1e-6);
}

// ---------------------------------------------------------------------------
// Model bounds, interaction map and PlayerWorld sitting
// ---------------------------------------------------------------------------

TEST(demo_pack_model_bounds_and_interactions)
{
    using namespace wv;
    const fs::path lib = makeTempDir("bounds_lib");
    SceneRuntime scene;
    std::string err;
    CHECK(scene.loadPack((kRepoRoot / "demo" / "coastal-demo.inrealm").string(), lib.string(), err, nullptr));

    const ModelSpec* lighthouse = nullptr;
    const ModelSpec* bench = nullptr;
    for (const auto& m : scene.models()) {
        if (m.id == "lighthouse") lighthouse = &m;
        if (m.id == "bench") bench = &m;
        CHECK(m.has_bounds); // every demo GLB has POSITION accessor min/max
    }
    CHECK(lighthouse && bench);
    if (lighthouse) {
        // Lighthouse GLB: cone radius 2.6, height 15.2, placed at (16, 11).
        CHECK(lighthouse->has_bounds);
        CHECK(lighthouse->bounds_min[0] > 13.0f && lighthouse->bounds_min[0] < 13.6f);
        CHECK(lighthouse->bounds_max[0] > 18.4f && lighthouse->bounds_max[0] < 19.0f);
        CHECK(lighthouse->bounds_min[1] > 8.0f && lighthouse->bounds_min[1] < 8.6f);
        CHECK(lighthouse->bounds_max[2] > lighthouse->world_center[2] + 14.5f);
        CHECK(lighthouse->bounds_min[2] > lighthouse->world_center[2] - 0.6f);
    }

    // Sidecar next to the demo pack.
    std::ifstream in((kRepoRoot / "demo" / "coastal-demo.interactions.json").string(), std::ios::binary);
    CHECK(static_cast<bool>(in));
    const std::string text((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    json::Value doc;
    CHECK(json::parse(text, doc, err));
    InteractionMap map;
    CHECK(map.loadFromJson(doc, scene, err));
    CHECK(map.fromSidecar());
    CHECK(map.playerName() == "访客");
    CHECK(map.startingBalance() == 1000);
    CHECK(map.currency() == "L$");
    CHECK(map.touchables().size() == 7);
    CHECK(map.seats().size() == 1);
    CHECK(map.payTargets().size() == 1);
    const SeatSpec* seat = map.findSeat("bench_seat");
    CHECK(seat != nullptr);
    if (seat) {
        CHECK(seat->entity == "bench");
        CHECK_NEAR(seat->pos[0], 2.2f, 1e-3);
        CHECK_NEAR(seat->pos[1], 0.9f, 1e-3);
        CHECK_NEAR(seat->pos[2], bench->world_center[2] + 0.6f, 1e-4);
        CHECK_NEAR(seat->yaw, -158.0f * 3.14159265f / 180.0f, 1e-4);
        CHECK_NEAR(seat->eye_height, 0.85f, 1e-5);
        CHECK_NEAR(seat->range, 3.0f, 1e-5);
        CHECK(map.findSeat("bench") == seat);
    }
    const PayTargetSpec* pay = map.findPayTarget("tip_jar");
    CHECK(pay != nullptr && pay->presets.size() == 3 && pay->presets[1] == 10 && pay->max_amount == 500);
    const TouchSpec* tree = map.findTouch("tree_2");
    CHECK(tree && tree->say.find("刻痕") != std::string::npos && tree->has_bounds);
    CHECK(map.findTouch("nope") == nullptr);
    // The API JSON exposes all three interaction lists.
    const json::Value api = map.toApiJson();
    CHECK(api.find("touchables")->array.size() == 7);
    CHECK(api.find("seats")->array.size() == 1);
    CHECK(api.find("payTargets")->array.size() == 1);
    CHECK(api.find("wallet")->find("startingBalance")->number == 1000.0);

    // Invalid sidecars are rejected with a reason.
    auto badDoc = [&](const std::string& json_text) {
        json::Value d;
        std::string e2;
        if (!json::parse(json_text, d, e2)) return false;
        InteractionMap m2;
        std::string e3;
        return m2.loadFromJson(d, scene, e3);
    };
    CHECK(!badDoc(R"({"models":{"ghost":{"label":"x"}}})"));
    CHECK(!badDoc(R"({"models":{"bench":{"seat":{"range":99}}}})"));
    CHECK(!badDoc(R"({"models":{"tip_jar":{"pay":{"presets":[0]}}}})"));
    CHECK(!badDoc(R"({"models":{"bench":{"seat":{"yaw":"north"}}}})"));
    CHECK(!badDoc(R"({"wallet":{"startingBalance":-5}})"));
    CHECK(!badDoc(R"([])"));

    // Defaults: every model touchable with a generic line, no seats/pay targets.
    const InteractionMap def = InteractionMap::defaultsForScene(scene);
    CHECK(def.touchables().size() == 7);
    CHECK(def.seats().empty() && def.payTargets().empty());
}

TEST(player_world_sit_and_stand)
{
    using namespace wv;
    const fs::path lib = makeTempDir("sit_lib");
    SceneRuntime scene;
    std::string err;
    CHECK(scene.loadPack((kRepoRoot / "demo" / "coastal-demo.inrealm").string(), lib.string(), err, nullptr));
    PlayerWorld world;
    CHECK(world.init(scene, std::numeric_limits<float>::quiet_NaN(), std::numeric_limits<float>::quiet_NaN(), 0.0f, err));
    const float seat_x = 2.2f, seat_y = 0.9f;
    float seat_z = 0.0f;
    for (const auto& m : scene.models()) {
        if (m.id == "bench") seat_z = m.world_center[2] + 0.6f;
    }
    CHECK(seat_z > 0.0f);
    const float seat_yaw = -158.0f * 3.14159265f / 180.0f;

    // Sit: seated eye height, not on ground, not flying.
    CHECK(world.sitAt(seat_x, seat_y, seat_z, seat_yaw, 0.85f, "bench_seat", err));
    CHECK(world.state().sitting);
    CHECK(world.state().seat_id == "bench_seat");
    CHECK_NEAR(world.state().x, seat_x, 1e-5);
    CHECK_NEAR(world.state().z, seat_z, 1e-5);
    CHECK_NEAR(world.eyeHeight(), 0.85f, 1e-5);
    CHECK(!world.state().on_ground && !world.state().flying);

    // Seated: looking works, movement / jump / fly are ignored, position is stable.
    PlayerInput look;
    look.look_dyaw = 0.3f;
    look.move_forward = 0.0f;
    world.queueInput(look);
    world.step(1.0f / 30.0f);
    CHECK(world.state().sitting);
    CHECK_NEAR(world.state().yaw, seat_yaw + 0.3f, 1e-4);
    CHECK_NEAR(world.state().x, seat_x, 1e-5);

    // Flying cannot be toggled while seated.
    PlayerInput fly;
    fly.toggle_fly = true;
    fly.vertical = 1.0f;
    world.queueInput(fly);
    for (int i = 0; i < 10; ++i) world.step(1.0f / 30.0f);
    CHECK(world.state().sitting && !world.state().flying);
    CHECK_NEAR(world.state().z, seat_z, 1e-5);

    // A movement intent stands the player up on solid ground at standing eye height.
    PlayerInput move;
    move.move_forward = 1.0f;
    world.queueInput(move);
    world.step(1.0f / 30.0f);
    CHECK(!world.state().sitting);
    CHECK(world.state().seat_id.empty());
    CHECK_NEAR(world.eyeHeight(), PlayerWorld::kEyeHeight, 1e-5);
    CHECK(world.state().on_ground);
    CHECK_NEAR(world.state().z, scene.groundZAt(world.state().x, world.state().y), 1e-4);
    // Standing spot is just behind the seat and still inside the layer policy.
    CHECK(scene.pointVisible(world.state().x, world.state().y, world.state().z));

    // Then the next input resumes normal walking.
    const float x0 = world.state().x;
    const float y0 = world.state().y;
    PlayerInput walk;
    walk.move_forward = 1.0f;
    world.queueInput(walk);
    for (int i = 0; i < 15; ++i) world.step(1.0f / 30.0f);
    CHECK(std::hypot(world.state().x - x0, world.state().y - y0) > 1.0f);

    // Explicit stand: second call is a no-op returning false.
    CHECK(world.sitAt(seat_x, seat_y, seat_z, seat_yaw, 0.85f, "bench_seat", err));
    CHECK(world.standUp());
    CHECK(!world.state().sitting);
    CHECK(!world.standUp());

    // Jump while seated also stands the player up (and does not launch a jump).
    CHECK(world.sitAt(seat_x, seat_y, seat_z, seat_yaw, 0.85f, "bench_seat", err));
    PlayerInput jump;
    jump.jump = true;
    world.queueInput(jump);
    world.step(1.0f / 30.0f);
    CHECK(!world.state().sitting);
    CHECK(world.state().on_ground);
    CHECK_NEAR(world.state().z, scene.groundZAt(world.state().x, world.state().y), 1e-4);

    // A seat outside the unified layer policy is refused (fail-closed).
    CHECK(!world.sitAt(900.0f, 0.0f, 20.0f, 0.0f, 0.85f, "bad", err));
    CHECK(!world.state().sitting);
    CHECK(!world.sitAt(std::numeric_limits<float>::quiet_NaN(), 0.0f, 0.0f, 0.0f, 0.85f, "bad", err));

    // Footprint pack: a seat target outside the footprint polygon is refused too.
    const fs::path fpdir = makeTempDir("sit_footprint");
    const fs::path fppack = writeFootprintPack(fpdir);
    SceneRuntime fpscene;
    CHECK(fpscene.loadPack(fppack.string(), (fpdir / "lib").string(), err, nullptr));
    PlayerWorld fpworld;
    CHECK(fpworld.init(fpscene, 10.0f, 10.0f, 0.0f, err));
    CHECK(!fpworld.sitAt(25.0f, 10.0f, 0.0f, 0.0f, 0.85f, "outside", err));
    CHECK(fpworld.sitAt(10.0f, 10.0f, 0.0f, 0.0f, 0.85f, "inside", err));
    CHECK(fpworld.standUp());
}

// ---------------------------------------------------------------------------
// Edge-extension-style module manager: manifest validation + real lifecycle.
// ---------------------------------------------------------------------------

TEST(module_manager_manifest_validation_and_core_lock)
{
    const fs::path root = makeTempDir("ext_scan");
    const fs::path exts = root / "extensions";
    auto writeExt = [&](const std::string& dirName, const std::string& manifest, const std::string& entry,
                        const std::string& content) {
        fs::create_directories(exts / dirName);
        std::ofstream(exts / dirName / "manifest.json") << manifest;
        if (!entry.empty()) std::ofstream(exts / dirName / entry) << content;
    };
    writeExt("good", R"({"manifestVersion":1,"id":"good","name":"Good","version":"1.0.0","entry":"main.py","permissions":["a.read"],"slModules":["llfoo"],"autostart":false})",
             "main.py", "import time\ntime.sleep(60)\n");
    writeExt("escape", R"({"id":"escape","name":"Esc","version":"1","entry":"../good/main.py"})", "", "");
    writeExt("abs", R"({"id":"abspath","name":"Abs","version":"1","entry":"/etc/passwd"})", "", "");
    writeExt("req", R"({"id":"reqmod","name":"Req","version":"1","entry":"main.py","required":true})", "main.py", "pass\n");
    writeExt("badid", R"({"id":"Bad ID","name":"B","version":"1","entry":"main.py"})", "main.py", "pass\n");
    writeExt("dup1", R"({"id":"dup","name":"Dup1","version":"1","entry":"main.py"})", "main.py", "pass\n");
    writeExt("dup2", R"({"id":"dup","name":"Dup2","version":"1","entry":"main.py"})", "main.py", "pass\n");
    writeExt("badjson", "{not json", "", "");
    fs::create_directories(exts / "notanext"); // no manifest.json -> ignored

    wv::ModuleManager mm;
    std::string err;
    CHECK(mm.init(exts.string(), (root / "logs").string(), (root / "data").string(), err));
    CHECK(err.empty());
    CHECK(mm.size() == 8); // good, escape, abs, req, badid, dup1, dup2, badjson
    CHECK(mm.hasExtension("good"));
    CHECK(mm.stateOf("good") == "stopped");
    CHECK(!mm.hasExtension("escape"));
    CHECK(!mm.hasExtension("abspath"));
    CHECK(!mm.hasExtension("reqmod"));
    CHECK(!mm.hasExtension("dup2")); // duplicate id kept as invalid, not indexed
    CHECK(mm.hasExtension("dup"));

    const wv::json::Value list = mm.listJson();
    const wv::json::Value* ext = list.find("extensions");
    CHECK(ext && ext->isArray() && ext->array.size() == 8);
    int invalidCount = 0;
    for (const auto& e : ext->array) {
        if (e.find("state") && e.find("state")->text() == "invalid") {
            ++invalidCount;
            CHECK(e.find("valid") && !e.find("valid")->flag());
        }
    }
    CHECK(invalidCount == 6);
    const wv::json::Value* core = list.find("core");
    CHECK(core && core->isArray() && core->array.size() == 7);
    CHECK(list.find("runningCount") && list.find("runningCount")->num() == 0);

    // Mandatory modules are embedded and locked: enable/disable/restart all refuse.
    CHECK(mm.isCoreModule("core.scene"));
    CHECK(mm.isCoreModule("core.wallet"));
    CHECK(!mm.isCoreModule("good"));
    CHECK(!mm.disable("core.scene", err) && err == "core_module_locked");
    CHECK(!mm.enable("core.scene", err) && err == "core_module_locked");
    CHECK(!mm.restart("core.wallet", err) && err == "core_module_locked");
    CHECK(!mm.enable("nope", err) && err == "unknown_extension");
    CHECK(!mm.disable("nope", err) && err == "unknown_extension");
    CHECK(!mm.enable("reqmod", err) && err == "unknown_extension");
    CHECK(!mm.enable("Bad ID", err) && err == "unknown_extension");

    // A manifest without an autostart flag stays stopped after autostart().
    mm.autostart();
    CHECK(mm.stateOf("good") == "stopped");
}

TEST(module_manager_enable_running_disable_kills_process)
{
    if (access("/usr/bin/python3", X_OK) != 0 && access("/usr/local/bin/python3", X_OK) != 0) {
        std::printf("  (skipped: python3 not found)\n");
        return;
    }
    const fs::path root = makeTempDir("ext_life");
    const fs::path extDir = root / "extensions" / "mini";
    fs::create_directories(extDir);
    {
        std::ofstream(extDir / "manifest.json") << R"({"manifestVersion":1,"id":"mini","name":"Mini","version":"0.1.0","entry":"main.py","autostart":false})";
        std::ofstream(extDir / "main.py") <<
            "import json, os\n"
            "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
            "open(os.path.join(os.environ['WV_EXT_DATA_DIR'], 'marker.txt'), 'w').write('ok')\n"
            "class H(BaseHTTPRequestHandler):\n"
            "    def log_message(self, *a): pass\n"
            "    def do_GET(self):\n"
            "        if self.headers.get('X-WV-Ext-Token', '') != os.environ['WV_EXT_TOKEN']:\n"
            "            self.send_response(401); self.end_headers(); return\n"
            "        b = json.dumps({'ok': True, 'id': 'mini'}).encode()\n"
            "        self.send_response(200); self.send_header('Content-Type', 'application/json')\n"
            "        self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)\n"
            "HTTPServer(('127.0.0.1', int(os.environ['WV_EXT_PORT'])), H).serve_forever()\n";
    }
    // An extension whose entry exits immediately must fail enable() with startup_failed.
    const fs::path badDir = root / "extensions" / "dies";
    fs::create_directories(badDir);
    std::ofstream(badDir / "manifest.json") << R"({"id":"dies","name":"Dies","version":"1","entry":"main.py"})";
    std::ofstream(badDir / "main.py") << "import sys\nsys.exit(3)\n";

    wv::ModuleManager mm;
    std::string err;
    CHECK(mm.init((root / "extensions").string(), (root / "logs").string(), (root / "data").string(), err));

    // enable -> health OK -> running with live pid
    CHECK(mm.enable("mini", err));
    CHECK(err.empty());
    CHECK(mm.isRunning("mini"));
    CHECK(mm.stateOf("mini") == "running");
    const int port = mm.portOf("mini");
    CHECK(port > 0);
    CHECK(!mm.tokenOf("mini").empty());
    const wv::json::Value st = mm.statusJson("mini");
    const int pid = st.find("pid") ? static_cast<int>(st.find("pid")->num()) : 0;
    CHECK(pid > 0);
    if (pid > 0) CHECK(kill(static_cast<pid_t>(pid), 0) == 0);
    // host injects a per-extension data directory (0700) that the sidecar can write to
    {
        std::error_code dec;
        const fs::path dd = root / "data" / "mini";
        CHECK(fs::is_directory(dd, dec));
        CHECK(fs::is_regular_file(dd / "marker.txt", dec));
    }
    // loopback HTTP reaches the sidecar with the host-injected token
    {
        wv::SimpleHttpResponse resp;
        std::string herr;
        CHECK(wv::loopbackHttpRequest(port, "GET", "/health", {{"X-WV-Ext-Token", mm.tokenOf("mini")}}, "", resp, herr, 1000));
        CHECK(resp.status == 200);
        CHECK(resp.body.find("\"mini\"") != std::string::npos);
        // missing token -> sidecar 401
        CHECK(wv::loopbackHttpRequest(port, "GET", "/health", {}, "", resp, herr, 1000));
        CHECK(resp.status == 401);
    }
    // idempotent enable keeps the same pid
    CHECK(mm.enable("mini", err));
    CHECK(static_cast<int>(mm.statusJson("mini").find("pid")->num()) == pid);

    // disable -> process group killed and reaped, proxy port gone, lastPid recorded
    CHECK(mm.disable("mini", err));
    CHECK(!mm.isRunning("mini"));
    CHECK(mm.stateOf("mini") == "stopped");
    CHECK(mm.portOf("mini") == 0);
    if (pid > 0) CHECK(kill(static_cast<pid_t>(pid), 0) != 0 && errno == ESRCH);
    const wv::json::Value st2 = mm.statusJson("mini");
    CHECK(static_cast<int>(st2.find("lastPid")->num()) == pid);
    CHECK(st2.find("lastSignal") && (st2.find("lastSignal")->text() == "SIGTERM" || st2.find("lastSignal")->text() == "SIGKILL"));

    // disable when already stopped is a no-op success
    CHECK(mm.disable("mini", err));

    // enable again -> brand-new pid (plug-and-play respawn)
    CHECK(mm.enable("mini", err));
    const int pid2 = static_cast<int>(mm.statusJson("mini").find("pid")->num());
    CHECK(pid2 > 0 && pid2 != pid);
    if (pid2 > 0) CHECK(kill(static_cast<pid_t>(pid2), 0) == 0);
    if (pid2 <= 0) {
        mm.shutdown();
        return;
    }

    // crash detection: SIGKILL the sidecar behind the manager's back
    CHECK(kill(static_cast<pid_t>(pid2), SIGKILL) == 0);
    for (int i = 0; i < 60 && mm.stateOf("mini") == "running"; ++i) {
        usleep(20000);
        mm.poll();
    }
    CHECK(mm.stateOf("mini") == "crashed");
    CHECK(!mm.isRunning("mini"));
    CHECK(mm.statusJson("mini").find("lastExitCode") && static_cast<int>(mm.statusJson("mini").find("lastExitCode")->num()) != 0);

    // re-enable after crash works
    CHECK(mm.enable("mini", err));
    CHECK(mm.isRunning("mini"));
    const int pid3 = static_cast<int>(mm.statusJson("mini").find("pid")->num());
    CHECK(pid3 > 0 && pid3 != pid2);

    // shutdown kills everything it owns
    mm.shutdown();
    CHECK(mm.stateOf("mini") == "stopped");
    if (pid3 > 0) CHECK(kill(static_cast<pid_t>(pid3), 0) != 0 && errno == ESRCH);

    // startup failure: entry exits immediately -> startup_failed, no zombie left
    CHECK(!mm.enable("dies", err));
    CHECK(err == "startup_failed");
    CHECK(mm.stateOf("dies") == "failed");
    CHECK(mm.statusJson("dies").find("lastExitCode") && static_cast<int>(mm.statusJson("dies").find("lastExitCode")->num()) == 3);
}


int main()
{
    std::printf("webviewer_tests: %zu test cases\n", registry().size());
    for (const auto& t : registry()) {
        g_current = t.name;
        const int before = g_failures;
        t.fn();
        std::printf("%s %s\n", g_failures == before ? "[PASS]" : "[FAIL]", t.name);
    }
    std::printf("%d checks, %d failures\n", g_checks, g_failures);
    return g_failures == 0 ? 0 : 1;
}