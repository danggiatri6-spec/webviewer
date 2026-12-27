#pragma once

// Player-mode interaction map: which scene models can be touched (with the
// object's line in local chat), which are seats ("sit"), and which accept
// sandbox payments ("pay"). Upstream ".inrealm" packs do not describe
// interactions, so the host reads an optional JSON sidecar next to the pack
// (or --interactions <file>) and resolves every entry against the loaded
// SceneRuntime models (world positions + GLB bounds).

#include "json.h"
#include "scene.h"

#include <string>
#include <vector>

namespace wv {

struct TouchSpec {
    std::string entity;
    std::string label;
    std::string say; // object chat line shown when touched ("" = silent touch)
    float distance{10.0f};
    bool has_bounds{false};
    float bounds_min[3]{0.0f, 0.0f, 0.0f};
    float bounds_max[3]{0.0f, 0.0f, 0.0f};
    float center[3]{0.0f, 0.0f, 0.0f};
};

struct SeatSpec {
    std::string seat_id;
    std::string entity;
    std::string label;
    float pos[3]{0.0f, 0.0f, 0.0f}; // region-local hip point (model world position + offset)
    float yaw{0.0f};                // radians, player facing while seated
    float eye_height{0.85f};        // eye above pos z while seated
    float range{2.5f};              // max horizontal reach (player feet -> seat) to sit
};

struct PayTargetSpec {
    std::string entity;
    std::string label;
    std::string thank; // local chat line after a successful payment; %amount is replaced
    std::vector<int> presets{5, 10, 25};
    int max_amount{100000};
};

class InteractionMap {
public:
    // Every scene model is touchable with a generic line; no seats, no pay targets.
    static InteractionMap defaultsForScene(const SceneRuntime& scene);

    // Parse a sidecar document. Unknown model ids, wrong types or out-of-range
    // values are rejected (out_error explains which entry).
    bool loadFromJson(const json::Value& doc, const SceneRuntime& scene, std::string& out_error);

    const std::string& playerName() const { return player_name_; }
    const std::string& currency() const { return currency_; }
    int startingBalance() const { return starting_balance_; }
    bool fromSidecar() const { return from_sidecar_; }

    const std::vector<TouchSpec>& touchables() const { return touchables_; }
    const std::vector<SeatSpec>& seats() const { return seats_; }
    const std::vector<PayTargetSpec>& payTargets() const { return pay_targets_; }

    const TouchSpec* findTouch(const std::string& entity) const;
    const SeatSpec* findSeat(const std::string& seat_id_or_entity) const;
    const PayTargetSpec* findPayTarget(const std::string& entity) const;

    json::Value toApiJson() const;

private:
    std::string player_name_{"Guest"};
    std::string currency_{"L$"};
    int starting_balance_{1000};
    bool from_sidecar_{false};
    std::vector<TouchSpec> touchables_;
    std::vector<SeatSpec> seats_;
    std::vector<PayTargetSpec> pay_targets_;
};

} // namespace wv