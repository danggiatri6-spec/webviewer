# Architecture — C++ authority + three.js view

## 1. Goal

Re-implement Second Life / InRealm **Player Mode** (read-only experience of a scene) on a hybrid stack:

| Concern | Owner | Why |
| --- | --- | --- |
| `.inrealm` pack validation & installation | **C++** (`local_scene_pack`, reused verbatim from `sl-hybrid-viewer`) | One validator for Viewer and Web; strict ZIP/JSON checks, path rules, size limits |
| Heightmap decode (PNG → normalized field) | **C++** (`heightmap.cpp`) | zlib is already linked; bounded memory; identical sampling for physics and rendering |
| Layer / footprint visibility policy | **C++** (`visibility_policy`, reused) | Security-relevant: the browser must not be able to talk itself outside the parcel |
| Authoritative player state (position, yaw/pitch, ground, fly) | **C++** (`PlayerWorld`) | Single source of truth; testable headless; same rules for every client |
| Scene description & asset delivery | **C++** (`Host` HTTP) | Exact-match whitelist of installed pack assets; no directory listing |
| Rendering (sky, terrain, water, GLB models) | **three.js** (`web/src/world/*`) | WebGL2 in any browser / embedded WebView |
| Input capture & HUD | **three.js** (`input.js`, `ui/hud.js`) | Keyboard/mouse/pointer-lock/touch; status overlay |
| Editing / creation | **nobody** | Player mode is read-only by construction |

## 2. Process & threading model

- One process, **one thread**. `Host::run()` is a `poll(2)` loop over the listening socket + WebSocket client sockets with a ≤ 50 ms wait bounded by the next tick deadline.
- Tick: `now >= next_tick` → `tick(dt)` → `PlayerWorld::step(dt)` → `broadcastState()` to every handshaken client. `tick_dt = 1/30 s`; `dt` passed to physics is clamped to ≤ 0.1 s so a stalled loop cannot teleport the player.
- HTTP is request/response with `Connection: close` and short socket timeouts (1.5 s read / 2 s write); WebSocket frames go through the same loop. Fragmented text frames are reassembled; binary frames close with 1003.
- Shutdown: `SIGINT`/`SIGTERM` → `Host::requestStop()` flips an atomic flag (async-signal-safe); the loop wakes on its next poll timeout and exits cleanly.
- No locks, no background threads, no global mutable state besides the single `Host` instance.

## 3. Startup sequence (`Host::start` → `main.cpp`)

1. Parse CLI (`--pack`, `--library`, `--web-root`, `--bind`, `--port`, `--spawn`, `--verbose`); resolve `web_root` to a canonical path.
2. `SceneRuntime::loadPack(pack, library)`:
   - calls `local_scene_pack::installPack` which validates the archive (ZIP structure, zip-slip, size caps) and the manifest (`inrealm-scene-pack`, `formatVersion` 1 or 2, scene id/title, terrain/water/environment/models/optional GLB, footprint polygon, layer bounds), then installs the pack under `<library>/<scene_id>/…` (replacing a previous install of the same scene id);
   - decodes `terrain.heightmap` PNG through `decodePngFirstChannel` (≤ 16 MiB, ≤ 2048 px per side, ≤ 4 MP — the `inrealm_asset_limits_policy` caps) into `HeightField` normalized floats (first channel / 255, row-major, PNG row 0 = grid `y = 0`);
   - reads `water.json` / manifest water block into the resolved water parameters;
   - resolves model placements (asset path + position/rotation/scale) and environment fields.
3. `SceneRuntime::buildLayers()` derives the **unified visibility layers**:
   - explicit `min_z` / `max_z` (or per-layer JSON) wins;
   - otherwise measured extents: terrain → `[anchor_z + heightRange.min − skirt, anchor_z + heightRange.max + skirt]`; water → `level ± (|amplitude| + 0.5)`;
   - otherwise `anchor_z ± layer_radius_z` (default 50 m);
   - optional footprint polygon (`footprint_xy`) restricts XY for every layer.
4. `PlayerWorld::init(scene, spawn…)`: spawn must satisfy `pointVisible` at ground height; without `--spawn` the host tries the scene centre, then scans a 48×48 grid for the nearest visible point (fail-closed if none). Layer `maxZ` sets the fly ceiling, `minZ` the floor.
5. Bind `127.0.0.1:<port>` (port 0 = ephemeral; actual port printed on stdout) and serve.

## 4. Coordinate & terrain conventions

- Region-local metres: `x` east, `y` north, `z` up; `yaw = 0` faces **+X**, positive yaw is counter-clockwise (right-hand about +Z); forward `= (cos yaw, sin yaw)`, right `= (sin yaw, −cos yaw)`.
- Terrain grid (same as `sl-hybrid-viewer`'s `inrealm_terrain_renderer.cpp`):
  `x = origin_x + ix * dx`, `y = origin_y + iy * dy`, `z = anchor_z + height_min + norm[iy * width + ix] * (height_max − height_min)`,
  where `dx = size_x / (width − 1)`, `dy = size_y / (height − 1)`, `origin = anchor − size/2`.
- `SceneRuntime::groundZAt(x, y)` bilinearly samples the same grid (clamped to edges) and returns `anchor_z` when the pack has no terrain.
- Camera eye = feet `pos[2]` + `eyeHeight (1.7)`. Look direction from `yaw`/`pitch`, `pitch ∈ [−1.45, 1.45]` rad.

## 5. Front-end pipeline (three.js, `web/`)

- `main.js` boots: fetch `/api/session` and `/api/scene`, construct `World` (`world.js`) with:
  - `sky.js` — v1 equirectangular image packs: sky sphere with rotation/exposure; v2 packs: procedural SL-native-sky fallback (gradient dome + sun direction `SUN_DIR`), weather presets (`clear`/`overcast`/`light-rain`/`heavy-rain`/`snow`) blended by `environment.weather` + `weatherIntensity`, plus hemisphere/directional lights and fog; writes shared uniforms used by water/terrain;
  - `terrain.js` — fetches the heightmap PNG from `/assets/<world.terrain.heightmap>` through `pixels.js` (browser canvas decode → RGBA), builds one indexed Z-up mesh using the same grid formula as the C++ sampler, and colours vertices sand/grass/rock from the splatmap PNG (`/assets/<terrain.splatmap>`) or the same heuristic weights as the native renderer when no splatmap exists. The native viewer's under-skirt geometry is intentionally skipped;
  - `water.js` — a translucent plane with animated normal/vertex displacement using the pack's water parameters (level, size, wave amplitude/frequency, flow direction, shallow/deep colours);
  - `models.js` — loads each model's GLB through `GLTFLoader` from `/assets/<pack path>` and places it at its resolved transform;
  - `world.js` — owns the `PerspectiveCamera`; `setState(msg)` stores the host state as a target and `renderFrame()` exponentially smooths position/yaw/pitch toward it (angle-wrapped) for visual smoothness at any frame rate.
- `input.js` — keyboard (`WASD`/arrows, `Shift` run, `Space` jump/ascend, `F` fly toggle, `C`/`Ctrl` descend), pointer-lock mouse look, and on touch devices a virtual joystick + jump/fly buttons. `sample()` returns the intent payload.
- `main.js` samples input on an independent **33 ms `setInterval`** and sends `input` messages over `net.js` (WebSocket with auto-reconnect and backoff). Rendering may drop to 3 fps on software GL, but intent delivery and host physics keep their cadence.
- `ui/hud.js` — connection badge (C++ Host / reconnecting), fps, x/y/z, ground/flying state, controls hint, error toasts.
- `pixels.js` — `loadImagePixels(url)`: decodes an image served by the host into `{width, height, data(RGBA)}` via a 2D canvas (used for the heightmap and splatmap PNGs).

The browser holds **no authority**: it renders whatever `state` says. If every client disconnects, the host clears held input (the player stays where they were — there is a single persistent `PlayerWorld` per host).

## 6. Security boundary

| Surface | Rule |
| --- | --- |
| Network | Loopback bind `127.0.0.1` by default; `--bind` is explicit opt-in. No TLS (local host only); a future remote/embedded deployment must front it with its own transport |
| Mode | `player` only. `/api/session` and `hello_ok` advertise `readOnly:true`. No Creator/Editor code exists in this repository |
| WebSocket | Must `hello` with `webviewer-player/1` before `input`; only `hello`/`input`/`ping` are recognised, every other type → `error{code:"read_only"}`; invalid JSON → `bad_json`; bad fields → `bad_input`; non-finite numbers rejected; message size cap 1 MiB (`ws::kMaxMessageBytes`, oversize → close 1009) |
| HTTP | Only `GET`/`HEAD`; everything else `405 method_not_allowed`. `/api/*` unknown → 404 |
| Assets | `/assets/<rel>` serves **only** relative paths that exactly match an asset recorded in the validated manifest; no filesystem path is derived from unvalidated input; size-capped at 64 MiB |
| Static files | Path segments with `.`/`..`/`\`/NUL → 400 `bad_path`; resolved path must live under the canonical web root; size-capped |
| Pack validation | Reused `local_scene_pack` validator: ZIP integrity + zip-slip rejection, manifest strict JSON (no trailing data, duplicate keys rejected), asset path rules per format version, GLB/asset bounds, heightmap caps |
| Simulation | Movement is only accepted if `pointVisible(x, y, z)` holds for the candidate position (bounds + some layer's Z range + footprint polygon); blocked moves slide or stop; fly is clamped to `[ground, max layer maxZ]`; spawn outside the policy is refused |

## 7. Testing layers

| Layer | File | What it proves |
| --- | --- | --- |
| Native unit tests | `native/tests/test_main.cpp` (`ctest`) | JSON parser/errors, RFC 6455 accept-key vector + frame codec (masking, 126/127 lengths, control-frame rules), PNG filters 0/1/2, concave visibility polygons, demo pack load & derived layer bounds, corrupt/invalid pack rejection, footprint pack confinement, PlayerWorld walk/run/stop/look/jump/fly-ceiling/ground-clamp, footprint blocking & fail-closed spawn |
| Protocol e2e | `tests/e2e_protocol.mjs` | Spawns the real host binary; checks every HTTP route incl. traversal & 405; WS handshake order, error codes, read-only rejection of 6 creator message types, authoritative movement, stop-on-release, yaw integration, jump/landing, fly ceiling clamp, disconnect clears input |
| Browser e2e | `tests/browser_e2e.py` | Headless Chromium (Playwright, SwiftShader): loads the real front-end from the host, waits for WebGL frame, asserts HUD shows connected + C++ host state, walks/turns with real key events, jumps, toggles fly to the ceiling, checks mobile touch UI, captures `docs/screenshots/*.png`, asserts zero console errors |

## 8. Intended path into the SL Viewer (not done yet)

1. **Embed the view**: load `web/index.html` in CEF / WebView2 inside the viewer (or a companion window), served from an internal scheme or a loopback host started on an ephemeral port.
2. **Replace the loopback hop with a native bridge** (optional): `Host` is already a reusable class (`webviewer_core` static lib); the same JSON messages can be delivered over a CEF message router instead of TCP without touching `PlayerWorld` or the front-end.
3. **Swap the scene source**: today `SceneRuntime` reads a local `.inrealm` pack. The next step is an adapter feeding heightmap/water/models/layers from the live region (the SL host bridge in `sl-hybrid-viewer`: `inrealm_sl_host_bridge.h`) and feeding `PlayerWorld`'s inputs into / from the viewer's own agent controller.
4. **Session / cloud validation**: the `session` block is hard-coded `{mode:"local"}`; a cloud-backed variant needs an HTTP client (`libcurl` was not available on the build machine) and must verify tokens outside the browser.
5. **Hardening for non-loopback**: TLS, origin checks and per-client sessions would be required before listening on any non-loopback interface.

## 9. Known limitations

- Linux x86_64 / g++ only so far; CMake is portable in principle (POSIX sockets + zlib) but Windows/MSVC has not been compiled (would need Winsock/`poll` shims or a small platform layer).
- No audio, no avatars/animations (first-person view only), no inventory/outfit/chat, no SL network protocol, no cloud session validation.
- Rendering is deliberately lightweight (no PBR, shadows, reflections, LODs) — visual parity with the native viewer is not a goal of this prototype.
- Rendering performance on software GL is ~3–5 fps; nothing here has been measured on a GPU-accelerated browser yet.