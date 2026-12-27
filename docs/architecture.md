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
## 10. Interaction layer & five-action Player mode (v1.1)

- `InteractionMap` (`interactions.h/.cpp`) loads the optional sidecar `<pack>.interactions.json` (`--interactions <file>` overrides; explicit missing file is an error, implicit auto-discovery is optional). It validates model ids, numeric types, `eyeHeight` ∈ [0.3, 2.5], seat `range` ≥ 0, seat point inside `pointVisible`, pay presets positive integers ≤ `maxAmount` ∈ [1, 1 000 000]. `defaultsForScene()` makes every model touchable with a generic line when no sidecar exists.
- `SceneRuntime` resolves GLB bounds: parses the GLB JSON chunk, reads `POSITION` accessor min/max, applies node quaternion/scale/position to the 8 corners (ignores parent hierarchy) → `ModelSpec.has_bounds/bounds_min/bounds_max/world_center`. Bounds feed both the `touch`/`pay` AABB tests on the host and are published in `/api/scene`.
- Seat world position = model `worldCenter` + `offset` (region axes).
- `PlayerWorld` adds `sitting/seat_id/eye_height`, `sitAt(...)`, `standUp()` (see protocol doc for exact tick gating). `state` carries `sitting`, `seatId`, `eyeHeight`.
- `Host` adds WS handlers `chat`, `touch`, `sit`, `stand`, `pay`, a bounded in-memory chat ring (60 entries), player name (from sidecar `player.name`, default "访客"), and an in-memory sandbox wallet (`startingBalance`, integer `L$`). Every failure returns a structured reason; unknown message types stay `read_only`.
- Token: `HostOptions.auth_token` (explicit `--token`, or auto-generated when binding non-loopback without one). Enforcement lives in the HTTP router + WS upgrade check (see protocol doc).

## 11. Standalone lightweight web mode (no C++ process)

```
web/scenes/coastal/scene.json   ← tools/export_web_bundle.py (snapshot of /api/session + /api/scene
                                   taken from a real webviewer-host run, plus decoded height grid)
web/src/localhost.js            ← LocalHost: in-browser implementation of webviewer-player/1
web/src/main.js                 ← fetch('/api/session') fails → load ./scenes/coastal/scene.json →
                                   new LocalHost(bundle, handlers); HUD badge "本地 Web 模拟"
```

- `main.js` first tries the hosted REST endpoints (attach token header if present). If they fail (static hosting / no host process) it loads the static bundle, sets `sceneDesc.assetBase = './scenes/coastal/'` (models/terrain/sky loaders use `assetBase || '/assets/'`), and connects a `LocalHost` instance instead of `NetClient`. The rest of the UI (HUD, chat, pay modal, hints, input sampler) is identical, and asset paths stay relative so the bundle works from any sub-path.
- `LocalHost` mirrors the C++ rules: bilinear terrain `groundZAt` from the exported normalized grid (same `[y*gridW+x]` indexing), bounds + single-layer polygon `pointVisible`, PlayerWorld step (walk 3 / run 6 / fly 4 ×1.6, gravity 9.8, jump 5, pitch ±1.45), sit/stand, AABB ray/distance touch tests, chat sanitize + 250 ms rate limit + 60-line log, pay validation with receipts. Wallet balance persists in `localStorage` under `wv_wallet_<sceneId>` (sandbox only; stale/invalid values fall back to `startingBalance`).
- `tools/export_web_bundle.py` copies the assets referenced by the scene (`heightmap`, `splatmap`, equirect image, model GLBs) into the bundle dir preserving pack-relative paths, and decodes the 8-bit PNG heightmap with `zlib` (stdlib only).
- WASM shared core: `LocalHost` accepts an optional `core` (`web/src/wasmcore.js`). When present it is authoritative for terrain (`groundZAt`, `pointVisible`), movement/sit/stand (PlayerWorld), touch resolution and pay validation — the same C++ code as the native host; `LocalHost` only adds chat, the sandbox wallet (localStorage) and protocol envelopes. The pure-JS simulation remains as fallback when the WASM module cannot load (HUD badge distinguishes `本地 Web · WASM 核心` vs `本地 Web · JS 回退`).

## 12. PC → phone streaming boundary

- `--bind 0.0.0.0` exposes REST/WS on the LAN; without `--token` the host mints a random 32-hex token and prints `http://<host>:<port>/?token=<t>`.
- The token is a capability for one host session: anyone with the URL + token can connect as a Player (read-only, sandbox wallet). It is not user authentication; run only on trusted networks or put it behind a TLS reverse proxy.
- Non-GET requests are still `405`; scene mutation message types are still `read_only`; the pay action only changes the in-memory sandbox balance.

## 13. WASM shared core (`web/wasm/wvcore.{js,wasm}`)

- Source: `native/wasm/wasm_api.cpp` (C ABI, `EMSCRIPTEN_KEEPALIVE`) + the unmodified `json.cpp`, `heightmap.cpp`, `scene.cpp`, `player_world.cpp`, `interactions.cpp`, `third_party/inrealm/local_scene_pack.cpp`, `visibility_policy.cpp`. Built by `tools/build_wasm.sh` with `-sUSE_ZLIB=1 -sFORCE_FILESYSTEM=1 -sMODULARIZE=1` (Emscripten `latest`; output ≈ 390 KB wasm + 64 KB glue).
- Export surface: `wv_load(pack, interactions, library)` (reads MEMFS paths), `wv_scene_json`, `wv_interactions_json`, `wv_init_player`, `wv_queue_input`, `wv_clear_input`, `wv_step`, `wv_state_json`, `wv_sit_at`, `wv_stand`, `wv_ground_z`, `wv_point_visible`, `wv_touch(has_entity, entity)`, `wv_pay_check(entity, amount, balance)`. Returned JSON is parsed by `wasmcore.js`; errors come through `wv_last_error()`.
- Boot sequence (standalone): `main.js` loads `scenes/coastal/scene.json` → `createWasmCore(bundle, './scenes/coastal/')` fetches `pack.inrealm` + sidecar, writes them into MEMFS (`/wv/pack.inrealm`, `/wv/interactions.json`), calls `wv_load`, then `wv_init_player(NaN, NaN, 0)` (automatic spawn identical to the native host) → `new LocalHost(bundle, handlers, core)`.
- Per 33 ms tick `LocalHost._step` forwards the pending intent (`wv_queue_input` → `wv_step(dt)`) and mirrors `wv_state_json` into the `state` message. Sit/stand/touch/pay delegate to the core; pay still validates against `InteractionMap::pay_targets_` in C++ while the balance mutation + localStorage persistence stay in JS.
- Verified: standalone headless-browser e2e passes all five actions with HUD badge `本地 Web · WASM 核心`; walk positions (x 3.5, z 23.5 after stand) match the native host run exactly.

## 14. Edge-extension-style module runtime (`module_manager.cpp`, `extensions/`)

- Mandatory SL modules are embedded in the host and locked: `core.scene`, `core.world`, `core.render`, `core.input`, `core.net`, `core.ui`, `core.wallet` (returned by `GET /api/extensions` with `locked: true`; enable/disable/restart on them → `400 core_module_locked`).
- Optional modules are directories under `extensions/<id>/` with `manifest.json` (id, name, version, entry, args, permissions, slModules, autostart; `required: true` is rejected). `ModuleManager::init()` scans, validates id shape, entry confinement inside the extension dir, and duplicate ids; broken manifests stay visible as `state: "invalid"`.
- Each enabled extension runs as its own session/process group (`fork` → `setsid` → `execvp`, no shell) on a reserved loopback port with a random per-instance token passed via `WV_EXT_TOKEN` (plus `WV_EXT_ID/PORT/DIR/VERSION/API`, `WV_EXT_DATA_DIR=<ext-data-dir>/<id>` created 0700, and `extensions/_sdk` prepended to `PYTHONPATH`); stdout/stderr go to `<ext-log-dir>/<id>.log` (0600). Enable waits up to 6 s for `GET /health` → `{"ok":true,"id":...}`.
- Disable sends `SIGTERM` to the process group, waits ≤1.5 s for `waitpid`, escalates to `SIGKILL`, reaps the leader and sweeps any remaining group members; `lastPid` / `lastSignal` / `lastExitCode` are recorded. `Host::tick()` polls `waitpid(WNOHANG)` for unexpected exits → `crashed`. `Host::stop()` terminates every sidecar. `restart` = kill + spawn.
- Host HTTP surface: `GET /api/extensions`, `POST /api/extensions/<id>/{enable,disable,restart}`, and `GET|POST /ext/<id>/<path>` reverse-proxied via `loopbackHttpRequest()` with `X-WV-Ext-Token` injected (POST bodies are forwarded only under `/api/extensions/*` and `/ext/*`; every other mutating request, e.g. `POST /api/scene`, is still `405`). The browser never learns the sidecar port token; `/ext/*` and `/api/extensions` follow the host `--token` rule.
- Front-end `web/src/extensions.js` renders the manager panel (`#extPanel`, HUD button `#btnExtensions`, `G` shortcut): locked core list, extension cards with status/PID/chips/live `summary`, Edge-style switches calling enable/disable; standalone mode explains that sidecars require the C++ host.
- Sidecars are built on a shared SDK (`extensions/_sdk/wv_ext.py`: token auth, `<param>` router, JSON errors, `/health` + `/summary`, `open_sqlite()` with WAL + synchronous=NORMAL + busy_timeout) and follow one package layout `main.py` + `wv_<id>/{model,seed,store,service,api}.py` + `tests/` + `README.md`, persisting a per-extension SQLite DB under `WV_EXT_DATA_DIR` (`inventory.sqlite3`, `social.sqlite3`, `media.sqlite3`, `marketplace.sqlite3`). `inventory` mirrors `LLPermissions`/asset+inventory+folder enums, `social` mirrors `LLRelationship`/`LLIMModel`, `media` mirrors `LLMediaEntry`/parcel music URL with a live playback clock, `marketplace` models listings → orders (paid) → Direct Delivery records into Received Items with a `sandbox`/`live` mode column, and exposes a sandbox write API (POST `/orders`, `/orders/<id>/deliver|cancel`) reachable only through the host proxy `POST /ext/marketplace/*` (`live` returns `400 live_mode_unavailable`).
- Verified by native unit tests (manifest validation + lifecycle against a Python sidecar), Python unit tests (`tests/run_extension_tests.py`, 5 suites / 82 tests, ctest `extensions_unit`), `tests/e2e_extensions.mjs` (77 checks, fresh temp library/log/data dirs per host, includes marketplace → inventory Received Items write-back) and `tests/browser_e2e.py` (panel on/off, marketplace mini shop buy/deliver in host mode, notice in standalone, fresh temp dirs per run), screenshots `docs/screenshots/player-host-extensions*.png` and `player-host-marketplace.png`. Details: `docs/module-extensions.md`.

## 15. Pocket Mode 与移动端渲染质量策略（`web/src/world/quality.js`）

- **定位**：本项目是「按需资产下发 + 端侧渲染」（数据/资产串流），不是视频流云游戏；渲染在手机浏览器里，所以前端按设备能力分档省 GPU，Host 只做协议网关与 CPU 侧资产处理。
- **`detectQuality(env)`**（纯函数、无 DOM 依赖）：桌面 `min(devicePixelRatio, 2)` 维持原行为；手机（`pointer: coarse` 或 `ontouchstart`）DPR 封顶 `1.5`，低端机（`deviceMemory ≤ 4` 或 `hardwareConcurrency ≤ 4`）用 `1.25`；绘图距离手机 `96 m` / 低端 `64 m`（桌面 0 = 不截断），`shadowMap` 1024/2048。`WorldRenderer.init()` 在建好天空后把 `scene.fog.near/far` 与共享 shader uniform 按绘图距离收紧（`far = min(fogFar, drawDistance)`，`near = min(fogNear, far*0.45)`），避免硬切穿帮。`body.dataset.quality` 记录 `desktop|mobile|mobile-low`。
- **`DprController`（DRS）**：按帧计算相机角速度 `hypot(Δyaw, Δpitch) / dt`；`≥ 0.8 rad/s` 进入降分态（`baseDpr × 0.65`，1.5 → 0.975），角速度回落到 `threshold × 0.5` 以下并持续 `500 ms` 才恢复满 DPR（滞回，避免触控惯性尾巴上反复横跳）；仅在比例变化时调用 `renderer.setPixelRatio + setSize`，`body.dataset.dpr` 同步。`DprController` 纯逻辑可直接用 Node 单测（`tests/quality_unit.mjs`）。
- **Pocket Mode（挂机停渲染）**：`H` 键或 HUD `#btnPocket` 进入；`cancelAnimationFrame` 停掉整个渲染循环（`window.__wvDebug.frames()` 冻结），`input` 停发移动意图，WebSocket ping / 聊天 / 扩展侧车（ social IM、media 流）保持；全屏 `#pocketOverlay` 显示「3D 渲染已暂停」，最新聊天消息写入 `#pocketInfo`；点一下遮罩或恢复按钮即 `world.resetClock()` 后重启 rAF（不跳帧）；页面切后台（`visibilitychange` → hidden）自动进入（标注 `自动`），回到前台自动恢复，手动进入的不会被自动退出。
- **验证**：`node tests/quality_unit.mjs`（DRS 触发/保持/滞回恢复/NaN/角度回绕）；`tests/browser_e2e.py` 在 host/standalone 两种模式验证 Pocket Mode 停帧、连接保持、恢复并在手机仿真（390×844 @3x DPR）验证 DPR ≤ 1.5、`drawDistance ∈ {64, 96}`、`body.dataset.quality=mobile-low` 与移动端挂机/恢复。
- **尚未落地（后续）**：真实阴影贴图（当前渲染器尚未启用 shadowMap，参数已预留在质量配置中）、Host 端相机上报协议（250 ms 位姿+FOV）、兴趣/优先级队列与资产转码缓存、#2 语义降噪。

## 16. 多客户端会话 + 跨端无缝接管 + 只读观战（#1 骨架）

- **定位**：对传统 Viewer「关电脑/切后台就掉线、想看只能装客户端」的第一条降维打击。`webviewer-host` 无头常驻（不渲染 GPU），`PlayerWorld` 仍是唯一权威世界；多个浏览器（手机/平板/公司电脑/只读围观链接）只是可随时接入或离开的「显示器」。不依赖真实 SL 登录，登录网关接入后复用同一会话层。
- **会话层（`native/include/webviewer/host.h`, `native/src/host.cpp`）**：每个 WS 连接有 `clientId` 与角色 `controller | standby | spectate`；单写者规则——只有 `controller` 的 `input/chat/touch/sit/stand/pay` 进入权威世界（`standby` → `error.not_controller`，`spectate` → `error.spectator_read_only`），`ping`/`takeover` 单独处理。首个非观战 `hello` 自动成为 `controller`（保持单客户端旧行为）；控制器断开时清空 held input、广播 `session{reason:"controller_offline"}`，不静默提升待机端，下一个新客户端自动成为主控。`?spectate=1`（或 `hello {role:"spectate"}`）强制只读、永不被提升。`takeover` 提升当前连接、降级旧主控、`world_.clearInput()` 并向所有已握手连接广播各自的 `session` 事件（旧端收到「已切换到另一台设备」）。
- **HTTP**：`GET /api/session/info`（控制器 id/在线状态、client 列表、`spectatorCount`）；`POST /api/session/takeover {clientId}`（也可在仅有一个非观战连接时省略 body）是核心 API 中唯一允许的 POST（仍走 `--token` 校验），为后续二维码/扫码接管预留服务端入口；`POST /api/scene` 等仍 `405`。`GET /api/session` 的 `features` 增加 `spectate`、`takeover`。
- **前端（`web/src/main.js`, `web/src/net.js`, `web/src/ui/hud.js`, `web/index.html`, `web/app.css`）**：`hello_ok.session` 决定 `myRole`；`net.js` 分发 `session` 事件；`applySessionRole` 统一切换 UI/输入（非主控立即释放 pointer lock、关闭聊天/付款框、隐藏 prompt/touch dock/crosshair、停发 `input` 采样）。HUD 新增 `#badgeSession`（`只读观战` / `待接管 · 只读`）与顶部 `#sessionBanner`（standby 带 `#btnTakeover` 一键 `takeover`；接管成功后新主控提示 `已接管控制权` 并恢复输入，旧端显示只读横幅）。`?spectate=1` 页面连接 `/ws/player?spectate=1`，只渲染与收包，不发送任何写消息。`window.__wvDebug` 增加 `role()/clientId()/controllerClientId()/state()` 供测试。
- **为什么不是视频流**：Host 只转发 30 Hz 状态帧与事件；每个端在本地 three.js 渲染，所以第二端接管/围观几乎零额外 Host GPU 成本；端侧渲染也让只读链接、Pocket Mode 与接管互不冲突（挂机端仍保持 WS 在线，接管端立即可动）。
- **验证**：`tests/e2e_protocol.mjs` 新增多客户端场景（A 主控、B 待机被 `not_controller` 拒绝、C `?spectate=1` 7 类写消息被 `spectator_read_only` 拒绝且仍收 state、HTTP 对 spectator 409、`/api/session/info`、WS 接管角色互换与旧端通知、HTTP 接管切回、400/404、主控断开 `controller_offline`、新客户端自动主控、全部断开归零）；`tests/browser_e2e.py` 新增 `exercise_multiclient`（双页 standby→点击接管→旧页降级且输入失效、新主控可走、`?spectate=1` 页只读且实时跟帧），截图 `player-host-standby.png`、`player-host-takeover-old.png`、`player-host-spectate.png`。
- **尚未落地**：二维码/配对码生成与扫码 UI（当前靠打开同一 URL / 带 `clientId` 的 POST 接管）、接管后相机位姿与视角继承（当前只继承权威位置/朝向，由客户端本地相机跟随；未做相机姿态上报）、真实公网中继/多主机、SL 登录网关。

## 17. AI 只读副驾扩展 `ai-copilot`（#4 起步，0.1.0）

- **目标**：利用 Host 已经结构化的场景交互点与前端聊天流，先把「副驾」做成**只读、离线、零执行**的侧车插件：总结最近公屏聊天、按当前位置 + `interactions` 推荐最近座位/触碰/付款点（可选意图「想坐下 / 打赏 / 看看」加权排序），让用户自己决定是否操作；确认体验后再评估受控的 `suggest-action` 队列（需用户确认）。不接真实 SL 登录也能先跑通，将来接登录网关后数据来源换成真实会话/聊天流即可。
- **扩展侧车（`extensions/ai-copilot/`，`wv_copilot/{model,store,service,api}.py`，id `ai-copilot`，权限 `copilot.chat.read`/`copilot.scene.read`）**：
  - `wv_ext.py` SDK + 端口/token/SIGTERM 同一套约定；隔离 SQLite `WV_EXT_DATA_DIR/ai-copilot/copilot.sqlite3`（WAL）只存 `meta` 与 append-only 审计表 `analyses(id, kind, created_at, digest, input_count, result_json)`，不存 SL 世界/账号/钱包/库存状态。
  - `POST /copilot/summarize`：请求 `{messages, maxPoints?}`（消息上限 60 条 / 单条 400 字 / 名称 48 字，丢掉非法项）；返回 `participants` 计数、`topics` 中英文关键词、`questions` 问句、`points`/`summary` 文本、`stats`。`POST /copilot/recommend`：请求 `{player:{pos}, interactions:{touchables,seats,payTargets}, intent?, limit?}`，按 3D 距离排序并在命中「坐/触碰/付款」意图时把对应动作排前，每条建议 `{rank, action, actionLabel, entity, label, distance, reason, executed:false, hint}`，顶层 `readOnly:true, executesActions:false`。`GET /capabilities` 明确声明 `writesWorld/writesWallet/writesInventory/executesActions/callsLLM/networkCalls = false`；`GET /copilot/history?limit=` 读审计日志。
  - **POST 只是传上下文做无副作用计算**，不是写接口；路由表没有 `suggest-action`/执行入口（POST 到该路径 → 404，GET 到计算路径 → 405）。当前“AI”是离线确定性规则引擎（无外部模型/网络/密钥），保证隐私与可测试；后续可替换本地模型 provider，接口与只读边界不变。
- **前端（`web/src/main.js`, `web/src/extensions.js`, `web/app.css`）**：`main.js` 保留最近 60 条聊天（`recentChat`）并在创建 `ExtensionsPanel` 时注入 `copilotContext {chat(), player(), interactions()}`；开启 `ai-copilot` 开关后卡片内出现只读副驾区：提示「只读副驾 · 只分析，不执行任何动作」，按钮 `总结最近聊天` / `推荐附近交互` + 可选意图输入框；结果内联显示（聊天摘要参与者/话题/待回应，交互推荐 `1. 坐下 · 观海长椅 · 0.7 m` + 理由 + 「只读建议，不执行」）；失败内联显示 `副驾分析失败：…`。副驾调用只走 `POST /ext/ai-copilot/*`，前端不因此自动发送 `input/chat/touch/sit/pay`。
- **验证**：`extensions/ai-copilot/tests/test_copilot.py`（17 tests：模型裁剪/摘要/话题/问句/意图排序/非法输入/非执行标记、服务只读声明/审计持久化/跨重启、API 路由表只含 GET + 2 计算 POST、无执行路由 404/405、坏 JSON/坏查询 400）；`tests/e2e_extensions.mjs`（93 PASS：宿主代理 enable/health/capabilities/summarize/recommend/history/无执行路由 404/disable 杀进程/token 401→200，共 5 个可选扩展）；`tests/browser_e2e.py`（host 模式卡片：开启 → 摘要含访客 → 意图「想找个座位坐下」推荐观海长椅 0.7 m → 关闭杀 PID；截图 `docs/screenshots/player-host-copilot.png`）。
- **尚未落地**：`suggest-action` 受控队列（需用户逐条确认，只在只读体验验收后开放）、真实聊天/IM 流对接（当前由前端传最近 60 条公屏聊天；社交侧车 IM 尚未汇入）、本地模型 provider、多语言摘要（当前按中英文关键词规则）。
