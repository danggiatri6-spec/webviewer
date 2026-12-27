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
| any non-`GET`/`HEAD` request | `405` `{"error":"method_not_allowed","message":"Player mode is read-only"}` |
| `GET /ws/player` | WebSocket upgrade (this document) |
| `GET /favicon.ico` | `204` |
| any other `GET`/`HEAD` | static file from `--web-root`; `..` segments, backslash/NUL, or canonical paths outside the root → `400 {"error":"bad_path"}`; missing files → `404` |

All responses are sent with `Connection: close`; the host binds `127.0.0.1` by default (`--bind` to change).