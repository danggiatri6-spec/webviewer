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
# → open http://127.0.0.1:8040/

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

- Desktop: `W A S D` walk, `Shift` run, `Space` jump, mouse look (click canvas to lock pointer), `E` / left click touch, `X` sit/stand, `P` pay, `Enter` chat, `Esc` close chat/pay. `F` debug fly.
- Touch: left joystick, right-side drag look, buttons 👆 Touch / 🪑 Sit / 💰 Pay / 💬 Chat / Jump.
- Secrets: token comes from `?token=` in the URL, kept in `sessionStorage`, sent as `X-WebViewer-Token` on `fetch` and `?token=` on the WebSocket.

## Repository layout

```
native/
  include/webviewer/{json,heightmap,visibility_policy,local_scene_pack,scene,interactions,player_world,host}.h
  src/            scene.cpp · interactions.cpp · player_world.cpp · host.cpp · main.cpp
  tests/test_main.cpp
web/
  index.html app.css
  wasm/           wvcore.js + wvcore.wasm (Emscripten build of the shared C++ core)
  src/            main.js · net.js · localhost.js · wasmcore.js · input.js
  src/world/      world.js · sky.js · terrain.js · water.js · models.js · pixels.js
  src/ui/hud.js
  vendor/three/   three r170 (module + GLTFLoader)
  scenes/coastal/ static bundle: scene.json (REST snapshot + height grid) + assets
demo/             coastal-demo.inrealm + coastal-demo.interactions.json
tools/            make_demo_pack.py · export_web_bundle.py
tests/            e2e_protocol.mjs · browser_e2e.py
docs/             architecture.md · player-protocol-v1.md · port-map.md · sl-module-webification.md · sl-login-gateway-notes.md · screenshots/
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

- `GET /api/session` → `{app, protocol, mode, playerMode:"player", readOnly:true, player:{name}, features:["walk","chat","touch","sit","pay"], scene}`; `mode` is `"local"` for the demo pack.
- `GET /api/scene` → scene metadata, world (anchor, bounds, terrain, layers), water, environment, models (with `worldCenter` + `bounds`), and `interactions` (touchables / seats / payTargets / wallet with live balance).
- `GET /assets/<pack-relative-path>` → pack assets; `GET /<web>` → static front-end.
- `WS /ws/player` → `webviewer-player/1` (see `docs/player-protocol-v1.md`).
- Access token: loopback binds need none; non-loopback `--bind` without `--token` auto-generates a random 32-hex token. With a token, `/api/*`, `/assets/*`, `/ws/player` require `X-WebViewer-Token` or `?token=` (constant-time compare, otherwise `401 {"error":"unauthorized"}`); `index.html` stays publicly loadable so the page can read `?token=` from the URL.
- CLI: `--pack <file> [--web-root web] [--library dir] [--bind host] [--port n] [--token t] [--interactions f] [--spawn x,y[,yaw]] [--verbose]`. With `--bind 0.0.0.0` the host also prints a `LAN (phone / same Wi-Fi): http://<ip>:<port>/?token=<t>` line per non-loopback IPv4 interface.

## Tests

```bash
ctest --test-dir build --output-on-failure          # native unit tests (12 cases, 253 checks)
timeout 90 node tests/e2e_protocol.mjs               # host REST + WS protocol e2e (incl. token case)
timeout 420 python3 tests/browser_e2e.py --mode both # headless Chromium: five actions + mobile, host & standalone
```

- Native: JSON, RFC6455, PNG filters, visibility policy, pack load, GLB bounds + interactions validation, PlayerWorld walk/jump/fly + sit/stand/auto-stand.
- Protocol e2e: REST fields, hello/welcome payloads, chat (rate-limit/empty/bad type), touch (reach/ray/nothing), sit/stand/unknown seat, pay (bad amount / not payable / insufficient funds / balance chain 1000→990→510→10), token 401/200/WS.
- Browser e2e (`tests/browser_e2e.py`): in **both** host and standalone modes (standalone asserts the WASM core badge is active): connect, walk, touch, sit/stand, chat, pay (preset L$10 → 990 L$, thank-you line), over-limit rejection + Esc, mobile layout with the five action buttons. Screenshots in `docs/screenshots/`: `player-host*.png`, `player-standalone*.png`, `player-mobile.png`.

## Screenshots

| | |
|---|---|
| `docs/screenshots/player-host.png` | desktop, C++ host, after the five-action script |
| `docs/screenshots/player-host-sit.png` | seated on 观海长椅 (`bench_seat`), seated eye height, sea view |
| `docs/screenshots/player-host-pay.png` | pay modal (presets L$5/10/25, sandbox notice, amount field) |
| `docs/screenshots/player-standalone.png` | standalone static mode (HUD badge "本地 Web 模拟") |
| `docs/screenshots/player-mobile.png` | 390×844 phone viewport with joystick + Touch/Sit/Pay/Chat/Jump |

## Scope & honest limitations

- Verified on Linux x86_64 only (no MSVC build, no Windows run); browser e2e runs under SwiftShader software GL (≈1–5 fps in headless CI — movement is driven by the 33 ms sampler, not by frame rate).
- No Second Life login, no real region connection, no avatars (first-person camera only), no audio/voice, no inventory, no Creator mode.
- Standalone mode prefers the WASM shared core (`web/wasm/wvcore.wasm`, built from the same C++ sources); chat, the sandbox wallet (`localStorage`) and UI remain JS. `LocalHost.js` still contains a pure-JS simulation used only when WASM cannot load (no WebAssembly / file missing).
- WASM core memory: the `.inrealm` pack is copied into Emscripten MEMFS at startup; large real-world packs will increase download size and startup time (demo pack: 106 KB).
- The `.inrealm` demo pack is procedural (`tools/make_demo_pack.py`), not a captured SL region; arbitrary packs work as long as they follow the v2 `.inrealm` layout and reference PNG/GLB assets.
- PC → phone streaming was verified with token auth on loopback (protocol e2e) and static standalone in headless Chromium, not yet on real multi-device hardware.
- This is a standalone prototype; wiring it as the "Lite mode" entry inside the InRealm Viewer front-end is not part of this repo.