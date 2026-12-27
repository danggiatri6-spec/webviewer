#pragma once

// Authoritative Player-mode world simulation for the webviewer host.
// The C++ side owns the player state and movement rules; the three.js web
// client only renders the state and sends input intents. All motion is
// confined to the active visibility layer (unified layer policy) and the
// terrain surface (bilinear ground collision), so a hostile client cannot
// walk through geometry, leave the scene, or fly out of the layer bounds.

#include "scene.h"

#include <cstdint>
#include <string>

namespace wv {

struct PlayerState {
    float x{0.0f}; // region-local meters
    float y{0.0f};
    float z{0.0f}; // feet
    float yaw{0.0f};   // radians, CCW from +X
    float pitch{0.0f}; // radians, up positive
    float vertical_velocity{0.0f};
    bool on_ground{true};
    bool flying{false};
    bool sitting{false};          // seated on a seat target (movement is blocked until standing)
    std::string seat_id;          // seat identifier while sitting ("" otherwise)
    float eye_height{1.7f};       // eye height above z: standing 1.7, seated lower (set on sit)
    uint64_t seq{0};
};

struct PlayerInput {
    float move_forward{0.0f}; // -1..1
    float move_strafe{0.0f};  // -1..1 (right positive)
    bool run{false};
    float look_dyaw{0.0f};   // radians, accumulated until next tick
    float look_dpitch{0.0f}; // radians
    bool jump{false};      // edge: jump / ascend while flying
    bool toggle_fly{false}; // edge
    float vertical{0.0f};   // -1..1, used while flying (+ ascend / - descend)
};

class PlayerWorld {
public:
    static constexpr float kTickRate = 30.0f;
    static constexpr float kEyeHeight = 1.7f;
    static constexpr float kWalkSpeed = 3.0f;  // m/s (SL walk)
    static constexpr float kRunSpeed = 6.0f;   // m/s (SL run)
    static constexpr float kFlySpeed = 4.0f;   // m/s
    static constexpr float kGravity = 9.8f;    // m/s^2
    static constexpr float kJumpSpeed = 5.0f;  // m/s  (~1.27 m apex)

    // Initialise from a loaded scene. spawn_x / spawn_y may be NaN to use the
    // automatic spawn (scene centre, nearest visible point inside the layer).
    bool init(const SceneRuntime& scene, float spawn_x, float spawn_y, float spawn_yaw, std::string& out_error);

    // Merge an input intent from the client (latest continuous values,
    // accumulated look deltas, sticky edge triggers).
    void queueInput(const PlayerInput& in);

    // Clear continuous input (e.g. the controlling client disconnected).
    void clearInput();

    // Advance the simulation by dt seconds.
    void step(float dt);

    // Sit down at a seat target (hip point = x/y/z, facing yaw). The point must
    // satisfy the scene visibility policy. Movement input is released.
    bool sitAt(float x, float y, float z, float yaw, float seated_eye_height, const std::string& seat_id,
               std::string& out_error);

    // Stand up from the current seat: tries to step slightly behind the seat
    // (inside the layer policy), otherwise stands at the seat point. No-op when
    // not sitting. Returns true if the player was sitting.
    bool standUp();

    const PlayerState& state() const { return state_; }
    PlayerWorld& world_mut() { return *this; }
    // Current eye height above the feet/hip z (1.7 standing, seat value while sitting).
    float eyeHeight() const { return state_.eye_height; }
    float groundZAt(float x, float y) const { return scene_->groundZAt(x, y); }
    float ceilingZ() const { return ceiling_z_; }
    float floorZ() const { return floor_z_; }
    const SceneRuntime& scene() const { return *scene_; }

private:
    const SceneRuntime* scene_{nullptr};
    PlayerState state_;
    PlayerInput pending_;
    float ceiling_z_{0.0f};
    float floor_z_{0.0f};
    float boundary_inset_{0.25f};
    bool canStand(float x, float y, float z) const;
};

} // namespace wv