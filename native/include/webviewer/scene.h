#pragma once

// Scene runtime descriptor for the webviewer host: turns a validated
// ".inrealm" scene pack (inrealm-scene-pack v1 / v2) installed into the local
// library into the data the Player-mode world needs: terrain heightfield,
// water parameters, environment, GLB models and the unified visibility layer
// policy (same rules as the InRealm Viewer's inrealm_visibility_policy).

#include "heightmap.h"
#include "json.h"
#include "local_scene_pack.h"
#include "visibility_policy.h"

#include <array>
#include <cstdint>
#include <string>
#include <vector>

namespace wv {

struct WaterSpec {
    bool present{false};
    float level_offset{0.0f}; // relative to anchor z, meters
    float size[2]{0.0f, 0.0f};
    float shallow[4]{0.18f, 0.68f, 0.72f, 0.65f};
    float deep[4]{0.03f, 0.18f, 0.34f, 0.92f};
    float wave_amplitude{0.12f};
    float wave_frequency{1.4f};
    float flow[2]{1.0f, 0.35f};
};

struct ModelSpec {
    std::string id;
    std::string name;
    std::string asset;
    float position[3]{0.0f, 0.0f, 0.0f}; // relative to anchor
    float rotation[4]{0.0f, 0.0f, 0.0f, 1.0f}; // quaternion xyzw
    float scale[3]{1.0f, 1.0f, 1.0f};
    // World-space (region-local, anchor included) axis-aligned bounds derived
    // from the GLB POSITION accessor min/max and the placement transform.
    // has_bounds is false when the asset is not a readable GLB or has no bounds.
    bool has_bounds{false};
    float bounds_min[3]{0.0f, 0.0f, 0.0f};
    float bounds_max[3]{0.0f, 0.0f, 0.0f};
    float world_center[3]{0.0f, 0.0f, 0.0f}; // anchor + position
};

struct EnvSpec {
    bool equirect{false};
    std::string image;
    float rotation_degrees{0.0f};
    float exposure{1.0f};
    bool use_sl_native_sky{false};
    bool use_sl_native_lighting{false};
    std::string weather{"clear"};
    float weather_intensity{0.0f};
};

struct LayerSpec {
    std::string name{"scene"};
    std::vector<std::array<float, 2>> polygon_xy; // region-local; empty = no extra XY restriction
    float min_z{0.0f};
    float max_z{0.0f};
};

// Runtime description of one loaded Scene Pack.
class SceneRuntime {
public:
    // Validate + install (or replace) a .inrealm pack into <library_root> and load it.
    bool loadPack(const std::string& pack_path,
                  const std::string& library_root,
                  std::string& out_error,
                  bool* out_replaced = nullptr);

    // Load a pack that is already installed in the library.
    bool loadInstalled(const hybridworld::inrealm::local_pack::LocalSceneEntry& entry, std::string& out_error);

    bool hasTerrain() const { return has_terrain_; }
    float anchorX() const { return anchor_[0]; }
    float anchorY() const { return anchor_[1]; }
    float anchorZ() const { return anchor_[2]; }

    // Terrain / world bounds (region-local meters).
    float minX() const { return min_x_; }
    float maxX() const { return max_x_; }
    float minY() const { return min_y_; }
    float maxY() const { return max_y_; }

    // Ground height (world Z) at region-local XY: bilinear over the height grid.
    // Without terrain the world is flat at the anchor Z.
    float groundZAt(float x, float y) const;

    // Unified layer visibility policy: point (region-local) is visible when it
    // is inside the world bounds AND inside at least one layer (Z range +
    // optional footprint polygon).
    bool pointVisible(float x, float y, float z) const;

    // Find an asset that belongs to the installed pack (exact asset path match).
    bool findAsset(const std::string& path, hybridworld::inrealm::local_pack::LocalSceneAsset& out) const;

    const std::string& sceneId() const { return scene_id_; }
    const std::string& title() const { return title_; }
    const std::string& description() const { return description_; }
    int formatVersion() const { return format_version_; }
    const std::string& installDir() const { return install_dir_; }
    const std::string& manifestJson() const { return manifest_json_; }
    bool hideOutsideParcel() const { return hide_outside_; }
    const WaterSpec& water() const { return water_; }
    const EnvSpec& env() const { return env_; }
    const std::vector<ModelSpec>& models() const { return models_; }
    const std::vector<LayerSpec>& layers() const { return layers_; }
    bool hasSplatmap() const { return has_splatmap_; }
    const std::string& splatmapPath() const { return splatmap_path_; }
    const std::string& heightmapPath() const { return heightmap_path_; }
    uint32_t gridWidth() const { return grid_w_; }
    uint32_t gridHeight() const { return grid_h_; }
    const std::vector<float>& heights() const { return heights_; }
    float terrainSizeX() const { return terrain_size_[0]; }
    float terrainSizeY() const { return terrain_size_[1]; }
    float heightMin() const { return height_range_[0]; }
    float heightMax() const { return height_range_[1]; }
    float skirtDepth() const { return skirt_depth_; }
    const std::string& objectsGlbPath() const { return objects_glb_; }

    json::Value toApiJson() const;

private:
    bool loadFromEntry(const hybridworld::inrealm::local_pack::LocalSceneEntry& entry, std::string& out_error);
    bool readPackFile(const std::string& relative_path, std::vector<uint8_t>& out, size_t max_bytes,
                      std::string& out_error) const;
    bool parseWaterJson(const std::vector<uint8_t>& bytes, std::string& out_error);
    void buildLayers();

    std::string scene_id_;
    std::string title_;
    std::string description_;
    int format_version_{0};
    std::string manifest_json_;
    std::string install_dir_;

    float anchor_[3]{0.0f, 0.0f, 0.0f};

    bool has_terrain_{false};
    float terrain_size_[2]{0.0f, 0.0f};
    float height_range_[2]{0.0f, 0.0f};
    float skirt_depth_{8.0f};
    uint32_t grid_w_{0};
    uint32_t grid_h_{0};
    std::vector<float> heights_;
    bool has_splatmap_{false};
    std::string splatmap_path_;
    std::string heightmap_path_;
    std::string objects_glb_; // v2 optionalGlb, placed at anchor center on the ground

    WaterSpec water_;
    EnvSpec env_;
    std::vector<ModelSpec> models_;
    bool hide_outside_{true};
    float layer_radius_z_{50.0f};
    bool has_explicit_min_z_{false};
    bool has_explicit_max_z_{false};
    float explicit_min_z_{0.0f};
    float explicit_max_z_{0.0f};
    std::vector<std::array<float, 2>> footprint_xy_;

    float min_x_{0.0f}, max_x_{0.0f}, min_y_{0.0f}, max_y_{0.0f};
    std::vector<LayerSpec> layers_;
    std::vector<hybridworld::inrealm::local_pack::LocalSceneAsset> assets_;
};

} // namespace wv