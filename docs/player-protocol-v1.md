# WebViewer Player Protocol — `webviewer-player/1`

Transport: **WebSocket (RFC 6455) text frames, JSON objects, one message per frame**, endpoint `ws://<bind>:<port>/ws/player`.
Encoding: UTF-8 JSON. Binary frames are rejected with close code `1003`. Fragmented text frames are reassembled (limit `ws::kMaxMessageBytes`), oversized frames close with `1009`, protocol violations with `1002`.

## Roles

- The **C++ host** is the authority: it owns the player position, orientation, ground/ceiling constraints and scene visibility policy.
- The **web client** sends *intents* (`input`) and *renders* the `state` stream it receives. It never writes to the world.

## Message flow

```
client                                   host
  │  {"type":"hello","protocol":"webviewer-player/1"}   │
  ├─────────────────────────────────────────────────────►
  │                                        hello_ok      │  (session, scene, spawn, world, layers, tickRate)
  │◄─────────────────────────────────────────────────────┤
  │                                        state         │  (immediate snapshot, then 30 Hz broadcast)
  │◄─────────────────────────────────────────────────────┤
  │  {"type":"input", ...}                               │  (any time, ~30 Hz from the web sampler)
  ├─────────────────────────────────────────────────────►
  │  {"type":"ping","t":123}                             │
  ├─────────────────────────────────────────────────────►
  │  {"type":"pong","t":123}                             │
  │◄─────────────────────────────────────────────────────┤
```

## Client → Host

### `hello` (required before any other message except `ping`)

```json
{ "type": "hello", "protocol": "webviewer-player/1" }
```

- Wrong/missing `protocol` → `error{code:"bad_protocol"}`, connection stays open, not handshaken.
- On success the host replies `hello_ok` followed immediately by a `state` snapshot and marks the client as handshaken.
- Re-sending `hello` re-sends `hello_ok` (idempotent).

### `input` (requires handshake)

```json
{
  "type": "input",
  "move": [1.0, 0.0],     // [forward, strafe], each -1..1 (clamped), unit-scaled if combined length > 1
  "run": true,            // walk 3 m/s → run 6 m/s; fly 4 m/s → 6.4 m/s
  "look": [0.012, -0.004],// [dyaw, dpitch] radians applied on the next tick; |value| clamped to ±10 rad
  "vertical": 0.0,        // -1..1, fly mode only (1 ascend, -1 descend)
  "jump": true,           // edge-triggered: jump on ground, or ascend at 0.5× in fly mode
  "fly": false            // edge-triggered: toggles fly mode
}
```

- All fields optional except `type`. Missing fields default to zero/false.
- `move` or `look` that are not 2-element numeric arrays, or non-finite numbers → `error{code:"bad_input"}`, input dropped.
- Semantics: each `input` **replaces** the continuous axes (`move`, `strafe`, `run`, `vertical`) and **accumulates** `look` deltas; `jump` and `fly` are latched until the next simulation tick consumes them (edge-triggered).
- Sending `move: [0,0]` releases movement; when no handshaken client remains the host calls `clearInput()` (continuous axes zeroed, latched edges dropped).

### `ping`

```json
{ "type": "ping", "t": 1730000000000 }
```

Host replies `pong` echoing `t` verbatim if present. Allowed before handshake.

### Any other type → read-only rejection

```json
{ "type": "edit", "payload": { } }
```

→ `error{code:"read_only", message:"Player mode is read-only: message type 'edit' is not permitted"}`.
There is **no** create/edit/delete/publish/save path in this host; every unknown type is rejected this way. Missing/empty `type` → `bad_message`.

## Host → Client

### `hello_ok`

```json
{
  "type": "hello_ok",
  "protocol": "webviewer-player/1",
  "serverTimeMs": 4210,
  "tickRate": 30,
  "session": { "mode": "local", "playerMode": "player", "readOnly": true },
  "scene":   { "id": "scene_webviewer_coast", "title": "WebViewer Coastal Demo", "formatVersion": 2 },
  "spawn":   { "x": 0, "y": 0, "z": 23.19, "yaw": 0 },
  "world": {
    "anchor": [0, 0, 0],
    "bounds": { "min": [-128, -128], "max": [128, 128] },
    "eyeHeight": 1.7,
    "ceilingZ": 28.0
  },
  "layers": [
    { "name": "scene", "minZ": -12.0, "maxZ": 28.0, "polygon": [] }
  ]
}
```

- `spawn` is the **current** authoritative player position (the host keeps a single `PlayerWorld`; reconnecting resumes where the player is).
- `layers[].polygon` is a list of `[x,y]` vertices; empty array = no XY restriction beyond `world.bounds`.
- `world.bounds` comes from the footprint polygon if the pack declares one (or the terrain extents otherwise).

### `state` (30 Hz broadcast to all handshaken clients + immediate snapshot after `hello_ok`)

```json
{
  "type": "state",
  "seq": 133,
  "serverTimeMs": 8642,
  "pos": [4.91, 0.0, 23.71],   // feet position, region-local metres
  "yaw": 0.0,                  // radians, 0 = +X, positive = counter-clockwise
  "pitch": 0.0,                // radians, clamped to ±1.45
  "onGround": true,
  "flying": false,
  "eyeHeight": 1.7,
  "groundZ": 23.70             // terrain height under pos (bilinear), or anchor Z without terrain
}
```

`pos[2]` is the **feet** height; the camera eye is `pos[2] + eyeHeight`. `seq` increments once per simulation tick.

### `error`

```json
{ "type": "error", "code": "read_only", "message": "..." }
```

| code | when |
| --- | --- |
| `bad_json` | frame is not valid JSON or not a JSON object |
| `bad_message` | `type` missing or not a non-empty string |
| `bad_protocol` | `hello.protocol` ≠ `webviewer-player/1` |
| `handshake_required` | `input` (or any non-hello/ping message) before a successful `hello` |
| `bad_input` | malformed `input` field types/values |
| `read_only` | any message type other than `hello` / `input` / `ping` |

### `pong`

```json
{ "type": "pong", "t": 1730000000000 }
```

## Simulation model (host-side, `PlayerWorld`)

Constants: `tickRate = 30`, `eyeHeight = 1.7 m`, walk `3 m/s`, run `6 m/s`, fly `4 m/s` (×1.6 with `run`), gravity `9.8 m/s²`, jump impulse `5 m/s` (apex ≈ 1.27 m), `dt` clamped to ≤ 0.1 s.

- Orientation: `yaw = 0` faces **+X**; forward `= (cos yaw, sin yaw)`, right `= (sin yaw, −cos yaw)`.
- Horizontal step: candidate `(nx, ny)` must satisfy `SceneRuntime::pointVisible(nx, ny, z)` = inside XY bounds **and** inside at least one layer (Z range `[minZ, maxZ]` and, if present, footprint polygon). If blocked, tries X-only then Y-only (slide), else stays.
- Grounded: walking snaps `z = groundZAt(x, y)` (bilinear on the PNG heightmap, or anchor Z when the pack has no terrain). Jump leaves ground, gravity integrates until `z ≤ ground`, then lands.
- Flying: toggled by edge `fly`; `z` integrates `vertical × speed × dt` and is clamped to `[ground, ceilingZ]`, where `ceilingZ` is the maximum `maxZ` over all layers. `onGround` is `false` while flying.
- Looking: `yaw` wraps to `(−π, π]`; `pitch` clamps to `±1.45 rad`.

## HTTP surface (read-only companion)

| Method + path | Response |
| --- | --- |
| `GET /api/health` | `200 {"ok":true,"app":"webviewer"}` |
| `GET /api/session` | `200 {app, protocol, mode:"local", playerMode:"player", readOnly:true, scene:{id,title,formatVersion}}` |
| `GET /api/scene` | `200` full scene: `scene`, `world` (anchor/bounds/eyeHeight/ceilingZ/hasTerrain/hasWater), `water`, `environment`, `models`, `layers`, `policy` |
| `GET /assets/<pack path>` | `200` bytes of an asset that exists in the installed pack (exact relative-path match), `404` otherwise (path traversal can never hit the filesystem) |
| `GET /api/session/info` | `200 {ok, multiClient:true, controllerClientId, controllerConnected, clientCount, spectatorCount, clients:[{clientId, role, handshaken, spectate}]}` (token-guarded) |
| `POST /api/session/takeover` | body `{"clientId":"c2"}` (or empty when exactly one non-spectator device is connected) → `200` session info + `takenOverBy`; `409 spectate_cannot_takeover` / `not_ready`, `404 unknown_client`, `400 client_required` / `bad_json` (token-guarded) |
| any non-`GET`/`HEAD` request other than `/api/extensions/*`, `/ext/*`, `/api/session/takeover` | `405` `{"error":"method_not_allowed", ...}` |
| `GET /ws/player` | WebSocket upgrade (this document) |
| `GET /favicon.ico` | `204` |
| any other `GET`/`HEAD` | static file from `--web-root`; `..` segments, backslash/NUL, or canonical paths outside the root → `400 {"error":"bad_path"}`; missing files → `404` |

All responses are sent with `Connection: close`; the host binds `127.0.0.1` by default (`--bind` to change).
## v1.1 additions — five Player-mode actions (walk / chat / touch / sit / pay)

Backwards compatible: protocol string stays `webviewer-player/1`, unknown types are still rejected with `read_only`.

### Client → Host

| type | fields | notes |
|---|---|---|
| `chat` | `text: string` | control chars stripped, trimmed, UTF-8 truncated to 240 bytes, non-empty (`bad_chat`); ≥250 ms between player messages (`chat_too_fast`) |
| `touch` | `entity?: string` | with `entity`: must be a touchable model and eye→AABB distance ≤ `touch.distance` (`out_of_reach` / `not_touchable`); without: ray from eye along yaw/pitch against touchable AABBs within each distance (`nothing_in_reach`) |
| `sit` | `seat?: string` | seat id (or entity id) or nearest seat within `range` (`unknown_seat` / `seat_out_of_range` / `no_seat_in_range` / `sit_failed`) |
| `stand` | — | requires `sitting` (else `stand_result{ok:false,reason:"not_sitting"}`) |
| `pay` | `entity: string, amount: number` | target must be a pay target (`not_payable`); amount integer 1..`maxAmount` (`bad_amount`); balance ≥ amount (`insufficient_funds`); sandbox balance is deducted, receipt `rcpt_000001…` |

### Host → Client

- `hello_ok` additionally carries `player:{name}` and `wallet:{currency, balance}`.
- `chat_log {messages:[chat…]}` is sent right after `hello_ok`/initial `state` (last 60 entries).
- `state` additionally carries `sitting:bool`, `seatId:string`, `eyeHeight:number` (1.7 standing, seat eye height when sitting).
- `chat {channel:"local", from:"player", name, text, timeMs}` for player lines; object replies use `from:"object", entity, name:<label>, text:<say | thank>`. `%amount` in `pay.thank` is replaced.
- `touch_result {ok:true, action:"touch", entity, label, say, distance}` or `{ok:false, action:"touch", reason:"out_of_reach"|"not_touchable"|"nothing_in_reach", entity?, label?, distance?}`. A successful touch also broadcasts the object's `say` line in chat.
- `sit_result {ok:true, seatId, entity, label}` (plus a `state` push); `stand_result {ok:true|false, reason?}` (plus `state` push).
- `pay_result {ok, reason?, message?, currency, balance}`; on success `{ok:true, receiptId, entity, label, amount, currency, balance, timeMs}` plus a `wallet {currency, balance}` broadcast and the target's thank-you chat line. Failures always include `currency` and the unchanged `balance`.
- `error.code` additions: `bad_chat`, `chat_too_fast`, `unknown_seat`, `seat_out_of_range`, `no_seat_in_range`, `sit_failed`; pay failures are returned in `pay_result.ok=false` rather than `error`.

### Sitting semantics (PlayerWorld)

- `sit` requires the seat point to satisfy `pointVisible`; it teleports the player to the seat, clears pending input, sets `sitting=true`, `onGround=false`, `flying=false`, and applies the seat eye height (allowed 0.3–2.5 m).
- While sitting, look/yaw/pitch still work; fly/jump/vertical are ignored; any movement intent (moveForward/moveStrafe/jump) first calls `standUp()` (tries 0.45 m behind the seat yaw, falls back to the seat spot, fail-closed to stay seated) and returns from the tick.
- `stand` / auto-stand returns eye height to 1.7 m.

### Access token (PC → phone streaming)

- Loopback `--bind` (127.*, localhost, ::1) → no token required.
- Non-loopback `--bind` (e.g. `0.0.0.0`) without `--token` → host generates a random 32-hex token and prints `auth token required for API/assets/ws: http://<host>:<port>/?token=<t>`.
- `--token <t>` applies even on loopback.
- When a token is active, `/api/*`, `/assets/*` and `/ws/player` require `X-WebViewer-Token: <t>` or `?token=<t>` (constant-time comparison); missing/wrong → `401 {"error":"unauthorized"}` (WebSocket upgrade refused). Static files (`index.html`, JS, CSS) stay public so the page can read `?token=` from its URL, store it in `sessionStorage`, and attach it to its own requests.

## v1.2 additions — multi-client session, read-only spectator, cross-device takeover (#1)

Same protocol string `webviewer-player/1`; single-client behavior is unchanged (the first normal client still becomes `controller`).

### Roles

- Every WebSocket connection gets a host-generated `clientId` (`c1`, `c2`, …) and exactly one role:
  - `controller` — the only writer. `input`, `chat`, `touch`, `sit`, `stand`, `pay` are accepted only from this connection.
  - `standby` — a second normal browser tab / device connected while a controller exists. Receive-only; may ask to take over (`takeover` message or `POST /api/session/takeover`).
  - `spectate` — read-only observer (`GET /ws/player?spectate=1`, or `hello {role:"spectate"}`). Receives `hello_ok`, `state`, `chat`, `chat_log`, `touch_result`, `wallet`, … but every mutating message and `takeover` is rejected with `error.code = "spectator_read_only"`. Never auto-promoted.
- First non-spectator `hello` while no controller is connected → `controller`. If the controller disconnects, no silent promotion happens: held input is cleared, the remaining standbys receive a `session` event `{reason:"controller_offline"}`, and the next new normal client to say `hello` becomes `controller`.
- Standby writes are rejected with `error.code = "not_controller"` (message explains takeover). `ping` is always allowed.
- `hello_ok.session` additionally carries: `multiClient:true`, `role`, `clientId`, `spectate:bool`, `controllerClientId` (`""` when none), `controllerConnected:bool`.

### Host → Client `session` events

`{type:"session", event:"takeover"|"controller_offline", role, clientId, controllerClientId, controllerConnected, reason, message}` is sent to every handshaken client on role changes (each recipient gets its own `role` / `message`). On takeover the old controller becomes `standby` and receives `message:"已切换到另一台设备 · 本端只读，可点击「接管控制权」切回"`; the new controller gets `role:"controller"`, `message:"已接管控制权"`. Spectators get `role:"spectate"` and a read-only notice.

### Client → Host `takeover` (requires handshake)

- `{"type":"takeover"}` from a `standby` (or the current `controller`, idempotent) promotes that connection to `controller`, demotes the previous controller to `standby`, clears held movement input, and broadcasts `session` events. From `spectate` → `error{code:"spectator_read_only"}`.

### Front-end usage

- Normal URL: first tab is controller. Second tab/device opens the same URL → read-only badge `待接管 · 只读` + top banner + `接管控制权` button; clicking it sends `takeover`. The old device immediately shows the standby banner; pointer lock/input is released and its keyboard/mouse no longer sends `input`.
- Share/observe link: append `?spectate=1` (with `?token=` when the host requires one). The page connects to `/ws/player?…&spectate=1`, shows badge `只读观战` + banner `只读观战模式 · 仅接收画面与聊天，不能移动 / 触碰 / 付款`, hides play prompt / touch dock / crosshair / Pocket button, but still renders live 3D and follows the authoritative avatar state + chat.
