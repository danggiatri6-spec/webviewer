#include "webviewer/scene.h"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <limits>

namespace wv {

namespace fs = std::filesystem;
using namespace hybridworld::inrealm;

namespace {

constexpr size_t kMaxHeightmapBytes = 16ull * 1024 * 1024;
constexpr size_t kMaxWaterJsonBytes = 1024ull * 1024;
constexpr float kDefaultTerrainSizeX = 256.0f;
constexpr float kDefaultTerrainSizeY = 256.0f;
constexpr float kDefaultHeightMin = -10.0f;
constexpr float kDefaultHeightMax = 50.0f;
constexpr float kDefaultSkirt = 8.0f;
constexpr float kDefaultLayerRadius = 50.0f;

bool readNumberArray(const json::Value* v, float* out, size_t count)
{
    if (!v || !v->isArray() || v->array.size() != count) return false;
    for (size_t i = 0; i < count; ++i) {
        if (!v->array[i].isNumber()) return false;
        out[i] = static_cast<float>(v->array[i].number);
    }
    return true;
}

float readNumber(const json::Value& obj, const char* key, float fallback)
{
    const json::Value* v = obj.find(key);
    if (!v || !v->isNumber()) return fallback;
    const double d = v->number;
    if (!std::isfinite(d) || d < -1e30 || d > 1e30) return fallback;
    return static_cast<float>(d);
}

// Parse a GLB (binary glTF 2.0) JSON chunk and union the POSITION accessor
// min/max of every mesh primitive. Node transforms inside the GLB are ignored
// (the packs used by the webviewer place geometry directly in mesh space).
bool glbLocalBounds(const std::vector<uint8_t>& bytes, float out_min[3], float out_max[3])
{
    if (bytes.size() < 20 || std::memcmp(bytes.data(), "glTF", 4) != 0) return false;
    auto le32 = [&](size_t off) {
        return static_cast<uint32_t>(bytes[off]) | (static_cast<uint32_t>(bytes[off + 1]) << 8) |
               (static_cast<uint32_t>(bytes[off + 2]) << 16) | (static_cast<uint32_t>(bytes[off + 3]) << 24);
    };
    if (le32(4) != 2) return false;
    const uint32_t chunk_len = le32(12);
    const uint32_t chunk_type = le32(16);
    if (chunk_type != 0x4E4F534Au || 20ull + chunk_len > bytes.size()) return false;
    const std::string js(reinterpret_cast<const char*>(bytes.data() + 20), chunk_len);
    json::Value doc;
    std::string err;
    if (!json::parse(js, doc, err) || !doc.isObject()) return false;
    const json::Value* accessors = doc.find("accessors");
    const json::Value* meshes = doc.find("meshes");
    if (!accessors || !accessors->isArray() || !meshes || !meshes->isArray()) return false;
    bool any = false;
    float mn[3] = {1e30f, 1e30f, 1e30f};
    float mx[3] = {-1e30f, -1e30f, -1e30f};
    for (const auto& mesh : meshes->array) {
        const json::Value* prims = mesh.find("primitives");
        if (!prims || !prims->isArray()) continue;
        for (const auto& prim : prims->array) {
            const json::Value* attrs = prim.find("attributes");
            if (!attrs || !attrs->isObject()) continue;
            const json::Value* pos = attrs->find("POSITION");
            if (!pos || !pos->isNumber()) continue;
            const double idx_d = pos->number;
            if (!(idx_d >= 0) || idx_d >= static_cast<double>(accessors->array.size())) continue;
            const json::Value& acc = accessors->array[static_cast<size_t>(idx_d)];
            const json::Value* amin = acc.find("min");
            const json::Value* amax = acc.find("max");
            if (!amin || !amax || !amin->isArray() || !amax->isArray() || amin->array.size() < 3 ||
                amax->array.size() < 3) {
                continue;
            }
            bool ok = true;
            float lo[3], hi[3];
            for (int k = 0; k < 3; ++k) {
                if (!amin->array[k].isNumber() || !amax->array[k].isNumber()) {
                    ok = false;
                    break;
                }
                lo[k] = static_cast<float>(amin->array[k].number);
                hi[k] = static_cast<float>(amax->array[k].number);
                if (!std::isfinite(lo[k]) || !std::isfinite(hi[k])) ok = false;
            }
            if (!ok) continue;
            for (int k = 0; k < 3; ++k) {
                mn[k] = std::min(mn[k], lo[k]);
                mx[k] = std::max(mx[k], hi[k]);
            }
            any = true;
        }
    }
    if (!any) return false;
    for (int k = 0; k < 3; ++k) {
        out_min[k] = mn[k];
        out_max[k] = mx[k];
    }
    return true;
}

// Rotate v by the unit quaternion q (x, y, z, w): v' = v + 2*w*(q x v) + 2*(q x (q x v)).
void rotateByQuat(const float q[4], const float v[3], float out[3])
{
    const float qx = q[0], qy = q[1], qz = q[2], qw = q[3];
    const float cx = qy * v[2] - qz * v[1];
    const float cy = qz * v[0] - qx * v[2];
    const float cz = qx * v[1] - qy * v[0];
    const float ccx = qy * cz - qz * cy;
    const float ccy = qz * cx - qx * cz;
    const float ccz = qx * cy - qy * cx;
    out[0] = v[0] + 2.0f * (qw * cx + ccx);
    out[1] = v[1] + 2.0f * (qw * cy + ccy);
    out[2] = v[2] + 2.0f * (qw * cz + ccz);
}

bool readFileBytes(const std::string& path, size_t max_bytes, std::vector<uint8_t>& out, std::string& out_error)
{
    std::error_code ec;
    const uintmax_t sz = fs::file_size(path, ec);
    if (ec) {
        out_error = "cannot stat file: " + path;
        return false;
    }
    if (sz > max_bytes) {
        out_error = "file exceeds size limit: " + path;
        return false;
    }
    std::ifstream in(path, std::ios::binary);
    if (!in) {
        out_error = "cannot open file: " + path;
        return false;
    }
    out.resize(static_cast<size_t>(sz));
    if (sz > 0) in.read(reinterpret_cast<char*>(out.data()), static_cast<std::streamsize>(sz));
    if (!in && sz > 0) {
        out_error = "cannot read file: " + path;
        return false;
    }
    return true;
}

bool isFiniteIn(float v, float lo, float hi)
{
    return std::isfinite(v) && v >= lo && v <= hi;
}

} // namespace

bool SceneRuntime::readPackFile(const std::string& relative_path, std::vector<uint8_t>& out, size_t max_bytes,
                                std::string& out_error) const
{
    local_pack::LocalSceneAsset asset;
    if (!findAsset(relative_path, asset)) {
        out_error = "asset is not part of the installed pack: " + relative_path;
        return false;
    }
    return readFileBytes((fs::path(install_dir_) / relative_path).string(), max_bytes, out, out_error);
}

bool SceneRuntime::findAsset(const std::string& path, local_pack::LocalSceneAsset& out) const
{
    for (const auto& a : assets_) {
        if (a.path == path) {
            out = a;
            return true;
        }
    }
    return false;
}

bool SceneRuntime::loadPack(const std::string& pack_path, const std::string& library_root, std::string& out_error,
                            bool* out_replaced)
{
    local_pack::LocalSceneEntry entry;
    bool replaced = false;
    if (!local_pack::installPack(pack_path, library_root, entry, &replaced, out_error)) {
        return false;
    }
    if (!loadInstalled(entry, out_error)) return false;
    if (out_replaced) *out_replaced = replaced;
    return true;
}

bool SceneRuntime::loadInstalled(const local_pack::LocalSceneEntry& entry, std::string& out_error)
{
    *this = SceneRuntime();
    install_dir_ = entry.directory;
    assets_ = entry.assets;
    if (!loadFromEntry(entry, out_error)) {
        *this = SceneRuntime();
        return false;
    }
    return true;
}

bool SceneRuntime::loadFromEntry(const local_pack::LocalSceneEntry& entry, std::string& out_error)
{
    if (!local_pack::readInstalledManifest(entry, manifest_json_, out_error)) return false;

    json::Value root;
    if (!json::parse(manifest_json_, root, out_error) || !root.isObject()) {
        out_error = "manifest.json is not valid JSON: " + out_error;
        return false;
    }
    const json::Value* fmt = root.find("format");
    const json::Value* ver = root.find("formatVersion");
    if (!fmt || fmt->text() != local_pack::kPackFormat || !ver || !ver->isNumber() ||
        (ver->number != 1 && ver->number != 2)) {
        out_error = "unsupported manifest format or version";
        return false;
    }
    format_version_ = static_cast<int>(ver->number);

    const json::Value* scene = root.find("scene");
    if (!scene || !scene->isObject()) {
        out_error = "manifest.scene is missing";
        return false;
    }
    scene_id_ = scene->find("id") ? scene->find("id")->text() : std::string();
    title_ = scene->find("title") ? scene->find("title")->text() : std::string();
    description_ = scene->find("description") ? scene->find("description")->text() : std::string();

    auto parseEnv = [this](const json::Value& obj) {
        const std::string type = obj.find("type") ? obj.find("type")->text() : std::string();
        if (type == "equirectangular") {
            env_.equirect = true;
            env_.image = obj.find("image") ? obj.find("image")->text() : std::string();
            env_.rotation_degrees = readNumber(obj, "rotationDegrees", 0.0f);
            const float exposure = readNumber(obj, "exposure", 1.0f);
            env_.exposure = (std::isfinite(exposure) && exposure > 0.0f) ? exposure : 1.0f;
        } else {
            env_.use_sl_native_sky = obj.find("useSlNativeSky") ? obj.find("useSlNativeSky")->flag(false) : false;
            env_.use_sl_native_lighting =
                obj.find("useSlNativeLighting") ? obj.find("useSlNativeLighting")->flag(false) : false;
            env_.weather = obj.find("weather") ? obj.find("weather")->text("clear") : std::string("clear");
            env_.weather_intensity = readNumber(obj, "weatherIntensity", 0.0f);
        }
    };

    auto parseModels = [this, &out_error](const json::Value* models) -> bool {
        if (!models) return true;
        if (!models->isArray()) {
            out_error = "content.models must be an array";
            return false;
        }
        for (const auto& m : models->array) {
            if (!m.isObject()) continue;
            ModelSpec spec;
            spec.id = m.find("id") ? m.find("id")->text() : std::string();
            spec.name = m.find("name") ? m.find("name")->text() : spec.id;
            spec.asset = m.find("asset") ? m.find("asset")->text() : std::string();
            if (spec.asset.empty()) continue;
            if (!readNumberArray(m.find("position"), spec.position, 3)) {
                spec.position[0] = spec.position[1] = spec.position[2] = 0.0f;
            }
            if (!readNumberArray(m.find("rotation"), spec.rotation, 4)) {
                spec.rotation[0] = spec.rotation[1] = spec.rotation[2] = 0.0f;
                spec.rotation[3] = 1.0f;
            }
            if (!readNumberArray(m.find("scale"), spec.scale, 3)) {
                spec.scale[0] = spec.scale[1] = spec.scale[2] = 1.0f;
            }
            models_.push_back(std::move(spec));
        }
        return true;
    };

    const json::Value* content = root.find("content");
    if (format_version_ == 1) {
        if (content && content->isObject()) {
            if (const json::Value* env = content->find("environment"); env && env->isObject()) parseEnv(*env);
            if (!parseModels(content->find("models"))) return false;
        }
    } else {
        if (const json::Value* env = root.find("environment"); env && env->isObject()) parseEnv(*env);
        if (content && content->isObject()) {
            if (const json::Value* env = content->find("environment"); env && env->isObject()) parseEnv(*env);
            if (!parseModels(content->find("models"))) return false;
        }
        if (const json::Value* terrain = root.find("terrain"); terrain && terrain->isObject()) {
            has_terrain_ = true;
            heightmap_path_ = terrain->find("heightmap") ? terrain->find("heightmap")->text() : std::string();
            terrain_size_[0] = kDefaultTerrainSizeX;
            terrain_size_[1] = kDefaultTerrainSizeY;
            readNumberArray(terrain->find("sizeMeters"), terrain_size_, 2);
            height_range_[0] = kDefaultHeightMin;
            height_range_[1] = kDefaultHeightMax;
            readNumberArray(terrain->find("heightRangeMeters"), height_range_, 2);
            if (height_range_[1] <= height_range_[0]) {
                out_error = "terrain.heightRangeMeters must satisfy max > min";
                return false;
            }
            skirt_depth_ = readNumber(*terrain, "skirtDepthMeters", kDefaultSkirt);
            if (skirt_depth_ < 0.0f) skirt_depth_ = 0.0f;
            if (const json::Value* sm = terrain->find("splatmap"); sm && sm->isString() && !sm->string.empty()) {
                has_splatmap_ = true;
                splatmap_path_ = sm->string;
            }
        }
        if (const json::Value* water = root.find("water"); water && water->isString() && !water->string.empty()) {
            std::vector<uint8_t> wbytes;
            if (!readPackFile(water->string, wbytes, kMaxWaterJsonBytes, out_error)) return false;
            if (!parseWaterJson(wbytes, out_error)) return false;
            water_.present = true;
        }
        if (const json::Value* objects = root.find("objects"); objects && objects->isObject()) {
            if (const json::Value* glb = objects->find("optionalGlb"); glb && glb->isString() && !glb->string.empty()) {
                objects_glb_ = glb->string;
            }
        }
        if (const json::Value* v = root.find("min_z"); v && v->isNumber()) {
            has_explicit_min_z_ = true;
            explicit_min_z_ = static_cast<float>(v->number);
        }
        if (const json::Value* v = root.find("max_z"); v && v->isNumber()) {
            has_explicit_max_z_ = true;
            explicit_max_z_ = static_cast<float>(v->number);
        }
        if (const json::Value* v = root.find("layer_radius_z"); v && v->isNumber() && v->number > 0.0) {
            layer_radius_z_ = static_cast<float>(v->number);
        }
        if (const json::Value* v = root.find("hide_outside_parcel"); v && v->isBool()) {
            hide_outside_ = v->boolean;
        }
        if (const json::Value* fp = root.find("footprint_xy"); fp && fp->isArray()) {
            for (const auto& pt : fp->array) {
                if (pt.isArray() && pt.array.size() == 2 && pt.array[0].isNumber() && pt.array[1].isNumber()) {
                    footprint_xy_.push_back(
                        {static_cast<float>(pt.array[0].number), static_cast<float>(pt.array[1].number)});
                }
            }
            // Same sanitisation as the Viewer: drop closing duplicate, reject invalid polygons.
            if (!visibility::sanitizePolygon(footprint_xy_)) footprint_xy_.clear();
        }
    }

    // Decode the terrain heightfield (host-side authority for collision + bounds).
    if (has_terrain_) {
        std::vector<uint8_t> hbytes;
        if (!readPackFile(heightmap_path_, hbytes, kMaxHeightmapBytes, out_error)) return false;
        HeightField field;
        std::string png_err;
        if (!decodeHeightmapPng(hbytes, field, png_err)) {
            out_error = "terrain.heightmap: " + png_err;
            return false;
        }
        grid_w_ = field.width;
        grid_h_ = field.height;
        heights_ = std::move(field.normalized);
    }

    // The optional v2 GLB sits at the scene anchor on the ground.
    if (!objects_glb_.empty()) {
        ModelSpec spec;
        spec.id = "optional_glb";
        spec.name = std::string("Optional GLB");
        spec.asset = objects_glb_;
        spec.position[0] = 0.0f;
        spec.position[1] = 0.0f;
        spec.position[2] = 0.0f;
        models_.push_back(std::move(spec));
    }

    // Resolve model bounds (world space) for touch/pay picking and the JS fallback host.
    for (auto& m : models_) {
        m.world_center[0] = anchor_[0] + m.position[0];
        m.world_center[1] = anchor_[1] + m.position[1];
        m.world_center[2] = anchor_[2] + m.position[2];
        std::vector<uint8_t> asset_bytes;
        std::string aerr;
        const hybridworld::inrealm::local_pack::LocalSceneAsset* asset = nullptr;
        for (const auto& a : assets_) {
            if (a.path == m.asset) {
                asset = &a;
                break;
            }
        }
        if (!asset) continue;
        if (!readFileBytes((fs::path(install_dir_) / m.asset).string(), 64ull * 1024 * 1024, asset_bytes, aerr)) {
            continue;
        }
        float lmin[3], lmax[3];
        if (!glbLocalBounds(asset_bytes, lmin, lmax)) continue;
        float wmin[3] = {1e30f, 1e30f, 1e30f};
        float wmax[3] = {-1e30f, -1e30f, -1e30f};
        for (int c = 0; c < 8; ++c) {
            const float local[3] = {((c & 1) ? lmax[0] : lmin[0]) * m.scale[0],
                                    ((c & 2) ? lmax[1] : lmin[1]) * m.scale[1],
                                    ((c & 4) ? lmax[2] : lmin[2]) * m.scale[2]};
            float rot[3];
            rotateByQuat(m.rotation, local, rot);
            for (int k = 0; k < 3; ++k) {
                const float w = m.world_center[k] + rot[k];
                wmin[k] = std::min(wmin[k], w);
                wmax[k] = std::max(wmax[k], w);
            }
        }
        m.has_bounds = true;
        for (int k = 0; k < 3; ++k) {
            m.bounds_min[k] = wmin[k];
            m.bounds_max[k] = wmax[k];
        }
    }

    // World bounds: terrain rectangle > footprint polygon bounds > anchor +/- layer radius.
    if (has_terrain_) {
        min_x_ = anchor_[0] - terrain_size_[0] * 0.5f;
        max_x_ = anchor_[0] + terrain_size_[0] * 0.5f;
        min_y_ = anchor_[1] - terrain_size_[1] * 0.5f;
        max_y_ = anchor_[1] + terrain_size_[1] * 0.5f;
    } else if (footprint_xy_.size() >= 3) {
        min_x_ = max_x_ = footprint_xy_[0][0];
        min_y_ = max_y_ = footprint_xy_[0][1];
        for (const auto& p : footprint_xy_) {
            min_x_ = std::min(min_x_, p[0]);
            max_x_ = std::max(max_x_, p[0]);
            min_y_ = std::min(min_y_, p[1]);
            max_y_ = std::max(max_y_, p[1]);
        }
    } else {
        min_x_ = anchor_[0] - layer_radius_z_;
        max_x_ = anchor_[0] + layer_radius_z_;
        min_y_ = anchor_[1] - layer_radius_z_;
        max_y_ = anchor_[1] + layer_radius_z_;
    }

    buildLayers();
    return true;
}

bool SceneRuntime::parseWaterJson(const std::vector<uint8_t>& bytes, std::string& out_error)
{
    json::Value doc;
    std::string perr;
    if (!json::parse(std::string(bytes.begin(), bytes.end()), doc, perr) || !doc.isObject()) {
        out_error = "Invalid water.json: expected JSON object (" + perr + ")";
        return false;
    }
    WaterSpec w;
    w.present = true;
    w.level_offset = readNumber(doc, "localWaterLevelMeters", 0.0f);
    w.size[0] = has_terrain_ ? terrain_size_[0] : kDefaultTerrainSizeX;
    w.size[1] = has_terrain_ ? terrain_size_[1] : kDefaultTerrainSizeY;
    float tmp2[2];
    if (readNumberArray(doc.find("sizeMeters"), tmp2, 2)) {
        w.size[0] = tmp2[0];
        w.size[1] = tmp2[1];
    }
    float tmp4[4];
    if (readNumberArray(doc.find("shallowColor"), tmp4, 4)) {
        for (int i = 0; i < 4; ++i) w.shallow[i] = tmp4[i];
    }
    if (readNumberArray(doc.find("deepColor"), tmp4, 4)) {
        for (int i = 0; i < 4; ++i) w.deep[i] = tmp4[i];
    }
    w.wave_amplitude = readNumber(doc, "waveAmplitude", 0.12f);
    w.wave_frequency = readNumber(doc, "waveFrequency", 1.4f);
    if (readNumberArray(doc.find("flowDirection"), tmp2, 2)) {
        w.flow[0] = tmp2[0];
        w.flow[1] = tmp2[1];
    }
    if (!isFiniteIn(w.level_offset, -2000.0f, 2000.0f) || !isFiniteIn(w.size[0], 1.0f, 200000.0f) ||
        !isFiniteIn(w.size[1], 1.0f, 200000.0f) || !isFiniteIn(w.wave_amplitude, 0.0f, 50.0f) ||
        !isFiniteIn(w.wave_frequency, 0.0f, 100.0f) || !isFiniteIn(w.flow[0], -10.0f, 10.0f) ||
        !isFiniteIn(w.flow[1], -10.0f, 10.0f)) {
        out_error = "water.json contains out-of-range or non-finite numeric parameter";
        return false;
    }
    for (int i = 0; i < 4; ++i) {
        if (!isFiniteIn(w.shallow[i], 0.0f, 1.0f) || !isFiniteIn(w.deep[i], 0.0f, 1.0f)) {
            out_error = "water.json color components must be finite in [0,1]";
            return false;
        }
    }
    water_ = w;
    return true;
}

void SceneRuntime::buildLayers()
{
    // Measured content bounds, relative to the anchor (same rules as the Viewer):
    // terrain height range + skirt, water level +/- wave pad.
    bool have_measured = false;
    float mmin = 0.0f, mmax = 0.0f;
    auto include = [&](float lo, float hi) {
        if (!have_measured) {
            mmin = lo;
            mmax = hi;
            have_measured = true;
        } else {
            mmin = std::min(mmin, lo);
            mmax = std::max(mmax, hi);
        }
    };
    if (has_terrain_) include(height_range_[0] - skirt_depth_, height_range_[1]);
    if (water_.present) {
        const float level = water_.level_offset;
        const float pad = std::fabs(water_.wave_amplitude) + 0.5f;
        include(level - pad, level + pad);
    }

    LayerSpec layer;
    layer.name = "scene";
    if (has_explicit_min_z_ && has_explicit_max_z_ && explicit_max_z_ > explicit_min_z_) {
        layer.min_z = anchor_[2] + explicit_min_z_;
        layer.max_z = anchor_[2] + explicit_max_z_;
    } else if (have_measured) {
        layer.min_z = anchor_[2] + mmin;
        layer.max_z = anchor_[2] + mmax;
    } else {
        layer.min_z = anchor_[2] - layer_radius_z_;
        layer.max_z = anchor_[2] + layer_radius_z_;
    }
    if (footprint_xy_.size() >= 3) layer.polygon_xy = footprint_xy_;
    layers_.clear();
    layers_.push_back(std::move(layer));
}

float SceneRuntime::groundZAt(float x, float y) const
{
    if (!has_terrain_ || grid_w_ < 2 || grid_h_ < 2) return anchor_[2];
    const float fx = (x - min_x_) / terrain_size_[0] * static_cast<float>(grid_w_ - 1);
    const float fy = (y - min_y_) / terrain_size_[1] * static_cast<float>(grid_h_ - 1);
    const float cx = std::clamp(fx, 0.0f, static_cast<float>(grid_w_ - 1));
    const float cy = std::clamp(fy, 0.0f, static_cast<float>(grid_h_ - 1));
    const uint32_t x0 = static_cast<uint32_t>(std::floor(cx));
    const uint32_t y0 = static_cast<uint32_t>(std::floor(cy));
    const uint32_t x1 = std::min(x0 + 1, grid_w_ - 1);
    const uint32_t y1 = std::min(y0 + 1, grid_h_ - 1);
    const float tx = cx - static_cast<float>(x0);
    const float ty = cy - static_cast<float>(y0);
    const float h00 = heights_[static_cast<size_t>(y0) * grid_w_ + x0];
    const float h10 = heights_[static_cast<size_t>(y0) * grid_w_ + x1];
    const float h01 = heights_[static_cast<size_t>(y1) * grid_w_ + x0];
    const float h11 = heights_[static_cast<size_t>(y1) * grid_w_ + x1];
    const float top = h00 + (h10 - h00) * tx;
    const float bottom = h01 + (h11 - h01) * tx;
    const float n = std::clamp(top + (bottom - top) * ty, 0.0f, 1.0f);
    return anchor_[2] + height_range_[0] + n * (height_range_[1] - height_range_[0]);
}

bool SceneRuntime::pointVisible(float x, float y, float z) const
{
    if (x < min_x_ || x > max_x_ || y < min_y_ || y > max_y_) return false;
    for (const auto& layer : layers_) {
        visibility::Layer pl;
        pl.polygon_xy = layer.polygon_xy;
        pl.min_z = layer.min_z;
        pl.max_z = layer.max_z;
        if (pl.polygon_xy.empty()) {
            if (z >= pl.min_z && z <= pl.max_z) return true;
        } else if (visibility::layerContainsPoint(pl, x, y, z)) {
            return true;
        }
    }
    return false;
}

json::Value SceneRuntime::toApiJson() const
{
    using json::Value;
    Value root = Value::objectValue();
    {
        Value scene = Value::objectValue();
        scene["id"] = Value::stringValue(scene_id_);
        scene["title"] = Value::stringValue(title_);
        scene["description"] = Value::stringValue(description_);
        scene["formatVersion"] = Value::numberValue(format_version_);
        root["scene"] = std::move(scene);
    }
    {
        Value world = Value::objectValue();
        Value anchor = Value::arrayValue();
        for (int i = 0; i < 3; ++i) anchor.push(Value::numberValue(anchor_[i]));
        world["anchor"] = std::move(anchor);
        Value bounds = Value::objectValue();
        Value bmin = Value::arrayValue();
        bmin.push(Value::numberValue(min_x_));
        bmin.push(Value::numberValue(min_y_));
        Value bmax = Value::arrayValue();
        bmax.push(Value::numberValue(max_x_));
        bmax.push(Value::numberValue(max_y_));
        bounds["min"] = std::move(bmin);
        bounds["max"] = std::move(bmax);
        world["bounds"] = std::move(bounds);
        world["hasTerrain"] = Value::booleanValue(has_terrain_);
        world["hasWater"] = Value::booleanValue(water_.present);
        world["hasSplatmap"] = Value::booleanValue(has_splatmap_);
        if (has_terrain_) {
            Value terrain = Value::objectValue();
            Value size = Value::arrayValue();
            size.push(Value::numberValue(terrain_size_[0]));
            size.push(Value::numberValue(terrain_size_[1]));
            terrain["sizeMeters"] = std::move(size);
            Value range = Value::arrayValue();
            range.push(Value::numberValue(height_range_[0]));
            range.push(Value::numberValue(height_range_[1]));
            terrain["heightRangeMeters"] = std::move(range);
            terrain["skirtDepthMeters"] = Value::numberValue(skirt_depth_);
            Value grid = Value::arrayValue();
            grid.push(Value::numberValue(grid_w_));
            grid.push(Value::numberValue(grid_h_));
            terrain["grid"] = std::move(grid);
            terrain["heightmap"] = Value::stringValue(heightmap_path_);
            if (has_splatmap_) terrain["splatmap"] = Value::stringValue(splatmap_path_);
            world["terrain"] = std::move(terrain);
        }
        root["world"] = std::move(world);
    }
    {
        Value w = Value::objectValue();
        w["present"] = Value::booleanValue(water_.present);
        w["localWaterLevelMeters"] = Value::numberValue(water_.level_offset);
        Value size = Value::arrayValue();
        size.push(Value::numberValue(water_.size[0]));
        size.push(Value::numberValue(water_.size[1]));
        w["sizeMeters"] = std::move(size);
        for (int i = 0; i < 2; ++i) {
            Value c = Value::arrayValue();
            const float* src = (i == 0) ? water_.shallow : water_.deep;
            for (int k = 0; k < 4; ++k) c.push(Value::numberValue(src[k]));
            w[i == 0 ? "shallowColor" : "deepColor"] = std::move(c);
        }
        w["waveAmplitude"] = Value::numberValue(water_.wave_amplitude);
        w["waveFrequency"] = Value::numberValue(water_.wave_frequency);
        Value flow = Value::arrayValue();
        flow.push(Value::numberValue(water_.flow[0]));
        flow.push(Value::numberValue(water_.flow[1]));
        w["flowDirection"] = std::move(flow);
        root["water"] = std::move(w);
    }
    {
        Value env = Value::objectValue();
        env["equirect"] = Value::booleanValue(env_.equirect);
        if (env_.equirect) {
            env["image"] = Value::stringValue(env_.image);
        }
        env["rotationDegrees"] = Value::numberValue(env_.rotation_degrees);
        env["exposure"] = Value::numberValue(env_.exposure);
        env["useSlNativeSky"] = Value::booleanValue(env_.use_sl_native_sky);
        env["useSlNativeLighting"] = Value::booleanValue(env_.use_sl_native_lighting);
        env["weather"] = Value::stringValue(env_.weather);
        env["weatherIntensity"] = Value::numberValue(env_.weather_intensity);
        root["environment"] = std::move(env);
    }
    {
        Value models = Value::arrayValue();
        for (const auto& m : models_) {
            Value mv = Value::objectValue();
            mv["id"] = Value::stringValue(m.id);
            mv["name"] = Value::stringValue(m.name);
            mv["asset"] = Value::stringValue(m.asset);
            Value pos = Value::arrayValue();
            for (int i = 0; i < 3; ++i) pos.push(Value::numberValue(m.position[i]));
            mv["position"] = std::move(pos);
            Value rot = Value::arrayValue();
            for (int i = 0; i < 4; ++i) rot.push(Value::numberValue(m.rotation[i]));
            mv["rotation"] = std::move(rot);
            Value scl = Value::arrayValue();
            for (int i = 0; i < 3; ++i) scl.push(Value::numberValue(m.scale[i]));
            mv["scale"] = std::move(scl);
            Value wc = Value::arrayValue();
            for (int i = 0; i < 3; ++i) wc.push(Value::numberValue(m.world_center[i]));
            mv["worldCenter"] = std::move(wc);
            if (m.has_bounds) {
                Value b = Value::objectValue();
                Value bmin = Value::arrayValue();
                Value bmax = Value::arrayValue();
                for (int i = 0; i < 3; ++i) {
                    bmin.push(Value::numberValue(m.bounds_min[i]));
                    bmax.push(Value::numberValue(m.bounds_max[i]));
                }
                b["min"] = std::move(bmin);
                b["max"] = std::move(bmax);
                mv["bounds"] = std::move(b);
            }
            models.push(std::move(mv));
        }
        root["models"] = std::move(models);
    }
    {
        Value layers = Value::arrayValue();
        for (const auto& layer : layers_) {
            Value lv = Value::objectValue();
            lv["name"] = Value::stringValue(layer.name);
            lv["minZ"] = Value::numberValue(layer.min_z);
            lv["maxZ"] = Value::numberValue(layer.max_z);
            Value poly = Value::arrayValue();
            for (const auto& pt : layer.polygon_xy) {
                Value p = Value::arrayValue();
                p.push(Value::numberValue(pt[0]));
                p.push(Value::numberValue(pt[1]));
                poly.push(std::move(p));
            }
            lv["polygon"] = std::move(poly);
            layers.push(std::move(lv));
        }
        root["layers"] = std::move(layers);
    }
    {
        Value policy = Value::objectValue();
        policy["playerMode"] = Value::stringValue("player");
        policy["readOnly"] = Value::booleanValue(true);
        policy["hideOutside"] = Value::booleanValue(hide_outside_);
        root["policy"] = std::move(policy);
    }
    return root;
}

} // namespace wv