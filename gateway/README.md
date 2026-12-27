# webviewer SL login gateway

Minimal local gateway that performs the real Second Life `login.cgi` handshake
(LLSD XML) so the browser never talks to Linden directly and never sees full
session credentials.

## Run

```bash
python3 gateway/sl_login_gateway.py --host 127.0.0.1 --port 8789 --grid agni
```

Endpoints:

| Method | Path | Body | Notes |
|---|---|---|---|
| GET | `/health` | — | service info + in-memory session count |
| POST | `/sl/login` | `{username,password,grid?,start?,accept_tos?,read_critical?,token?,mfa_hash?}` | proxies to `https://login.agni.lindenlab.com/cgi-bin/login.cgi` (or Aditi) |
| POST | `/sl/enter` | `{webSession}` | opens the region UDP circuit (UseCircuitCode → RegionHandshake → RegionHandshakeReply → CompleteAgentMovement → AgentMovementComplete), fetches CAPS seed names, returns live region/position/capability summary |
| GET | `/sl/region/status?webSession=...` | — | live circuit status, position, packet counters, recent local chat, CAPS names |
| POST | `/sl/logout` | `{webSession}` | sends LogoutRequest, stops UDP pump, drops in-memory session |
| GET | `/sl/session/status?webSession=...` | — | non-secret session summary (includes `entered` + region name after `/sl/enter`) |
| GET | `/sl/world/snapshot?webSession=...` | — | prioritized SL objects/avatars (`P0..P4`), `TextureEntry` UUID/color, `ExtraParams` mesh UUID, Host 3D AdBlock filtering |
| GET | `/sl/world/terrain?webSession=...&step=4` | — | decoded `LayerData` (`0x4C` Land) 16×16 DCT terrain heightfield downsampled for mobile |
| GET | `/sl/texture?webSession=...&id=<uuid>&tier=P2` | — | `GetTexture` CAPS fetch + J2K→WebP downscaled transcoding (`tex/<uuid>_<dim>.webp` cache) |
| GET | `/sl/mesh?webSession=...&id=<uuid>&tier=P2` | — | `GetMesh2`/`GetMesh` CAPS fetch + LLMesh binary LLSD LOD decoder (`mesh/<uuid>_<tier>.json` cache) |
| POST | `/sl/chat` | `{webSession, message, type?, channel?}` | sends reliable `ChatFromViewer` local/whisper/shout message |
| POST | `/sl/control` | `{webSession, controlFlags?, yaw?, pitch?}` | updates `AgentUpdate` movement flags (10 Hz active / 1 Hz idle) |
| POST | `/sl/touch` | `{webSession, localId}` | sends reliable `ObjectGrab` + `ObjectDeGrab` to trigger LSL touch |
| POST | `/sl/sit` | `{webSession, targetId?, stand?}` | sends reliable `AgentRequestSit` or `AGENT_CONTROL_STAND_UP` |
| POST | `/sl/teleport` | `{webSession, regionHandle, position, lookAt?}` | sends reliable `TeleportLocationRequest` (results arrive on `EventQueueGet`) |

Login flow responses (`ok` true/false):

* `online` — returns `agentId`, `displayName`, region coords, a `webSession`
  token; full `session_id / secure_session_id / seed_capability` stay in gateway
  memory only.
* `mfa_challenge` — returns `mfa_hash`; re-POST with `token` (6-digit code,
  whitespace stripped) + `mfa_hash`.
* `tos` / `critical` / `update` — re-POST with `accept_tos` /
  `read_critical` flags, or surface the update requirement.
* `failed` — carries `reason` (`key`, `presence`, `connect`, …).

## WebViewer Host proxy + browser panel

The browser never calls this gateway directly. The C++ host exposes a
token-guarded `/sl-api/*` reverse proxy (default target `127.0.0.1:8789`,
configurable with `webviewer-host --sl-gateway-port <n>`, `0` disables it):

| Host path | Gateway path | Methods |
|---|---|---|
| `/sl-api/health` | `/health` | GET |
| `/sl-api/sl/login` | `/sl/login` | POST |
| `/sl-api/sl/enter` | `/sl/enter` | POST (host timeout 40 s for UDP + CAPS) |
| `/sl-api/sl/logout` | `/sl/logout` | POST |
| `/sl-api/sl/session/status` | `/sl/session/status` | GET |
| `/sl-api/sl/region/status` | `/sl/region/status` | GET |
| `/sl-api/sl/world/snapshot` | `/sl/world/snapshot` | GET |
| `/sl-api/sl/world/terrain` | `/sl/world/terrain` | GET |
| `/sl-api/sl/texture` | `/sl/texture` | GET (`image/webp`) |
| `/sl-api/sl/mesh` | `/sl/mesh` | GET |
| `/sl-api/sl/chat` | `/sl/chat` | POST |
| `/sl-api/sl/control` | `/sl/control` | POST |
| `/sl-api/sl/touch` | `/sl/touch` | POST |
| `/sl-api/sl/sit` | `/sl/sit` | POST |
| `/sl-api/sl/teleport` | `/sl/teleport` | POST |
| `/sl-api/sl/money/balance` | `/sl/money/balance` | GET |
| `/sl-api/sl/pay/price` | `/sl/pay/price` | GET |
| `/sl-api/sl/pay/prepare` | `/sl/pay/prepare` | POST (issue one-shot confirmToken) |
| `/sl-api/sl/pay` | `/sl/pay` | POST (requires confirmToken) |

Start both on the PC host:

```bash
python3 gateway/sl_login_gateway.py --port 8789
./build/native/webviewer-host --pack demo/coastal-demo.inrealm --web-root web --port 8040
```

Then open the page → HUD **SL 登录** (or native menu **World → Sign In to
InRealm…**) → enter SL username/password → **登录** → **进入区域**. The panel
shows the real region name, position, UDP circuit flags, CAPS count/names and
packet counters (`/sl/region/status` polled every 1.5 s while open). Passwords
are cleared from the input after login; `webSession` remains in page memory
only (never localStorage/sessionStorage/DOM).

## Security

* Password/token/mfa_hash are forwarded only to Linden's login endpoint; never
  written to disk, never logged, never returned in responses.
* Full session credentials are kept in this process's memory keyed by an opaque
  `webSession` token.
* Plain HTTP login URLs are rejected except loopback mock servers used in tests.

### Region entry + CAPS

* UDP packet header: 1-byte flags, **big-endian** U32 sequence, 1-byte offset;
  low-frequency message ids are big-endian U16 (`0xFFFF`, U16).
* **Template message fields are little-endian** (U16/U32/U64/F32 and
  Variable-2 length prefixes); UUIDs are raw 16 bytes. ACK-tail packet ids are
  big-endian U32. This matches viewer `htolememcpy` in `llmessage/message.h`
  and is the single most common reason a hand-rolled client gets no
  `RegionHandshake`.
* ACKs piggyback on the next outgoing packet; a standalone `PacketAck` is sent
  after 250 ms if nothing else is sent. `StartPingCheck` is answered with
  `CompletePingCheck`; `AgentUpdate` is sent at 1 Hz.
* `Seed capability` POSTs an LLSD array of capability names and returns
  `{name: url}`. Only capability *names* are exposed by the gateway; URLs carry
  per-session secrets and stay in memory.
* `/sl/enter` requires RegionHandshake + AgentMovementComplete + at least one
  CAPS lookup, so HTTP 200 means the avatar is actually in a region (not just
  authenticated).

## Tests

```bash
python3 -m unittest gateway.tests.test_sl_login gateway.tests.test_sl_region   gateway.tests.test_sl_caps gateway.tests.test_sl_region_gateway -v
```

Stage 3–5 implemented:
- Stage 3: `LayerData` terrain decoding, `ObjectUpdate`/`Compressed`/`ImprovedTerse`/`CoarseLocation`/`KillObject` decoding, Host 3D AdBlock, `EventQueueGet` long-poll, `GetTexture` (J2K→WebP) and `GetMesh2` (LLMesh LOD) caching pipelines, live `ChatFromViewer`/`AgentUpdate`/`ObjectGrab`/`AgentRequestSit`/`TeleportLocationRequest`, and three.js live SL world overlay rendering.
- Stage 4: Linkset child-prim world transform resolution, automatic post-`TeleportFinish`/`CrossedRegion` simulator handoff, mobile 2s stationary Cubemap backdrop freeze, 8.5% NDC magnetic crosshair + haptic feedback, and Immersive First-Person with anti-motion-sickness controls.
- Stage 5: Real SL economy & safe Pay flow — `MoneyBalanceRequest`/`MoneyBalanceReply` (live L$ balance), `RequestPayPrice`/`PayPriceReply` (object preset buttons & custom box flag), and `MoneyTransferRequest` protected by a server-side two-step one-shot `confirmToken` gate and per-transaction safety cap.
