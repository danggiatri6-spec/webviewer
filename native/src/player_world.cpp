#include "webviewer/player_world.h"

#include <algorithm>
#include <cmath>
#include <limits>

namespace wv {

namespace {

constexpr float kPi = 3.14159265358979323846f;

float wrapAngle(float a)
{
    while (a > kPi) a -= 2.0f * kPi;
    while (a < -kPi) a += 2.0f * kPi;
    return a;
}

} // namespace

bool PlayerWorld::init(const SceneRuntime& scene, float spawn_x, float spawn_y, float spawn_yaw, std::string& out_error)
{
    if (scene.hasTerrain() && (scene.gridWidth() < 2 || scene.gridHeight() < 2)) {
        out_error = "terrain heightfield is empty";
        return false;
    }
    scene_ = &scene;
    pending_ = PlayerInput{};
    state_ = PlayerState{};

    ceiling_z_ = scene.layers().empty() ? scene.anchorZ() + 50.0f : -1e9f;
    floor_z_ = scene.layers().empty() ? scene.anchorZ() - 50.0f : 1e9f;
    for (const auto& layer : scene.layers()) {
        ceiling_z_ = std::max(ceiling_z_, layer.max_z);
        floor_z_ = std::min(floor_z_, layer.min_z);
    }

    float sx = spawn_x;
    float sy = spawn_y;
    if (!std::isfinite(sx) || !std::isfinite(sy)) {
        // Automatic spawn: scene centre, else the nearest visible point on a
        // coarse grid (fail-closed: spawn must satisfy the layer policy).
        const float cx = (scene.minX() + scene.maxX()) * 0.5f;
        const float cy = (scene.minY() + scene.maxY()) * 0.5f;
        sx = std::numeric_limits<float>::quiet_NaN();
        sy = std::numeric_limits<float>::quiet_NaN();
        auto tryPoint = [&](float px, float py) {
            const float g = scene.groundZAt(px, py);
            if (scene.pointVisible(px, py, g)) {
                sx = px;
                sy = py;
                return true;
            }
            return false;
        };
        if (!tryPoint(cx, cy)) {
            constexpr int kProbe = 48;
            float best_dist = 1e30f;
            for (int iy = 0; iy <= kProbe; ++iy) {
                for (int ix = 0; ix <= kProbe; ++ix) {
                    const float px = scene.minX() + (scene.maxX() - scene.minX()) * (static_cast<float>(ix) / kProbe);
                    const float py = scene.minY() + (scene.maxY() - scene.minY()) * (static_cast<float>(iy) / kProbe);
                    const float g = scene.groundZAt(px, py);
                    if (!scene.pointVisible(px, py, g)) continue;
                    const float d = (px - cx) * (px - cx) + (py - cy) * (py - cy);
                    if (d < best_dist) {
                        best_dist = d;
                        sx = px;
                        sy = py;
                    }
                }
            }
        }
        if (!std::isfinite(sx) || !std::isfinite(sy)) {
            out_error = "no visible spawn point inside the scene layer bounds";
            return false;
        }
    } else {
        const float g = scene.groundZAt(sx, sy);
        if (!scene.pointVisible(sx, sy, g)) {
            out_error = "requested spawn point is outside the scene layer bounds";
            return false;
        }
    }

    state_.x = sx;
    state_.y = sy;
    state_.z = scene.groundZAt(sx, sy);
    state_.yaw = wrapAngle(std::isfinite(spawn_yaw) ? spawn_yaw : 0.0f);
    state_.pitch = 0.0f;
    state_.on_ground = true;
    state_.flying = false;
    state_.sitting = false;
    state_.seat_id.clear();
    state_.eye_height = kEyeHeight;
    state_.seq = 0;
    return true;
}

bool PlayerWorld::sitAt(float x, float y, float z, float yaw, float seated_eye_height, const std::string& seat_id,
                        std::string& out_error)
{
    if (!scene_) {
        out_error = "world is not initialised";
        return false;
    }
    if (!std::isfinite(x) || !std::isfinite(y) || !std::isfinite(z) || !std::isfinite(yaw) ||
        !std::isfinite(seated_eye_height)) {
        out_error = "seat target contains non-finite values";
        return false;
    }
    // Fail-closed: a seat outside the unified layer policy cannot be used.
    if (!scene_->pointVisible(x, y, z)) {
        out_error = "seat target is outside the scene layer bounds";
        return false;
    }
    state_.x = x;
    state_.y = y;
    state_.z = z;
    state_.yaw = wrapAngle(yaw);
    state_.pitch = 0.0f;
    state_.vertical_velocity = 0.0f;
    state_.flying = false;
    state_.on_ground = false;
    state_.sitting = true;
    state_.seat_id = seat_id;
    state_.eye_height = std::clamp(seated_eye_height, 0.3f, 2.5f);
    pending_ = PlayerInput{}; // release held movement so sitting is stable
    ++state_.seq;
    return true;
}

bool PlayerWorld::standUp()
{
    if (!scene_ || !state_.sitting) return false;
    // Try a small step behind the seat (opposite of the facing direction) so the
    // player does not end up inside the seat mesh; fall back to the seat point.
    float bx = state_.x - std::cos(state_.yaw) * 0.45f;
    float by = state_.y - std::sin(state_.yaw) * 0.45f;
    float ground = scene_->groundZAt(bx, by);
    if (!scene_->pointVisible(bx, by, ground)) {
        bx = state_.x;
        by = state_.y;
        ground = scene_->groundZAt(bx, by);
        if (!scene_->pointVisible(bx, by, ground)) {
            // Stay seated if there is nowhere valid to stand (fail-closed).
            return false;
        }
    }
    state_.x = bx;
    state_.y = by;
    state_.z = ground;
    state_.vertical_velocity = 0.0f;
    state_.on_ground = true;
    state_.flying = false;
    state_.sitting = false;
    state_.seat_id.clear();
    state_.eye_height = kEyeHeight;
    pending_ = PlayerInput{};
    ++state_.seq;
    return true;
}

void PlayerWorld::queueInput(const PlayerInput& in)
{
    pending_.move_forward = std::clamp(in.move_forward, -1.0f, 1.0f);
    pending_.move_strafe = std::clamp(in.move_strafe, -1.0f, 1.0f);
    pending_.run = in.run;
    pending_.vertical = std::clamp(in.vertical, -1.0f, 1.0f);
    pending_.look_dyaw += std::clamp(in.look_dyaw, -10.0f, 10.0f);
    pending_.look_dpitch += std::clamp(in.look_dpitch, -10.0f, 10.0f);
    if (in.jump) pending_.jump = true;
    if (in.toggle_fly) pending_.toggle_fly = true;
}

void PlayerWorld::clearInput()
{
    const bool sticky_jump = false;
    const bool sticky_fly = false;
    pending_ = PlayerInput{};
    pending_.jump = sticky_jump;
    pending_.toggle_fly = sticky_fly;
}

bool PlayerWorld::canStand(float x, float y, float z) const
{
    return scene_->pointVisible(x, y, z);
}

void PlayerWorld::step(float dt)
{
    if (!scene_) return;
    if (dt <= 0.0f) return;
    dt = std::min(dt, 0.1f); // never integrate huge steps after a stall

    // Looking around is always allowed (also while seated).
    state_.yaw = wrapAngle(state_.yaw + pending_.look_dyaw);
    state_.pitch = std::clamp(state_.pitch + pending_.look_dpitch, -1.45f, 1.45f);
    pending_.look_dyaw = 0.0f;
    pending_.look_dpitch = 0.0f;

    if (state_.sitting) {
        // Seated: no walking, jumping or flying. Any movement intent stands up
        // (and is consumed by standing; the next input moves the player).
        const bool wants_move = std::fabs(pending_.move_forward) > 0.01f ||
                                std::fabs(pending_.move_strafe) > 0.01f || pending_.jump;
        pending_.toggle_fly = false;
        pending_.jump = false;
        pending_.vertical = 0.0f;
        if (!wants_move) {
            ++state_.seq;
            return;
        }
        pending_.move_forward = 0.0f;
        pending_.move_strafe = 0.0f;
        pending_.run = false;
        if (!standUp()) {
            ++state_.seq;
            return;
        }
        // Fall through: the player is standing at a valid ground point.
    }

    if (pending_.toggle_fly) {
        state_.flying = !state_.flying;
        state_.vertical_velocity = 0.0f;
        if (state_.flying) state_.on_ground = false;
        pending_.toggle_fly = false;
    }

    float mf = std::clamp(pending_.move_forward, -1.0f, 1.0f);
    float ms = std::clamp(pending_.move_strafe, -1.0f, 1.0f);
    const float in_len = std::sqrt(mf * mf + ms * ms);
    if (in_len > 1.0f) {
        mf /= in_len;
        ms /= in_len;
    }
    const float cy = std::cos(state_.yaw);
    const float sy = std::sin(state_.yaw);
    // forward = (cos yaw, sin yaw); right = (sin yaw, -cos yaw)
    const float vx = cy * mf + sy * ms;
    const float vy = sy * mf - cy * ms;

    const float speed = state_.flying ? (pending_.run ? kFlySpeed * 1.6f : kFlySpeed)
                                      : (pending_.run ? kRunSpeed : kWalkSpeed);
    const float nx = state_.x + vx * speed * dt;
    const float ny = state_.y + vy * speed * dt;

    // Horizontal move confined to the layer policy; slide along the blocked axis.
    if (canStand(nx, ny, state_.z)) {
        state_.x = nx;
        state_.y = ny;
    } else {
        if (canStand(nx, state_.y, state_.z)) state_.x = nx;
        if (canStand(state_.x, ny, state_.z)) state_.y = ny;
    }

    const float ground = scene_->groundZAt(state_.x, state_.y);

    if (state_.flying) {
        state_.on_ground = false;
        state_.vertical_velocity = 0.0f;
        const float top = std::max(ceiling_z_, ground);
        float nz = state_.z + pending_.vertical * kFlySpeed * dt;
        if (pending_.jump) nz += kFlySpeed * dt * 0.5f;
        state_.z = std::clamp(nz, ground, top);
        pending_.jump = false;
        return;
    }

    if (state_.on_ground) {
        if (pending_.jump) {
            state_.vertical_velocity = kJumpSpeed;
            state_.on_ground = false;
        } else {
            state_.z = ground; // follow terrain while walking
            state_.vertical_velocity = 0.0f;
        }
    }
    pending_.jump = false;

    if (!state_.on_ground) {
        state_.vertical_velocity -= kGravity * dt;
        state_.z += state_.vertical_velocity * dt;
        if (state_.z <= ground) {
            state_.z = ground;
            state_.vertical_velocity = 0.0f;
            state_.on_ground = true;
        }
    }
    state_.z = std::max(state_.z, floor_z_);
    ++state_.seq;
}

} // namespace wv