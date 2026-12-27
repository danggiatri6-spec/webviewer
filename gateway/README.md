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
| POST | `/sl/logout` | `{webSession}` | drops in-memory session |
| GET | `/sl/session/status?webSession=...` | — | non-secret session summary |

Login flow responses (`ok` true/false):

* `online` — returns `agentId`, `displayName`, region coords, a `webSession`
  token; full `session_id / secure_session_id / seed_capability` stay in gateway
  memory only.
* `mfa_challenge` — returns `mfa_hash`; re-POST with `token` (6-digit code,
  whitespace stripped) + `mfa_hash`.
* `tos` / `critical` / `update` — re-POST with `accept_tos` /
  `read_critical` flags, or surface the update requirement.
* `failed` — carries `reason` (`key`, `presence`, `connect`, …).

## Security

* Password/token/mfa_hash are forwarded only to Linden's login endpoint; never
  written to disk, never logged, never returned in responses.
* Full session credentials are kept in this process's memory keyed by an opaque
  `webSession` token.
* Plain HTTP login URLs are rejected except loopback mock servers used in tests.

## Tests

```bash
python3 -m unittest gateway.tests.test_sl_login -v   # 12 tests, mock login.cgi
```

Not yet implemented: Region UDP circuit / CAPS / asset pipeline. Login alone
does not enter a region; it only yields the session credentials needed for the
next stage.
