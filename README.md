# InRealm WebViewer — Hybrid C++ + three.js Player Mode

An experimental reimplementation of the InRealm **Player Mode** (read-only experience) with a hybrid architecture, scoped to the **five basic Player-mode actions**:

| Action | Desktop | Touch | Behaviour |
|---|---|---|---|
| 行走 Walk | `W A S D` (+ `Shift` run), `Space` jump, mouse look | joystick + drag look + Jump | 30 Hz authoritative state, terrain-following, layer-bounds gate |
| 聊天 Chat | `Enter` → type → `Enter` | 💬 button | local channel, 240-byte UTF-8 limit, 250 ms rate limit, last 60 lines replayed on join |
| 触碰 Touch | `E` or left click (crosshair) | 👆 button | ray/AABB reach check, object replies in chat |
| 坐下 Sit | `X` toggles sit / stand | 🪑 button | seat from `interactions` sidecar, seated eye height, any move/jump stands up |
| 付款 Pay | `P` → preset / amount → confirm | 💰 button | sandbox `L$` wallet (no real money), receipts, thank-you line |

Two interchangeable run modes drive the **same** front-end, HUD and protocol (`webviewer-player/1`):

1. **PC host / streaming mode** — `webviewer-host` (C++) is authoritative; bind loopback for desktop or `0.0.0.0` to stream to a phone on the same network (auto access token).
2. **Standalone lightweight web mode** — no C++ process: any static file server serving `web/` works; the page falls back to `web/scenes/coastal/scene.json` and `LocalHost.js`. Its rules are not re-written in JS: `web/wasm/wvcore.wasm` is the **same C++ core** (`SceneRuntime` + `PlayerWorld` + `InteractionMap`) compiled with Emscripten, loaded in the browser (badge: `本地 Web · WASM 核心`). If WASM is unavailable it degrades to the pure-JS fallback (`本地 Web · JS 回退`).

On top of the locked **core modules** (scene/world/render/input/net/ui/wallet embedded in the host), the host runs an **Edge-extension-style module manager** for optional SL modules (`extensions/<id>/manifest.json` + own process group): toggle on = spawn and health-check, toggle off = SIGTERM/SIGKILL the whole process group. See `docs/module-extensions.md` and the `扩展 n/m` panel (`G` while playing).

### App drawer & dock (mobile-app style shortcuts)

The controller UI has a right-side **应用** tab that slides out an app drawer with 12 modules (`SL 登录`, `聊天`, `挂机模式`, `扩展管理`, `拍照快照`, `坐标显示`, `隐藏界面`, `库存`, `社交`, `市场`, `音乐 / 媒体`, `AI 副驾`). Drag any module from the drawer onto the bottom dock using Pointer Events (mouse or touch): a ghost follows the pointer, the dock highlights the insertion slot with an animated marker, and the shortcut snaps into a uniform row on drop. Shortcuts can be reordered by dragging within the dock, removed by dragging far above/beside it, and the pinned order persists in `localStorage` (`wv_dock_shortcuts_v1`). Defaults are `SL 登录 / 聊天 / 挂机模式 / 扩展管理`; legacy IDs (`#btnSlLogin`, `#btnExtensions`, `#btnPocket`) and live badges survive dock rebuilds. The tab also opens via left swipe; `Esc` or a right swipe on the drawer header closes it. On mobile the dock sits above the joystick/touch buttons and the drawer stops above the dock so both remain usable.

```
┌────────────────────── C++ host process (webviewer-host) ──────────────────────┐
│ SceneRuntime         InteractionMap          PlayerWorld        Host          │
│ ├ LocalScenePack     ├ touchables/seats/pay  ├ walk/run/jump   ├ HTTP /api/* │
│ ├ PNG heightmap      ├ sidecar *.interactions├ sit / stand     │  /assets/*  │
│ ├ layers/visibility  └ sandbox wallet        └ 30 Hz state      └ WS /ws/player│
└──────────────────────────────────────┬────────────────────────────────────────┘
                                       │ HTTP + WS  (or, in standalone mode,
┌──────────────────────────────────────┴────────────────────────────────────────┐
│ three.js front-end (web/)  main.js → NetClient | LocalHost                     │
│ world: sky · terrain · water · models    ui: hud (status/wallet/chat/hint)     │
│ input: keyboard+mouse / touch joystick+buttons → input / chat / touch / sit / pay │
└───────────────────────────────────────────────────────────────────────────────┘
```

The web side can never modify the scene: every creator/editor message (`edit`, `create_entity`, `delete_entity`, `publish`, …) is rejected with `error.code = "read_only"`, and non-GET HTTP requests return `405`.

## Quick start

Requirements: C++17 compiler, CMake ≥ 3.16, zlib (`zlib1g-dev`), and a modern browser. Node 22+ is only needed for the protocol test; Python 3 + Playwright only for the browser test. Emscripten (emsdk) is only needed to rebuild the WASM core (`tools/build_wasm.sh`); the built `web/wasm/wvcore.*` is committed.

```bash
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo
cmake --build build

# Desktop (loopback, no token)
./build/native/webviewer-host --pack demo/coastal-demo.inrealm --web-root web \
    --library /tmp/wv-library --port 8040
# → open http://127.0.0.1:8040/   (extensions/ next to web/ is auto-discovered; --no-extensions to skip)
# → in-game: click 扩展 (or press G) to toggle optional SL modules on/off

# PC → phone streaming on the LAN (auto-generates an access token, prints the URL)
./build/native/webviewer-host --pack demo/coastal-demo.inrealm --web-root web \
    --library /tmp/wv-library --port 8040 --bind 0.0.0.0
# → prints: auth token required ... http://<pc-ip>:8040/?token=<token>
#   open that URL in the phone browser (same Wi-Fi)

# Standalone lightweight web mode (no host process at all)
python3 -m http.server 8080 --directory web
# → open http://127.0.0.1:8080/  (serves the static bundle web/scenes/coastal/)
```

Re-exporting the static bundle after changing the scene pack or interactions:

```bash
python3 tools/export_web_bundle.py --pack demo/coastal-demo.inrealm \
    --host-bin build/native/webviewer-host --out web/scenes/coastal
```

Rebuilding the WASM shared core (needs emsdk on PATH or at `~/emsdk`):

```bash
bash tools/build_wasm.sh            # → web/wasm/wvcore.js + wvcore.wasm (~390 KB)
```

The bundle directory holds `scene.json` (REST snapshot + height grid for the JS fallback), `pack.inrealm` + `*.interactions.json` (inputs for the WASM core), `assets/` and `terrain/`.

### Controls (Player Mode)

- Desktop: `W A S D` walk, `Shift` run, `Space` jump, mouse look (click canvas to lock pointer), `E` / left click touch, `X` sit/stand, `P` pay, `Enter` chat, `G` extension manager, `Esc` close chat/pay/panel. `F` debug fly.
- Touch: left joystick, right-side drag look, buttons 👆 Touch / 🪑 Sit / 💰 Pay / 💬 Chat / Jump.
- Secrets: token comes from `?token=` in the URL, kept in `sessionStorage`, sent as `X-WebViewer-Token` on `fetch` and `?token=` on the WebSocket.

## Repository layout

```
native/
  include/webviewer/{json,heightmap,visibility_policy,local_scene_pack,scene,interactions,player_world,module_manager,host}.h
  src/            scene.cpp · interactions.cpp · player_world.cpp · module_manager.cpp · host.cpp · main.cpp
  tests/test_main.cpp
web/
  index.html app.css
  wasm/           wvcore.js + wvcore.wasm (Emscripten build of the shared C++ core)
  src/            main.js · net.js · localhost.js · wasmcore.js · input.js · extensions.js · sl_login.js
  src/world/      world.js · sky.js · terrain.js · water.js · models.js · pixels.js · quality.js
  src/ui/         hud.js · native_menu.js
  native-menu.json  tree extracted from sl-hybrid-viewer menu_viewer.xml (6 visible top-level / 462 leaves)
  vendor/three/   three r170 (module + GLTFLoader)
  scenes/coastal/ static bundle: scene.json (REST snapshot + height grid) + assets
demo/             coastal-demo.inrealm + coastal-demo.interactions.json
extensions/       Edge-extension-style optional SL modules on a shared SDK (extensions/_sdk/wv_ext.py):
                  inventory · social · media · marketplace (local sandbox demo) · ai-copilot (read-only assistant)
                  each = main.py + wv_<id>/{model,seed,store,service,api}.py + tests/ + README.md, SQLite per extension under WV_EXT_DATA_DIR
tools/            make_demo_pack.py · export_web_bundle.py
tests/            e2e_protocol.mjs · e2e_extensions.mjs · browser_e2e.py · run_extension_tests.py · quality_unit.mjs
docs/             architecture.md · player-protocol-v1.md · port-map.md · sl-module-webification.md · module-extensions.md · sl-login-gateway-notes.md · screenshots/
```

## Interaction map (`*.interactions.json`)

The `.inrealm` manifest schema cannot carry interaction data, so touchables, seats and pay targets live in an optional sidecar next to the pack (`<pack>.interactions.json`, auto-discovered; override with `--interactions <file>`):

```json
{
  "player": { "name": "访客" },
  "wallet": { "currency": "L$", "startingBalance": 1000 },
  "models": {
    "bench":  { "label": "观海长椅", "touch": { "say": "长椅正对着海湾。", "distance": 6 },
                "seat": { "id": "bench_seat", "offset": [0, 0, 0.6], "yaw": -158, "eyeHeight": 0.85, "range": 3.0 } },
    "tip_jar":{ "label": "小费箱", "touch": 6,
                "pay": { "label": "小费箱", "thank": "叮！小费箱收到了你投的 L$%amount，谢谢！", "presets": [5, 10, 25], "maxAmount": 500 } }
  }
}
```

- `touch`: `false` disables, a number sets reach distance, an object sets `{say, distance}`; `say` is spoken by the object in chat after a successful touch.
- `seat`: world seat position = model `worldCenter` + `offset` (region axes, not rotated by the model); `yaw` in degrees; `eyeHeight` ∈ [0.3, 2.5]; `range` = allowed horizontal distance from the player (default 2.5).
- `pay`: `presets` positive integers, `maxAmount` 1..1 000 000, `thank` supports `%amount`.
- Models without an entry default to touchable with a generic line; unknown model ids, out-of-range values or seats outside the layer bounds fail host startup.
- The wallet is a **sandbox** balance: in host mode it lives in host memory (reset on restart); in standalone mode it is persisted in browser `localStorage` (`wv_wallet_<sceneId>`). No real payment, ever.

## Host API in one glance

- `GET /api/session` → `{app, protocol, mode, playerMode:"player", readOnly:true, player:{name}, features:["walk","chat","touch","sit","pay","spectate","takeover"], scene}`; `mode` is `"local"` for the demo pack.
- `GET /api/session/info` → multi-client session state: `controllerClientId`, `controllerConnected`, `clientCount`, `spectatorCount`, `clients:[{clientId, role, handshaken, spectate}]`.
- `POST /api/session/takeover` → `{"clientId":"c2"}` switches the controller role to that connected standby device (token-guarded; the only core POST besides `/api/extensions/*` and `/ext/*`); `409 spectate_cannot_takeover` for read-only spectator connections.
- Multi-client session & spectator: first normal tab/device is `controller`; additional tabs/devices connect as read-only `standby` and can take over (`接管控制权` or `POST /api/session/takeover`); `/?spectate=1` is a permanently read-only observer link (renders live 3D + chat, host rejects every write with `spectator_read_only`).
- `GET /api/scene` → scene metadata, world (anchor, bounds, terrain, layers), water, environment, models (with `worldCenter` + `bounds`), and `interactions` (touchables / seats / payTargets / wallet with live balance).
- `GET /assets/<pack-relative-path>` → pack assets; `GET /<web>` → static front-end.
- `WS /ws/player` → `webviewer-player/1` (see `docs/player-protocol-v1.md`).
- `GET /api/extensions` → locked core modules (`core[].locked=true`) + optional extension inventory (`state`, `pid`, `port`, `lastPid`, `lastSignal`, `lastExitCode`, `lastError`, `slModules`, `permissions`).
- `POST /api/extensions/<id>/enable|disable|restart` → the only mutating core-side endpoints: enable spawns the sidecar process group and waits for `/health`; **disable SIGTERMs/SIGKILLs the whole process group and reaps it**; core ids return `400 core_module_locked`; unknown → `404`.
- `GET|POST /ext/<id>/<path>` → reverse proxy to a running extension (`503 extension_not_running` when off); the host injects the per-extension secret `X-WV-Ext-Token`. `POST /ext/<id>/*` reaches the sidecar's own routes (e.g. marketplace sandbox `POST /orders`, `/orders/<id>/deliver|cancel`, or ai-copilot compute-only `POST /copilot/summarize|recommend` with context in the body); an extension without a POST route answers `405`, and `POST /api/scene` or `POST /api/session` stay `405`.
- AI copilot (read-only, `extensions/ai-copilot`): `GET /ext/ai-copilot/capabilities` declares `readOnly:true`, `writesWorld/writesWallet/writesInventory/executesActions/callsLLM/networkCalls:false`; `POST /copilot/summarize` turns recent chat into participants/topics/open questions; `POST /copilot/recommend` ranks nearby seats/touchables/pay targets by distance with optional `intent` (坐/触碰/付款), every suggestion `executed:false`; `GET /copilot/history`. No action-execution route exists (`POST /copilot/suggest-action` → `404`); POST is context-in compute only, never sent to the host world/wallet/inventory. Enabled from the extensions panel card (`总结最近聊天` / `推荐附近交互`).
- Real Second Life login proxy: `GET /sl-api/health`, `GET /sl-api/sl/session/status?webSession=...`, `GET /sl-api/sl/region/status?webSession=...`, `POST /sl-api/sl/{login,enter,logout}`. The C++ host forwards only this fixed endpoint set to the local Python gateway (`--sl-gateway-port`, default `8789`, loopback `127.0.0.1`), returns `503 sl_gateway_unreachable` when the gateway is not running, and `/sl-api/*` is token-guarded like `/api/*`; only `login/enter/logout` accept POST. Browser UI: HUD **SL 登录** button or native **World → Sign In to InRealm…** opens `web/src/sl_login.js` (username/password/MFA, login → enter region → live region/position/circuit/CAPS/packet status, logout). `webSession` stays in page memory only and is never rendered or put in browser storage.
- Access token: loopback binds need none; non-loopback `--bind` without `--token` auto-generates a random 32-hex token. With a token, `/api/*`, `/assets/*`, `/ext/*`, `/sl-api/*`, `/ws/player` require `X-WebViewer-Token` or `?token=` (constant-time compare, otherwise `401 {"error":"unauthorized"}`); `index.html` stays publicly loadable so the page can read `?token=` from the URL.
- CLI: `--pack <file> [--web-root web] [--library dir] [--bind host] [--port n] [--token t] [--interactions f] [--spawn x,y[,yaw]] [--extensions dir | --no-extensions] [--ext-log-dir dir] [--ext-data-dir dir] [--sl-gateway-port n] [--verbose]`. With `--bind 0.0.0.0` the host also prints a `LAN (phone / same Wi-Fi): http://<ip>:<port>/?token=<t>` line per non-loopback IPv4 interface.

## Tests

```bash
ctest --test-dir build --output-on-failure          # native unit tests (14 cases, 326 checks) + extensions_unit (6 suites, 99 tests)
timeout 90 node tests/e2e_protocol.mjs               # host REST + WS protocol e2e (incl. token case)
timeout 150 node tests/e2e_extensions.mjs            # extension runtime e2e (93 checks: spawn, proxy, kill, autostart, token, marketplace read + sandbox write pipeline, inventory Received Items write-back, ai-copilot read-only summary/recommend + no-execution boundary)
node tests/quality_unit.mjs                          # mobile DPR / DRS / draw-distance policy unit tests
timeout 460 python3 tests/browser_e2e.py --mode both # headless Chromium: five actions + extension panel + Pocket Mode + mobile quality, host & standalone (fresh temp dirs per run)
```

- Native: JSON, RFC6455, PNG filters, visibility policy, pack load, GLB bounds + interactions validation, PlayerWorld walk/jump/fly + sit/stand/auto-stand, ModuleManager manifest validation / core lock / real sidecar spawn→health→kill→respawn→crash→shutdown lifecycle + `WV_EXT_DATA_DIR` injection.
- Extension unit tests (`python3 tests/run_extension_tests.py`, also ctest `extensions_unit`): `_sdk/wv_ext.py` (WAL/NORMAL/busy_timeout, router, errors — 3); `inventory` (SL permissions `LLPermissions::fix`, enums, seed, tree/folders/items/search/worn, Received Items `receive_item` — 22); `social` (LLRelationship rights, groups, IM sessions — 12); `media` (LLMediaEntry fields, playback clock across restarts — 11); `marketplace` (order state machine, Direct Delivery records, sandbox/live schema guards, sandbox wallet + place/deliver/cancel write flow, inventory write-back + fallback + 0.3.x migration — 34); `ai-copilot` (message clamping/limits, empty & real chat summary with participants/topics/questions, maxPoints clamp, distance ranking + intent bias, malformed/empty interactions, `executed:false` on every suggestion, read-only capabilities, SQLite WAL audit + restart persistence, route table only GET + 2 compute POSTs, no execution route, bad JSON/query — 17).
- Protocol e2e: REST fields, hello/welcome payloads, chat (rate-limit/empty/bad type), touch (reach/ray/nothing), sit/stand/unknown seat, pay (bad amount / not payable / insufficient funds / balance chain 1000→990→510→10), token 401/200/WS, and multi-client session (A controller / B standby rejected with `not_controller` / C `?spectate=1` rejected with `spectator_read_only` + HTTP 409 / `/api/session/info` / WS takeover role swap + old-device notice / HTTP takeover back / 400/404 / controller disconnect `controller_offline` + next client auto-controller).
- Extension e2e (`tests/e2e_extensions.mjs`): 7 locked core modules + 5 optional extensions (ai-copilot, inventory, marketplace, media, social); `autostart` social process alive; core disable → 400; enable inventory → PID alive → `/ext` proxy works (query forwarded, direct port rejects missing/wrong token with 401, token never leaked by API); disable → PID dead (ESRCH), proxy 503, `lastPid/lastSignal` recorded; respawn gets a new PID; restart swaps PID; host SIGTERM kills all sidecars; `--token` host protects `/api/extensions`, POST and `/ext/*`; the marketplace sidecar answers `/summary`, filtered `/listings`, `/orders` (paidAt/deliveredAt/paymentRef) and `/deliveries` (Received Items), and its sandbox write API works through `POST /ext/marketplace/orders` (L$5000 wallet → L$180 order delivered → L$4820; `402 insufficient_funds`; `live` → `400 live_mode_unavailable`; cancel delivered → `409`) while `POST /api/scene` stays `405`; ai-copilot proxy: `/capabilities` all-false read-only flags, `/copilot/summarize` returns participants/topics「灯塔」/待回应, `/copilot/recommend` ranks `bench_seat` first for intent 坐下 with `executed:false`, `POST /copilot/suggest-action` → `404`, `/copilot/history` shows 2 analyses in isolated SQLite, disable kills the sidecar, token-mode summarize is 401 without token / 200 readOnly with token.
- Pocket Mode & quality unit (`node tests/quality_unit.mjs`): desktop DPR cap 2; mobile cap 1.5 (low-end 1.25) + draw distance 96/64 m + DRS enabled; `DprController` triggers at ≥ 0.8 rad/s → ×0.65, restores after 500 ms calm with hysteresis, tolerates NaN; `shortestAngle` wrap.
- Browser e2e (`tests/browser_e2e.py`, host 155 checks / standalone 102 checks, 0 fail): in **both** host and standalone modes (standalone asserts the WASM core badge is active): connect, walk, touch, sit/stand, chat, pay (preset L$10 → 990 L$, thank-you line), over-limit rejection + Esc, extension panel (badge `1/5` → toggle inventory ON → card `运行中 · PID n · port` + summary, process alive by `os.kill(pid,0)` → toggle OFF → `已关闭 · 原 PID n 已终止（SIGTERM）`, process gone → badge back to `1/5`; standalone shows the "needs C++ Host" notice; host mode also covers the marketplace mini shop (sandbox demo): buy L$180 → wallet L$4820 → deliver seed order → `已投递 / 库存已同步`, and the ai-copilot card: toggle ON → `总结最近聊天` summary with 访客 → intent `想找个座位坐下` + `推荐附近交互` shows seat suggestion with distance and `不执行` → toggle OFF kills PID), **Pocket Mode** (`H` / `#btnPocket` → overlay, `window.__wvDebug.frames()` freezes, `#badgeNet` stays 已连接, resume button restarts frames within a moment), mobile 390×844 @3x DPR page (touch buttons, DPR capped ≤1.5, draw distance tier 96/64 m, Pocket Mode stops/resumes rendering), host-mode multi-client session (two pages: second joins as standby with `接管控制权` banner → click takeover → new controller walks and old page is demoted to read-only with zero movement; `?spectate=1` third page is read-only spectator, renders live frames mirroring the controller and cannot move), no console errors. Host mode also runs a tiny in-process mock SL gateway behind `webviewer-host --sl-gateway-port <mock>` and checks the real UI path: native **World → Sign In to InRealm…** opens the SL login panel → gateway health via `/sl-api` → wrong credentials show an error and stay logged out → correct login shows account/已登录, clears the password input, keeps 未入区 → **进入区域** shows Halosaur/position/UDP circuit flags/CAPS 10 names and 1.5 s status polling updates packet counters → `webSession` token is not in DOM text or browser storage → close/reopen keeps the gateway session → logout clears UI + gateway session. Native menu reuse is covered too: 6 visible top-level menus (Me/Avatar/Communicate/World/Build/Help), hidden Advanced/Develop/Admin/Deprecated, manifest stats 6/10/462 leaves, Me → Inventory opens/runs the inventory extension, Build stays disabled with Creator-mode reason, Help → About shows the non-Linden disclaimer, World → Snapshot saves PNG, World → Performance toggles Pocket Mode, World → Show → Coordinates toggles HUD position, Me → Hide UI + Alt+H restores HUD without triggering Pocket Mode, Help external links enabled. App drawer/dock coverage runs in both desktop and mobile layouts: open via tab (and left swipe), 12 modules listed, pointer drag creates ghost + dock marker, drop pins and auto-snaps to a uniform row, drag-reorder snaps into slot, outside drop cancels, drag far above removes, order persists after reload, tapping executes the module (coords) and closes the drawer, while keeping dock above touch controls on mobile. Screenshots in `docs/screenshots/`: `player-host*.png`, `player-standalone*.png`, `player-host-pocket.png`, `player-mobile.png`, `player-mobile-pocket.png`, `player-host-standby.png`, `player-host-takeover-old.png`, `player-host-spectate.png`, `player-host-copilot.png`, `player-host-native-menu.png`, `player-host-sl-login.png`, `player-host-app-drawer.png`, `player-host-app-dock.png`, `player-standalone-app-drawer.png`, `player-standalone-app-dock.png`, `player-mobile-app-dock.png`.

## Screenshots

| | |
|---|---|
| `docs/screenshots/player-host.png` | desktop, C++ host, after the five-action script |
| `docs/screenshots/player-host-sit.png` | seated on 观海长椅 (`bench_seat`), seated eye height, sea view |
| `docs/screenshots/player-host-pay.png` | pay modal (presets L$5/10/25, sandbox notice, amount field) |
| `docs/screenshots/player-standalone.png` | standalone static mode (HUD badge "本地 Web 模拟") |
| `docs/screenshots/player-host-extensions.png` | extension manager panel: 7 locked core modules + inventory toggled ON (`运行中 · PID · 摘要`) |
| `docs/screenshots/player-host-extensions-off.png` | inventory toggled OFF: `已关闭 · 原 PID n 已终止（SIGTERM · 退出码 143）` |
| `docs/screenshots/player-standalone-extensions.png` | standalone mode: extensions need the C++ Host, core modules still listed |
| `docs/screenshots/player-host-marketplace.png` | marketplace sandbox demo shop (wallet L$4820, 5 listings, recent orders 已投递/库存已同步) |
| `docs/screenshots/player-host-copilot.png` | ai-copilot read-only card: chat summary + intent 想找个座位坐下 → 观海长椅 0.7 m suggestion (不执行) |
| `docs/screenshots/player-host-pocket.png` | Pocket Mode overlay (3D rendering paused, connection/chat kept alive) |
| `docs/screenshots/player-mobile.png` | 390×844 phone viewport with joystick + Touch/Sit/Pay/Chat/Jump |
| `docs/screenshots/player-mobile-pocket.png` | mobile Pocket Mode overlay |
| `docs/screenshots/player-host-standby.png` | second device connected as read-only standby with `接管控制权` banner |
| `docs/screenshots/player-host-takeover-old.png` | old device after another device took over (`已在另一台设备接管控制权`) |
| `docs/screenshots/player-host-spectate.png` | `?spectate=1` read-only observer link (badge `只读观战`, no prompt/touch/crosshair) |
| `docs/screenshots/player-host-native-menu.png` | native menu bar reused from `sl-hybrid-viewer` XUI (`World` dropdown open) |
| `docs/screenshots/player-host-sl-login.png` | SL login panel after region entry via Host `/sl-api` → gateway (Halosaur, position, circuit, CAPS; mock gateway in e2e) |
| `docs/screenshots/player-host-app-drawer.png` | right-side app drawer: 12 modules grid, pinned checks, bottom shortcut dock |
| `docs/screenshots/player-host-app-dock.png` | desktop host shortcut dock after drag/reorder/auto-snap e2e |
| `docs/screenshots/player-standalone-app-drawer.png` | standalone app drawer layout |
| `docs/screenshots/player-standalone-app-dock.png` | standalone shortcut dock with pinned module and persisted order |
| `docs/screenshots/player-mobile-app-dock.png` | mobile 390×844 dock above joystick/touch buttons after pin/reorder e2e |

## Scope & honest limitations

- Verified on Linux x86_64 only (no MSVC build, no Windows run); browser e2e runs under SwiftShader software GL (≈1–5 fps in headless CI — movement is driven by the 33 ms sampler, not by frame rate).
- Real Second Life login + region entry ARE wired and verified: Python gateway (`login.cgi` flat LLSD + UDP circuit + CAPS), C++ Host `/sl-api/*` reverse proxy, browser SL login panel; verified with a real SL test account through the browser UI entering region `Halosaur` (position, UDP handshake, CAPS 10 names, packet counters, logout). **What is still missing on the real-SL path:** terrain `LayerData` / `ObjectUpdate` decoding into the three.js world, EventQueueGet, texture J2K / mesh download+decode, region crossing/teleport, avatar rendering. So the real SL session currently shows live region/circuit/CAPS status, not yet the 3D SL world; the 3D scene in this repo is still the procedural demo pack. No avatars (first-person camera only), no audio/voice, no Creator mode. The `inventory` / `social` / `media` / `marketplace` extensions are local-data sidecars (SQLite-seeded demo libraries aligned with SL domain models) to exercise the plug-and-play module runtime — they are not wired to a live SL session yet (marketplace read + sandbox write API work end-to-end; `live` orders return `400 live_mode_unavailable`. **The real Second Life Marketplace is a web mall (`marketplace.secondlife.com`), not a client protocol module: when the SL login gateway lands it will simply be opened in a browser/embedded WebView and Linden's backend handles payment + Direct Delivery into `Received Items`; this local marketplace extension is only a frozen sandbox demo / test harness for the extension runtime and inventory write-back.** Each sandbox Direct Delivery writes the new item (same `inventoryItemId`) into the inventory sidecar's `Received Items` inbox folder (WAL SQLite, best-effort with `inventorySynced` / `inventoryError` and retry via `POST /orders/<id>/deliver`), and the marketplace card in the extensions panel ships a small sandbox shop: buy → wallet debit → deliver / cancel).
- The `ai-copilot` extension (v0.1.0) is a local deterministic rules engine (no external LLM, no network, no API keys): it summarizes recent chat and ranks nearby interaction points from the frontend's context, and never sends any action to the host/world/wallet/inventory (`executed:false` on every suggestion; no `suggest-action` route yet). A controlled, user-confirmed `suggest-action` queue can be added later only after the read-only experience is accepted.
- Standalone mode prefers the WASM shared core (`web/wasm/wvcore.wasm`, built from the same C++ sources); chat, the sandbox wallet (`localStorage`) and UI remain JS. `LocalHost.js` still contains a pure-JS simulation used only when WASM cannot load (no WebAssembly / file missing).
- WASM core memory: the `.inrealm` pack is copied into Emscripten MEMFS at startup; large real-world packs will increase download size and startup time (demo pack: 106 KB).
- The `.inrealm` demo pack is procedural (`tools/make_demo_pack.py`), not a captured SL region; arbitrary packs work as long as they follow the v2 `.inrealm` layout and reference PNG/GLB assets.
- PC → phone streaming was verified with token auth on loopback (protocol e2e) and static standalone in headless Chromium, not yet on real multi-device hardware. Multi-client session / spectator / takeover are verified over loopback WS + headless Chromium (two tabs + spectator tab); QR pairing UI and real phone-to-PC LAN takeover are not yet verified end-to-end.
- This is a standalone prototype; wiring it as the "Lite mode" entry inside the InRealm Viewer front-end is not part of this repo.