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

Not yet implemented: terrain LayerData / ObjectUpdate decoding, EventQueueGet,
texture J2K / mesh asset download, region crossing / teleport, and browser
rendering of the real SL scene.
