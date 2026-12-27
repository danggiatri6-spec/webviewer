# SL 登录与区域连接接口清单（Web 会话网关调研）

> 来源：本地 `sl-hybrid-viewer`（Linden 官方 viewer 基底 @ `aa689188a9`）源码阅读：
> `indra/viewer_components/login/lllogin.cpp`、`indra/newview/lllogininstance.cpp`、
> `indra/newview/llstartup.cpp`（~L3887-4100）、`indra/newview/llviewernetwork.cpp`、
> `indra/newview/llsecapi.cpp`。
> 本文是源码级接口梳理，未用真实 SL 账号对登录服务做在线验证。

## 0. 结论

- SL 登录是「LLSD/XML-RPC 风格 POST → 拿种子 capability + 区域地址 → UDP circuit → CAPS HTTP」四段式，浏览器无法直接完成（无 CORS、UDP 不存在、凭证不能交给页面）。
- 要支持“Web 端输入 SL 账号登录”，必须有一个后端 **SL 会话网关（BFF）**：代用户登录、在内存保存会话、在服务端保持 UDP 区域连接，再通过 WebSocket 把状态喂给浏览器。
- 不登录 SL 的纯静态 WASM 模式（`.inrealm` 场景包）与这条线相互独立。

## 1. 登录端点（LLGridManager / llviewernetwork.cpp）

| 网格 | 登录 URI |
|---|---|
| Main (Agni) | `https://login.agni.lindenlab.com/cgi-bin/login.cgi` |
| Beta (Aditi) | `https://login.aditi.lindenlab.com/cgi-bin/login.cgi` |

## 2. 登录请求（LLLoginInstance 构造，lllogininstance.cpp L180-310）

结构：`{ method: "login_to_simulator", params: {...}, options: [...], http_params: {...} }`，LLSD 编码 POST 到登录 URI。

**params 字段**

| 字段 | 说明 |
|---|---|
| `username` + `passwd` | 账号型凭证（`account` 类型） |
| `first` + `last` + `passwd` | 旧式 agent 凭证（`$1$` 前缀 secret） |
| `start` | 起始位置字符串（由 `construct_start_string()` 生成，含区域/坐标） |
| `version` / `channel` | viewer 版本与渠道（服务端会校验/提示更新） |
| `platform` / `platform_version` / `platform_string` / `address_size` | 平台信息 |
| `mac` / `id0` / `host_id` | 设备指纹类参数（哈希后的唯一 ID、序列号、HostID） |
| `last_exec_event` / `last_exec_duration` / `last_exec_session_id` | 上次会话状态 |
| `agree_to_tos` / `read_critical` | 初始为 `false`，TOS/公告弹窗确认后重发为 `true` |
| `extended_errors` | `true`：返回 `message_id` / `message_args` |
| `token` | 初始为 `""`；MFA 挑战后填入一次性验证码 |
| `mfa_hash` | 记住设备时的 MFA 哈希（来自上次响应 `mfa_hash`） |

**options**（请求的可选数据，节选）：`inventory-skel`、`initial-outfit`、`gestures`、`display_names`、`event_categories`、`event_notifications`、`classified_categories`、`adult_compliant`、`buddy-list`、`newuser-config`、`ui-config`、`advanced-mode`、`max-agent-groups`、`map-server-url`、`voice-config`、`tutorial_setting`、`login-flags`、`global-textures`。

**http_params**：`timeout`、`retries`、`DNSCacheTimeout`。

**重定向**：响应 `responses.next_url` / `responses.next_method` 时，LLLogin 会向新地址重发请求（循环），直到 `status == "Complete"`（lllogin.cpp L200-260）。

## 3. 登录响应

**成功**：`responses.login == "true"`，字段（llstartup.cpp 解析）：

| 字段 | 用途 |
|---|---|
| `agent_id` / `session_id` / `secure_session_id` | 代理身份与会话 |
| `circuit_code` | UDP 电路编号 |
| `sim_ip` / `sim_port` | 目标区域模拟器地址（UDP） |
| `region_x` / `region_y` | 区域网格坐标 |
| `look_at` / `start_location` / `agent_region_access` | 初始视角与权限 |
| `seed_capability` | CAPS 种子 URL（后续 HTTP capability 的入口） |
| `display_name` | 显示名 |
| `home` | 家位置信息 |
| `inventory-root[].folder_id` | 库存根目录 |
| `buddy-list[]` | 好友列表（`buddy_id` / `buddy_rights_has` / `buddy_rights_given`） |

**失败**：`responses.login == "false"`，`reason` 取值（lllogininstance.cpp `handleLoginFailure`）：
`tos`（需同意服务条款）、`critical`（关键公告）、`update`（强制更新）、`mfa_challenge`（要求 MFA 验证码）、`key` / `presence` / `connect` 等。
MFA 流程：收到 `mfa_challenge` → 把响应里的 `mfa_hash` 写入下次请求 → 弹窗输入 6 位验证码（去空白）→ `params.token = 验证码` 重发登录。

## 4. 登录之后（区域连接）

1. **UDP 电路**：用 `sim_ip:sim_port` + `circuit_code` 连接区域模拟器；发送 `CompleteAgentMovement`，处理 `RegionHandshake` → 回 `RegionHandshakeReply`，然后持续 `AgentUpdate`，接收对象/地形更新（`ObjectUpdate`、`LayerData` 等）。实现位于 `llmessage`（LLSD message builder/reader、circuit）与 `newview` 的 `llviewerregion` / `llworld`。
2. **CAPS**：向 `seed_capability` POST LLSD，拿到一组 capability URL（事件队列 `EventQueueGet`、`GetTexture`、`GetMesh`、`ViewerInfo` 等），后续资产与事件都走这些 HTTP 端点。
3. 资产：纹理（JPEG2000）、网格（LLMesh/GLTF）通过 capability / HTTP 下载并解码。

## 5. Web 会话网关建议结构（路线 B）

```
浏览器（手机 Web）
  │  HTTPS 表单：SL 账号/密码/MFA（仅登录瞬间，不落库、不写日志）
  ▼
SL 会话网关（BFF，Node/Python/Go 任一）
  ├─ 登录代理：按 §2 组请求 → POST login.cgi → 处理 redirect / TOS / mfa_challenge / update
  ├─ 会话存储：内存保存 agent_id/session_id/seed_capability/circuit_code（+ 自有 HttpOnly cookie）
  ├─ 区域客户端：复用 C++ llmessage 的 UDP/circuit 代码（原生进程或 WASM-in-Node），
  │              用 sim_ip/sim_port/circuit_code 建电路、跑 AgentUpdate、维护区域状态
  └─ Caps/资产：llcorehttp 或等价 HTTP 客户端访问 seed_capability 与资产 CDN
  │  WebSocket（自有协议：认证 → 状态流 / 输入 / 聊天 / 交互）
  ▼
webviewer 前端（现有 three.js 渲染 + WASM PlayerWorld 交互规则）
```

**需要从 viewer 搬的模块（最小集）**：`indra/viewer_components/login`（请求构造与重定向循环）、`lllogininstance`（params/options/MFA/TOS 状态机）、`llmessage`（LLSD 消息、circuit、区域消息）、`llcorehttp`（CAPS）、`llimage`/`llimagej2coj`（或服务端转码）。

**浏览器为什么不能直连**：登录端点无 CORS 头（浏览器 fetch 会被拦）；SL 密码不能交给页面 JS；区域流量是 UDP，浏览器无 raw socket；capability/资产下载同样受跨域限制。

## 6. 合规与安全注意点

- SL Third Party Viewer Policy：第三方 viewer/客户端登录 SL 只能把用户提供的 SL 凭证直接提交给 Linden 登录服务，不得转手第三方；自建 Web 登录页需保持“只代传 SL 凭证”的形态并保留 LGPL-2.1 声明。
- 后端绝不存储 SL 密码；日志里不打印 `passwd` / `token` / `mfa_hash`（viewer 自己也是 `hidePasswd` 后再打日志）。
- 必须支持 TOS / critical / update 三类登录失败的重试分支，否则 SL 侧更新公告会导致全部登录失败。
- MFA 支持是硬要求（`mfa_challenge` → `token` 重发）。

## 7. 尚未验证 / 下一步

- 未用真实 SL 账号实测登录端点（无凭证）；建议先做一个命令行小工具验证：`login_to_simulator` 请求格式 → 响应字段 → `mfa_challenge` / `tos` 分支。
- 区域 UDP 在服务端跑通需要把 `llmessage` + 最小 `llviewerregion` 状态机抽出做独立进程（或 WASM-in-Node），这是路线 B 工程量的主要部分。
- 短期仍建议走路线 A：PC/云主机上的原生 `sl-hybrid-viewer` 完成 SL 登录，Web 只连它的串流主机（已有 `--bind 0.0.0.0` + token）。
## 8. 已落地（阶段 1）：`gateway/` 登录代理

- `gateway/llsd.py`：LLSD XML 编解码（stdlib）。
- `gateway/sl_login.py`：按 `constructAuthParams` 组 `login_to_simulator` LLSD 请求，支持重定向跟随、`tos` / `critical` / `update` / `mfa_challenge` / `key` 等分支，凭证不写日志。
- `gateway/sl_login_gateway.py`：本地 HTTP 登录网关（`/health`、`/sl/login`、`/sl/logout`、`/sl/session/status`）；完整会话凭证仅存内存，浏览器只拿到 `webSession` 与公开字段。
- `gateway/tests/test_sl_login.py`：12 个 mock 登录服务测试（成功、MFA 重试、TOS→critical 重试、重定向、密码错误、无效响应、参数校验、日志脱敏），全部通过。
- 尚未用真实 SL 账号在线验证；尚未实现 Region UDP circuit / CAPS / 资产管线。登录成功只代表拿到会话凭证，还不能进入区域画面。

## 9. 真实登录验证（2026-12-27）

- 已用测试小号直连 `https://login.agni.lindenlab.com/cgi-bin/login.cgi` 登录成功：`status=online`，返回 `agent_id`、`seed_capability`、`circuit_code`、`sim_ip/sim_port`、`region_x/region_y`、`start_location`。
- 实测协议修正：当前 `login.cgi` 接受 `Content-Type: application/llsd+xml` 的**扁平参数 LLSD**（`first/last/passwd/.../options` 直接作为 `<llsd><map>`），XML-RPC `methodCall` 包装会返回 HTTP 400。
- 凭证格式对齐 `LLPanelLogin::getFields` / `LLCredential::getLoginParams`：单段用户名按旧式 agent 处理（`first=<username>`、`last=Resident`），`passwd="$1$"+md5(password)`。
- 本次登录成功仅表示会话凭证获取成功；尚未建立 Region UDP 电路/CAPS，未进入区域画面。进程退出后会话凭证随内存丢弃，未写盘、未打印日志。

## 10. 阶段 2 已落地：Region UDP 电路 + CAPS + 真实入区验证（2026-12-27）

新增模块：

- `gateway/sl_region.py`：最小 SL UDP 区域客户端。实现 6 字节包头、Zerocode 编解码、ACK 捎带（250ms 超时单独 PacketAck）、UseCircuitCode → RegionHandshake → RegionHandshakeReply → CompleteAgentMovement → AgentMovementComplete → AgentUpdate 1 Hz / StartPingCheck→CompletePingCheck / LogoutRequest；`ObjectUpdate` / `ImprovedTerseObjectUpdate` / `CoarseLocationUpdate` / `KillObject` / `ChatFromSimulator` 先上报事件（对象完整解码留到下一阶段）。
- `gateway/sl_caps.py`：向 `seed_capability` POST LLSD 能力名数组，返回 `{name: url}`；对外只暴露能力名，不暴露带会话密值的 URL。
- `gateway/sl_region_session.py`：RegionSession 管理握手、后台 UDP pump、1 Hz AgentUpdate、CAPS 拉取、最近 50 条本地聊天与事件计数；`/sl/enter` 同步等待握手完成后返回 region/position/capabilities。
- `gateway/sl_login_gateway.py`：新增 `POST /sl/enter`、`GET /sl/region/status`；`logout` 先停 UDP 电路再删会话；`/sl/session/status` 增加 `entered` 与真实区域名。
- 测试：`test_sl_region.py` 6 个、`test_sl_caps.py` 4 个、`test_sl_region_gateway.py` 2 个；网关合计 24 个 unittest 全过。

**协议关键修正**：SL UDP 包头 `seq` 与 ACK 尾包号是大端；**消息模板字段（U16/U32/U64/F32、Variable-2 长度）是小端**（viewer `htolememcpy`），UUID 16 字节原样。此前全部按大端打包导致模拟器静默丢包（表现为 UseCircuitCode 无 ACK）。

**真实账号实测（fashiona / agni，2026-12-27）**：

- `POST /sl/login` → 200 `online`
- `POST /sl/enter` → 200，耗时约 2.8 s，`connected=true`，区域 `Halosaur`，`region_id=ef342838-f1c1-4a45-896d-7fe26f288354`，位置约 `(116.19, 201.50, 53.05)`，`channelVersion=Second Life Server 2026-11-24.45447161591`
- CAPS 拉到 10 个：`AgentState, AvatarRenderInfo, EventQueueGet, FetchInventoryDescendents2, FetchLibDescendents2, GetDisplayNames, GetMesh, GetMesh2, GetTexture, SimulatorFeatures`
- 持续收到 `ObjectUpdate` 等区域消息（约 5s 内 in 218 / out 15，ACK 捎带后出包降至 ~3/s）；`/sl/logout` 收到 `LogoutReply` 后清理会话。
- 响应与日志脱敏检查：无 `session_id` / `secure_session_id` / `seed_capability` / CAPS URL / 密码 / `webSession` 泄露。

**下一步（阶段 3）**：解析 `LayerData` 地形与 `ObjectUpdate` / `ImprovedTerseObjectUpdate` 到结构化世界，接 `EventQueueGet` 与 GetTexture/GetMesh，把区域数据喂给 three.js 手机端渲染，并接入 WebViewer Host 的登录/入区入口。


## 11. 阶段 2.5：C++ Host `/sl-api` 代理 + 浏览器登录面板 + 真实浏览器实测（2026-12-27）

- `native/include/webviewer/host.h` 新增 `HostOptions::sl_gateway_port`（默认 `8789`，CLI `--sl-gateway-port`，`0` 关闭）。
- `native/src/host.cpp` 新增 `proxySlGateway`：只允许固定表面 `GET /health|/sl/session/status|/sl/region/status` 与 `POST /sl/login|/sl/enter|/sl/logout`；转发到 `127.0.0.1:<sl_gateway_port>`；`/sl-api/*` 与 `/api/*` 一样受 Host token 保护；`/sl/enter` 超时 40s、`/sl/login` 25s、其余 5s；网关未启动返回 `503 {"error":"sl_gateway_unreachable"}`。
- `web/src/sl_login.js`：HUD「SL 登录」/ 原生菜单 `World → Sign In to InRealm…` 打开登录面板；支持用户名/密码、MFA 6 位码与 `mfa_hash`、`accept_tos/read_critical`；登录后密码输入框清空；`webSession` 仅存 JS 内存；面板展示状态、账号、区域名/坐标/位置、UDP circuit 标志、CAPS 数量/名称、数据包计数（每 1.5s 轮询 `/sl-api/sl/region/status`）；退出登录先停 UDP 电路再删网关会话。
- `web/src/main.js`：`HybridWorld.InRealmLogin` 由禁用改为打开面板；`uiBusy()` 纳入 SL 面板；面板与扩展面板互斥；Esc 关闭；HUD 登录徽章 `未登录 / 已登录 / 已入区`。修复 `Alt+H` 同时触发 H 挂机模式的快捷键冲突（修饰键不再触发 H）。
- `web/src/extensions.js`：静默轮询仅在扩展状态/进程签名变化时重建面板，copilot 分析/商城请求进行中不重建，避免 2.5s 轮询把正在输出的副驾结果/商城 UI 拆掉（真实 e2e 偶发超时的根因）。
- 测试：`gateway` 24 unittest、`ctest` 2/2、`browser_e2e.py --mode host` 118 PASS、`--mode standalone` 65 PASS。Host 模式新增内置 mock SL gateway，覆盖原生菜单入口、错误凭据、登录、清密码、入区、CAPS/circuit、轮询、`webSession` 不出现在 DOM/storage、关闭重开保留会话、退出登录；`--sl-gateway-port` 0/不可达/方法白名单已手工冒烟。
- **真实浏览器实测（2026-12-27，agni，小号账号）**：浏览器 → Host `/sl-api` → 真实 gateway → `login.cgi` 登录 `online`；点击「进入区域」→ `in_region`，面板显示 `Halosaur · handle 1243547651288064`、位置 `(116.19, 201.50, 53.05)`、`ACK · Handshake · Replied · Movement`、CAPS `10 项`、`↓ 207 / ↑ 13`、徽章 `已入区`；隐私检查 `storageHasWebSession=False`、无 CAPS URL、storage 为空；`logout` 回到 `logged_out`，page errors 0。网关日志只有 method/path/status，无 query/body/密钥。

**仍未实现（阶段 3）**：`LayerData` 地形解码、`ObjectUpdate`/`ImprovedTerseObjectUpdate` 结构化、EventQueueGet、GetTexture(J2K)/GetMesh 下载解码、three.js 真实 SL 场景渲染、区域 crossing/teleport、手机端真实 SL 性能集成。


## 12. 阶段 3 已落地：真实 SL 世界解码、资产转码、交互与 three.js 实景渲染（2026-12-27）

- `gateway/sl_world.py`：实现 `ObjectUpdate` / `ObjectUpdateCompressed` / `ImprovedTerseObjectUpdate` / `CoarseLocationUpdate` / `KillObject`、`TextureEntry`（默认贴图 UUID + RGBA 颜色）、`ExtraParams`（`0x0060` 网格 UUID）解析；实现 `SlWorldState` P0–P4 优先级排序与 **Host 端 3D AdBlock** 过滤；实现 `ChatFromViewer`、`ObjectGrab`/`ObjectDeGrab`、`AgentRequestSit`、`TeleportLocationRequest` 编码。
- `gateway/sl_terrain.py`：实现 `LayerData`（`0x4C` Land）16×16 DCT 分块位流解码器与 `SlTerrainGrid` 降采样高度网格输出（`GET /sl/world/terrain`）。
- `gateway/sl_textures.py`：实现 `GetTexture` CAPS 拉取与 J2K→WebP 手机端按档位缩放转码（P0–P2 512px / P3 256px / P4 128px / thumb 64px），并发限流 `max(1, cores//2)` + 内存 LRU & 磁盘 `tex/<uuid>_<dim>.webp` 缓存（`GET /sl/texture`）。
- `gateway/sl_mesh.py`：实现 `GetMesh2`/`GetMesh` CAPS 拉取与二进制 LLSD `LLMesh` LOD 解码（zlib 解压 + 16-bit 顶点/UV 反量化 + 三角形索引），内存 LRU & 磁盘 `mesh/<uuid>_<tier>.json` 缓存（`GET /sl/mesh`）。
- `gateway/sl_event_queue.py`：实现 `EventQueueGet` CAPS 后台长轮询（502 空闲重试、安全脱敏汇总 `TeleportFinish`/`CrossedRegion`/`ChatterBox` 等事件、退出时发送 `done=true`）。
- `native/src/host.cpp`：`/sl-api/*` 反向代理白名单同步扩展至 `GET /sl/world/{snapshot,terrain}`、`/sl/texture`、`/sl/mesh` 与 `POST /sl/{chat,control,touch,sit,teleport}`。
- `web/src/sl_world.js` + `web/src/sl_login.js` + `web/src/main.js`：实现 `SlWorldOverlay`（实时地形网格、带 64 项贴图 LRU 与 48 项 `BufferGeometry` 网格 LRU 的异步资产加载、准星射线拾取），并将 WASD/触控摇杆、公屏聊天、触碰、坐下/站起直连真实 SL 网关。
- 测试：`gateway/tests` 合计 40 个 unittest 全过、`webviewer_tests` 326 项 C++ 检查全过、`extensions` 99 个单测全过、`quality_unit.mjs` 全过。

## 13. Stage 4 & Stage 5 进展（Linkset / 自动跨区 / 移动端优化 / 真实 L$ 安全付款）

- **Linkset 子部件世界变换**：`SlWorldState` 按 `parent_id` 链递归合成子 prim 的世界坐标与旋转（带环路保护），修正组合家具与建筑子部件的渲染位置。
- **自动跨区 Handoff**：`EventQueueGet` 收到 `TeleportFinish` 或 `CrossedRegion` 后，`RegionSession.handoff_to_region()` 自动切换 UDP 电路与 CAPS 而不发送 `LogoutRequest`，平滑清空旧区对象与地形。
- **移动端专项优化**：
  - `StaticBackdropFreezer`：静止 2 秒（位移 <0.05m）后将 >15m 静态网格烘焙为 256×256 `CubeCamera` 远景，移动瞬间 <1ms 恢复。
  - 8.5% NDC 磁吸准星 + `navigator.vibrate(15)` 触觉反馈。
  - `ImmersiveFpController`：呼吸微动、步态起伏、侧移倾斜、冲刺动态 FOV、前移眼位、本地 Web Audio 脚步声与防晕动症折叠面板。
- **真实 SL 经济与两步安全付款（补齐五大核心动作 Walk/Chat/Touch/Sit/Pay）**：
  - `MoneyBalanceRequest` (Low 313) / `MoneyBalanceReply` (Low 314)：进区自动拉取真实 L$ 余额并通过 `/sl/region/status` 与 `/sl/money/balance` 同步到前端 HUD。
  - `RequestPayPrice` (Low 161) / `PayPriceReply` (Low 162)：实时读取目标物体预设的 4 个快捷付款按钮与自定义金额开关。
  - `MoneyTransferRequest` (Low 311)：强制走服务端两步闸门（`POST /sl/pay/prepare` 签发 60 秒一次性 `confirmToken` 绑定目标/金额/类型 + 单笔上限与余额校验 → `POST /sl/pay` 消费 token 发包），前端弹窗需点击两次确认，杜绝误付。
