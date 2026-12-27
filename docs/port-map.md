# Port map — what came from `sl-hybrid-viewer`, what is new, what differs

Source of reused code: `danggiatri6-spec/sl-hybrid-viewer`, branch `feat/inrealm-dualmode-outfit-stream`
at commit `aa689188a9` (the InRealm mainline; `phoenix-firestorm` is no longer used as the base).

## 1. Reused as-is (copied into `native/third_party/inrealm/`)

| Module | Files | What it gives the webviewer |
| --- | --- | --- |
| `hybridworld::inrealm::local_pack` | `local_scene_pack.h/.cpp` | Strict `.inrealm` v1/v2 manifest parser + validator, ZIP reader/writer with zip-slip rejection, `installPack` / `findInstalledScene` / `removeInstalledScene`, per-asset size limits (`inrealm_asset_limits_policy` rules: heightmap ≤ 16 MiB, ≤ 2048 px per side, ≤ 4 MP). Pure C++17 + zlib — no viewer/LL dependencies. |
| `hybridworld::inrealm::visibility` | `visibility_policy.h/.cpp` | `Layer{polygon_xy, min_z, max_z}`, `sanitizePolygon` (drops closing duplicate / degenerate points, rejects < 3 vertices), `pointInPolygon` (even-odd ray cast, handles concave polygons), `layerContainsPoint`. Same rules as the native Player mode. |

Only change made on copy: `#include` lines adjusted to same-directory names. No logic edits.

## 2. Re-implemented for this repository (C++, `native/`)

| Area | Native reference (`sl-hybrid-viewer`) | Here |
| --- | --- | --- |
| JSON | Viewer's JSON utilities (LLSD/boost dependents) | `json.{h,cpp}` — small strict parser/dumper (no comments/trailing data/duplicate keys; UTF-8 + `\uXXXX` with surrogate pairs; non-finite numbers rejected) |
| PNG heightmap decode | `inrealm_asset_loader.cpp::decodeHeightmapPng` | `heightmap.{h,cpp}` — own PNG reader (8-bit gray / RGB / gray+alpha / RGBA, non-interlaced, filters 0–4; chunk structure validated, CRCs not verified), same result: first channel / 255, row-major, PNG row 0 = grid y0 |
| Scene runtime | `inrealm_local_scene_pack` consumers + terrain/water parsers | `SceneRuntime` in `scene.{h,cpp}` — calls the reused validator, decodes heightmap, builds layers (explicit min_z/max_z → measured terrain ± skirt & water ± (|amp|+0.5) → anchor ± `layer_radius_z`), bilinear `groundZAt`, `pointVisible`, `/api/scene` JSON |
| Terrain/water parameter rules | `inrealm_terrain_renderer.cpp` mesh conventions; `parseWaterJson` defaults | Same grid formula `x = origin_x + ix*dx`, `y = origin_y + iy*dy`, `z = anchor_z + height_min + norm*span`; water fields follow the Viewer's `water.json` contract (`level`, `size`, `amplitude`, `frequency`, `flow`, shallow/deep colours) |
| Player simulation | Native viewer's agent controller (out of scope for InRealm local Player mode) | `PlayerWorld` — authoritative 30 Hz state: walk 3 / run 6 / fly 4 (×1.6 running) m/s, gravity 9.8, jump 5 m/s, pitch ±1.45 rad, fly clamped to `[ground, max layer maxZ]`, horizontal motion gated by `pointVisible` with axis slide, auto-spawn scan, `clearInput` on last disconnect |
| Transport | — (native path has no network hop) | `ws.{h,cpp}` (RFC 6455 server-side codec, SHA-1/Base64) + `host.{h,cpp}` (single-thread `poll` loop, HTTP/1.1 with `Connection: close`, REST, static files, `/assets` whitelist, WS `/ws/player`), `main.cpp` CLI |

## 3. Re-implemented for the browser (three.js, `web/`)

| Area | Native behaviour | Web behaviour (this repo) |
| --- | --- | --- |
| Terrain mesh | Indexed grid, per-vertex colour from splatmap, optional heuristic sand/grass/rock + **under-skirt skirt geometry** | Same grid formula and vertex colours; **skirt geometry skipped** (no rendered side walls/depth skirt) |
| Water | Native water renderer with pack parameters | Plane at `anchor_z + localWaterLevelMeters` with GPU vertex displacement + flow, shallow/deep blend by depth proxy; no reflections/refraction |
| Sky / lighting | SL-native sky probede/legacy sky (procedural gradient, sun, weather presets) | Procedural gradient dome + sun (`SUN_DIR`), hemisphere + directional light, fog; weather presets blended by `environment.weather`/`weatherIntensity`. v1 packs with an equirect image: sky sphere with rotation/exposure (same parameters) |
| Models | Native GLB mesh loader (materials, transforms) | `GLTFLoader` from `/assets/<pack path>` with resolved position/rotation/scale; no LOD, no shadows, no PBR tuning |
| Camera / input | Native viewer camera & agent controls | First-person camera following host state (smoothed); keyboard + pointer-lock mouse + touch joystick; fixed 1.7 m eye height; no avatar body, no third-person, no collisions with models |
| HUD | Viewer UI | Minimal overlay: connection status, fps, x/y/z, ground/fly, controls hint, toasts |

## 4. Not ported at all (explicitly out of scope for this prototype)

- SL login / region handshake, circuit, caps, UDP messages, object/avatar updates.
- Cloud session validation (libcurl headers were missing on the build host; `/api/session` is always `mode:"local"`).
- Creator / Editor / build tools, rezzing, terraforming, saving, publishing — the webviewer is Player mode only and rejects such messages as `read_only`.
- InRealm Outfit / avatar catalog, inventory, animations, audio/voice, chat, media.
- Firestorm-specific UI and rendering features.
- Embedding inside the SL Viewer (CEF/WebView2) — described as the next step in [architecture.md](architecture.md), not implemented.

## 5. Compatibility notes

- Scene packs: same `.inrealm` v1/v2 accepted by the Viewer's `local_pack` validator; a pack that installs in the Viewer installs here and vice versa (demo pack was generated independently by `tools/make_demo_pack.py` following the v2 manifest rules).
- Coordinate/layer semantics are shared, including yaw=0 → +X and layer Z ranges, so a future native↔web bridge can pass the same values without conversion.
- Rendering is deliberately lighter than the native viewer; visual parity is not a goal of this prototype.
## v1.1 — five-action Player mode & standalone mode

| Upstream (sl-hybrid-viewer / InRealm) | webviewer | Notes |
|---|---|---|
| `inrealm_local_scene_pack` / `inrealm_visibility_policy` | `local_scene_pack.*` / `visibility_policy.*` | reused from the InRealm viewer core |
| Player Mode movement (walk/jump/fly, terrain follow) | `player_world.cpp` | simplified: no avatar collision, no physics objects |
| Player Mode sitting | `PlayerWorld::sitAt/standUp` | seat data from sidecar, seated eye height, auto-stand |
| In-world object interaction | `interactions.cpp` + host `touch`/`pay` | only touch (line/AABB) and sandbox pay; no scripts, no permissions, no real L$ |
| Local chat | host `chat` ring (60) | local channel only; no IM/friends/group chat |
| Avatar / outfit / animation | — | first-person camera only |
| Creator mode / edit / publish | — | rejected with `read_only` |
| Mobile web stream gateway / companion sidecar | `webviewer-host --bind 0.0.0.0` + token, or static bundle + WASM core (`wvcore.wasm`) + `LocalHost` | standalone reuses the same C++ SceneRuntime/PlayerWorld/InteractionMap via Emscripten; JS simulation only as fallback; chat + wallet remain JS |
