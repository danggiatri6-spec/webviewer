# 扩展式模块架构（Edge 插件式：即插即用，点灭即杀进程）

> 对应需求：把 SL（Second Life）除**必需模块**外的其余模块，尽可能做成「Edge 扩展」式的可选插件——装上就能用，开关一关就终止它对应的进程。
>
> 实现在 `native/include/webviewer/module_manager.h` · `native/src/module_manager.cpp` · `web/src/extensions.js` · `extensions/*`。

## 1. 核心思路

SL 原生 viewer 是单体进程，UI、库存、好友、媒体、市场、构建等全部编译进同一个可执行文件，关不掉也拆不出。WebViewer 把模块切成两类：

| 类别 | 例子 | 运行方式 | 能否关闭 |
|---|---|---|---|
| **核心必需模块（core）** | 场景包运行时、玩家世界、渲染器、输入与相机、Host 协议、HUD 与基础交互、沙盒钱包 | 内嵌在 `webviewer-host`（或 standalone 的 `wvcore.wasm`）里，永远在线 | ❌ 锁定。`POST .../disable` 返回 `400 core_module_locked` |
| **可选扩展（extension）** | 库存目录、好友与 IM 名录、音频与媒体流、市场商品目录…… | 每个扩展 = `extensions/<id>/` 目录 + `manifest.json`，由宿主以**独立进程组**拉起 | ✅ 开关打开＝`fork/exec` 拉起进程；开关关闭＝`SIGTERM` → `SIGKILL` 杀掉整个进程组并 `waitpid` 回收 |

「像 Edge 扩展」指的是**模型**而不是浏览器扩展 API：每个模块自带清单（`manifest.json`），声明名称、版本、权限、对应 SL 原生模块；宿主统一扫描、校验、拉起、代理接口、终止。扩展代码不运行在浏览器里，也不会被注入到页面上下文，只监听 `127.0.0.1` 的随机端口，由宿主反向代理 `/ext/<id>/...` 对外暴露。

```
浏览器 (three.js + 扩展管理面板)
   │  GET  /api/extensions            （只读清单：core 锁定的 + 可选扩展状态/PID）
   │  POST /api/extensions/<id>/enable|disable|restart
   │  GET  /ext/<id>/...              （扩展 HTTP 接口，仅运行中可用）
   ▼
webviewer-host (C++)
   │  ModuleManager
   │   ├─ core.*        内嵌，locked
   │   └─ 扩展进程组（setsid，独立 pgid）
   │        ├─ inventory   (python3 main.py, 127.0.0.1:<随机端口>, X-WV-Ext-Token)
   │        ├─ social      (autostart: true)
   │        ├─ media
   │        └─ marketplace
```

## 2. SL 模块 → 核心 / 扩展映射

依据 `docs/sl-module-webification.md` 的 P0 闭包，把「运行必不可少」的留在核心，其余按可独立交付、可单独关闭的粒度拆成扩展：

| 类别 | 模块 | SL 原生来源 | 状态 |
|---|---|---|---|
| core.scene | 场景包运行时 | `llworld` / `llviewerregion` / `llviewerobject` / `local_scene_pack` | 锁定 |
| core.world | 玩家世界（走/跑/跳/飞/坐/碰撞） | `llagent` / `llcharacter` 运动部分 / `PlayerWorld` | 锁定 |
| core.render | 渲染器 | `llrender` / `pipeline` → three.js | 锁定 |
| core.input | 输入与相机 | `llwindow` 输入 / `llviewercamera` | 锁定 |
| core.net | Host 协议 | `llmessage` 的本地替代（HTTP + WS `webviewer-player/1`） | 锁定 |
| core.ui | HUD 与五大基础交互 | `llui` 子集（聊天/触碰/坐下/付款外壳） | 锁定 |
| core.wallet | 沙盒钱包 | `economy` 本地模拟（非真实支付） | 锁定 |
| ext `inventory` | 库存目录（0.3.0 对齐 SL 库存模型 + Received Items 收件箱收货） | `llinventory` / `llviewerinventory` / `llviewerinventoryfetch` | 可选，默认关闭 |
| ext `social` | 好友与 IM 名录（0.2.0） | `llimview` / `llinstantmessage` / `llfloaterfriends` / `LLRelationship` | 可选，默认**自启** |
| ext `media` | 音频与媒体流（0.2.0） | `llaudio` / `llprimitive/llmediaentry` / `LLStreamingAudio` | 可选，默认关闭 |
| ext `marketplace` | 市场目录 + 订单 + Direct Delivery 写回库存（0.4.0）· **本地沙盒演示/测试夹具，不是真实 SL Marketplace 对接方式** | `llfloatermarketplace` / `economy` / `direct_delivery` | 可选，默认关闭 |
| ext `ai-copilot` | AI 只读副驾（0.1.0）：离线总结最近聊天、按 interactions 推荐最近座位/触碰/付款点；只分析不执行 | `llchatbar` / `llimview`（语义副驾，非 SL 原生模块） | 可选，默认关闭 |
| 暂不做扩展 | 登录网关、Caps/UDP 区域连接、Creator 构建发布、Dullahan/CEF 媒体插件、完整延迟渲染 | — | 仍属后端/原生路线或砍掉 |

> 这 5 个扩展是**本地数据面侧车**（Python 标准库，无第三方依赖；除 marketplace 的沙盒下单/扣款/投递写接口、inventory 的收件箱收货接口（`receive_item`，供 marketplace 写回）外均为只读；`ai-copilot` 仅有本地审计 SQLite，对 SL 世界/钱包/库存完全只读，POST 只传上下文、无执行入口），全部在共享 SDK `extensions/_sdk/wv_ext.py` + 独立 SQLite 之上（见 §11）。真实接入 SL 时，把登录后的 session 交给对应扩展进程（或后端 BFF）即可替换数据来源，接口与启停语义不变；真实 SL Marketplace 本质是网页商城（`marketplace.secondlife.com`），不是客户端协议模块，将来用浏览器/内嵌 WebView 打开即可，购买后由 Linden 后端 Direct Delivery 进 `Received Items`，由库存同步展示——当前 `marketplace` 扩展只是本地沙盒订单+写回演示，冻结不再扩展。

## 3. 扩展目录与 `manifest.json`

```
extensions/
  _sdk/
    wv_ext.py             # 共享运行库（webviewer-ext/1）
    tests/test_wv_ext.py
  inventory/
    manifest.json
    main.py               # 薄入口：定位 _sdk → 打开 service → 交给 wv_ext
    wv_inventory/         # __init__ model seed store service api
    tests/test_inventory.py
    README.md
```

示例（`extensions/inventory/manifest.json`）：

```json
{
  "manifestVersion": 1,
  "id": "inventory",
  "name": "库存目录",
  "version": "0.2.0",
  "description": "SL 库存模型（文件夹树 / 物品 / 权限 / 出售信息 / 当前穿着），只读浏览（对应 llinventory / llviewerinventory / llviewerinventoryfetch）。",
  "slModules": ["llinventory", "llviewerinventory", "llviewerinventoryfetch"],
  "permissions": ["inventory.read"],
  "entry": "main.py",
  "autostart": false
}
```

| 字段 | 必填 | 校验规则 |
|---|---|---|
| `manifestVersion` | 否 | 若存在必须为 `1` |
| `id` | 是 | `^[a-z][a-z0-9_-]{1,31}$`，不允许 `.`（所以不可能与 `core.*` 撞名）；全目录唯一，重复的后来者标记为 `invalid` |
| `name` / `version` | 是 | 非空字符串，≤64 / ≤32 字符 |
| `description` | 否 | ≤240 字符 |
| `entry` | 是 | 扩展目录内的相对路径；拒绝绝对路径、`\`、`..` 逃逸；必须是常规文件；扩展名 `.py`（用 `python3` 启动）、`.sh`（用 `/bin/sh` 启动）或具备可执行位 |
| `args` | 否 | 字符串数组，≤16 项、每项 ≤200 字符；直接作为 argv 传给进程，**不经过 shell** |
| `permissions` / `slModules` | 否 | 字符串数组，≤16 项、每项 ≤64 字符；仅展示与审计用途 |
| `autostart` | 否 | 布尔；为 `true` 时宿主启动即拉起（示例中为 `social`） |
| `required` | 否 | 必须缺省或 `false`——必需模块内嵌在宿主里，不能以扩展形式下发（写 `true` 会判为 `invalid`） |
| `kind` | 否 | 仅支持 `"process"` |

校验失败的清单不会被静默丢弃：它仍出现在 `/api/extensions` 的 `extensions[]` 里，`state: "invalid"` 并带 `lastError` 原因，面板上显示「清单无效」。

## 4. 生命周期与「点灭即杀」

`ModuleManager` 在宿主单线程事件循环里运行（`Host::tick()` 每 tick 调 `poll()` 做非阻塞 `waitpid`），生命周期如下：

| 动作 | 宿主行为 | 结果状态 |
|---|---|---|
| 扫描（`init`） | 遍历 `extensions/`（按目录名排序），读取并校验 `manifest.json`，跳过无清单目录和隐藏目录；创建日志目录（`--ext-log-dir` / `$XDG_RUNTIME_DIR/webviewer-ext` / `/tmp/webviewer-ext-<uid>`） | `stopped` / `invalid` |
| 自启（`autostart`） | 对 `autostart: true` 的扩展执行 enable；失败只记日志，不阻塞宿主启动 | `running` / `failed` |
| **启用**（`enable`） | ① 选随机回环端口 + 生成 16 字节随机 token；② `fork()`，子进程 `setsid()`（新会话、新进程组）、stdin→`/dev/null`、stdout/stderr→`extensions-log/<id>.log`（0600）、`chdir(ext dir)`；③ 注入环境变量 `WV_EXT_ID` / `WV_EXT_PORT` / `WV_EXT_TOKEN` / `WV_EXT_DIR` / `WV_EXT_VERSION` / `WV_EXT_API=webviewer-ext/1` / `WV_EXT_DATA_DIR`，并把 `extensions/_sdk` 前置进 `PYTHONPATH`；④ `execvp`（不经 shell）；⑤ 最长 6 s 轮询 `GET /health`（带 `X-WV-Ext-Token`），要求 `200` 且 JSON `{"ok":true,"id":"<id>"}` | `starting` → `running`（记录 `pid/port`）；超时→杀进程组→`failed` + `health_timeout`；进程提前退出→`failed` + `startup_failed` |
| **禁用**（`disable`，点灭） | 对**进程组** `kill(-pid, SIGTERM)`（`setsid` 失败时退回 `kill(pid)`）→ 最多等 1.5 s 用 `waitpid(WNOHANG)` 回收 → 仍存活则 `kill(-pid, SIGKILL)` → 阻塞 `waitpid` 回收 → 再补一发 `kill(-pid, SIGKILL)` 清掉组长先退后留下的同组孤儿。记录 `lastPid`、`lastSignal`（`SIGTERM`/`SIGKILL`）、`lastExitCode` | `stopped`；代理 `/ext/<id>/*` 立即返回 `503 extension_not_running` |
| **重启**（`restart`） | 先按 disable 杀掉旧进程组，再按 enable 拉起新进程（PID 必然变化） | `running`（新 PID） |
| **崩溃检测**（`poll`） | `waitpid(pid, WNOHANG)` 发现组长自行退出：清掉同组残留，记录退出码 | `crashed`（可再次打开开关重生） |
| **宿主退出**（`Host::stop()` / 析构） | 对所有 `running/starting` 扩展执行 SIGTERM→SIGKILL 流程 | 不留孤儿进程 |

要点：

- **杀的是进程组，不是单个 PID**：扩展脚本再派生的子进程也在同一 pgid 内（Python `ThreadingHTTPServer` 线程同进程，天然覆盖）；组长退出后宿主还会补杀同组残留。
- **幂等**：重复 enable 正在运行的扩展返回 200 且 PID 不变；重复 disable 已停止的扩展也返回 200。
- **即插即用**：运行时把新扩展目录放进 `extensions/` 并重启宿主即可出现；不需改宿主源码或前端代码。

## 5. 安全边界

- 扩展只绑定 `127.0.0.1:<随机端口>`；不在 `0.0.0.0` 暴露。
- 每个扩展实例有独立随机 token（`/dev/urandom`，32 hex），宿主代理时注入 `X-WV-Ext-Token`；token 只存在于宿主内存，`/api/extensions` 永远不返回它；直接访问扩展端口不带/带错 token 得到 `401`。
- 浏览器的所有扩展调用都走宿主：`/ext/<id>/...` 与 `/api/*` 一样受 `--token`（LAN 串流自动生成）保护；未运行 → `503`，未知或核心模块 → `404`。
- HTTP 方法门：`POST` 仅允许 `/api/extensions/*`（模块管理）与 `/ext/<id>/*`（运行中的扩展自己的写接口，仅当扩展声明了对应 POST 路由；未声明的路由由 SDK 回 `405`，未运行 `503`，未知/核心 `404`）；其余 `/api/*`、`/assets/*` 仍为只读，`POST /api/scene`、`POST /api/session` 等继续 `405`。
- 清单约束：`entry` 必须落在扩展目录内、不可用 `required:true` 伪造核心、不可注入 id；`args` 直接 argv 传递不经 shell；清单上限 256 KB、解析深度受限（复用宿主 JSON 解析器）。
- 日志文件 `0600`；宿主对代理响应有 2 MB 上限与 3 s 超时；`/ext/` 代理响应带 `Cache-Control: no-store`。
- 已知限制（有意保留，未做）：无 cgroup/内存限额、无自动重启退避、无扩展签名校验——扩展被视为本地管理员安装的可信代码（和浏览器「加载解压缩的扩展」同级）。

## 6. 宿主 API

| 方法与路径 | 说明 |
|---|---|
| `GET /api/extensions` | `{core:[{id,name,description,locked:true,embedded:true,state:"embedded"}...], extensions:[{id,name,version,description,valid,state,enabled,pid,port,autostart,lastPid,lastSignal,lastExitCode,lastError,logPath,uptimeMs,permissions,slModules}...], extensionsDir, runningCount, totalCount}` |
| `POST /api/extensions/<id>/enable` | `200 {ok:true,id,action:"enable",extension:{…}}`；已运行则幂等返回；失败：`startup_failed` / `health_timeout` / `spawn_failed` → `500` |
| `POST /api/extensions/<id>/disable` | `200 {ok:true,...state:"stopped",lastPid,lastSignal,lastExitCode}`；核心模块 → `400 {ok:false,error:"core_module_locked"}`；未知 → `404 unknown_extension`；清单无效 → `400 invalid_manifest` |
| `POST /api/extensions/<id>/restart` | 杀旧进程组 + 重新拉起；其他错误同上 |
| `GET|POST /ext/<id>/<path>[?query]` | 反向代理到运行中扩展（POST 转发请求体，供扩展自己的写接口使用，如 marketplace 沙盒下单）；`503 {error:"extension_not_running",id,state}`；`502 extension_unreachable`；未知/核心 `404` |

`state` 取值：`stopped` · `starting` · `running` · `crashed` · `failed` · `invalid`。核心模块的 `state` 是 `embedded`。

命令行：

```
--extensions <dir>    扩展目录（默认 $WEBVIEWER_EXTENSIONS，或 <web-root>/../extensions 若存在）
--no-extensions       完全关闭扩展运行时（只有核心模块）
--ext-log-dir <dir>   扩展进程 stdout/stderr 日志目录（默认 $XDG_RUNTIME_DIR/webviewer-ext 或 /tmp/webviewer-ext-<uid>）
--ext-data-dir <dir>  扩展持久化数据根目录（默认 $XDG_DATA_HOME/webviewer/ext-data 或 ~/.local/share/webviewer/ext-data；宿主为每个扩展创建 <dir>/<id> 0700）
```

## 7. 扩展进程约定

宿主注入的环境变量：

| 变量 | 含义 |
|---|---|
| `WV_EXT_ID` | 扩展 id |
| `WV_EXT_PORT` | 只监听 `127.0.0.1` 的这个端口（宿主提前预留的空闲端口） |
| `WV_EXT_TOKEN` | 每个实例随机 token；除 `/health` 外的请求也必须校验 `X-WV-Ext-Token` |
| `WV_EXT_DIR` | 扩展目录绝对路径（进程 cwd 也是它） |
| `WV_EXT_VERSION` | manifest 版本 |
| `WV_EXT_API` | 固定 `webviewer-ext/1` |
| `WV_EXT_DATA_DIR` | 本扩展专属持久化目录（宿主创建，0700）；缺省时 SDK 回退到 `$XDG_DATA_HOME/webviewer/ext-data/<id>` |
| `PYTHONPATH` | 宿主把 `extensions/_sdk` 前置其中，扩展可直接 `from wv_ext import ...` |

必须实现 `GET /health` → `200 application/json` 且响应体 `{"ok": true, "id": "<扩展 id>", "summary": "<一句话摘要，可省略>"}`。面板在扩展运行时会通过 `/ext/<id>/health` 取 `summary` 显示「接口已连通：…」。

各扩展接口（均含 SDK 的 `/health` 与 `/summary`；完整字段见各模块 `README.md`）：

| 扩展 | 接口 |
| --- | --- |
| `inventory` | `/tree` · `/folders/<id\|名称>` · `/items?folder=&q=&type=&assetType=&worn=&limit=&offset=` · `/items/<id>` · `/search?q=` · `/worn`（含 `Received Items` 收件箱，folderType inbox / code 50） |
| `social` | `/friends?online=&q=` · `/friends/<id>` · `/groups?q=` · `/groups/<id>` · `/ims?kind=&unread=` · `/ims/<id>` |
| `media` | `/streams?kind=&parcel=&q=` · `/streams/<id>` · `/now-playing` |
| `marketplace` | GET `/listings?q=&minPrice=&maxPrice=&category=&status=&sort=` · `/listings/<id>` · `/orders?status=&mode=&listingId=&buyer=` · `/orders/<id>` · `/deliveries?status=&orderId=&mode=` · `/deliveries/<id>` · `/wallet`；POST `/orders`（沙盒下单→扣款→投递，`201`）· `/orders/<id>/deliver` · `/orders/<id>/cancel`（本地沙盒演示） |
| `ai-copilot` | GET `/capabilities`（只读声明）· `/copilot/history?limit=`；POST `/copilot/summarize`（`{messages:[{name,text}], maxPoints?}`）· `/copilot/recommend`（`{player:{pos}, interactions:{touchables,seats,payTargets}, intent?, limit?}`）——POST 仅传上下文做无副作用计算，无 `suggest-action`/执行路由（404） |

## 8. 前端面板（Edge 扩展管理页风格）

- HUD 增加「🧩 扩展 n/m」按钮（`#btnExtensions`，`m` 已安装、`n` 运行中）；指针锁定时按 `G` 打开/关闭面板，`Esc` 也可关闭。
- 面板（`#extPanel`，`web/src/extensions.js`）：
  - **核心模块**区：逐个列出 7 个锁定模块，带 🔒 必需标记，没有开关。
  - **可选扩展**区：每张卡片显示首字图标、名称+版本、描述、状态点与状态行（`运行中 · PID 851 · 127.0.0.1:35731` / `未启用` / `已关闭 · 原 PID 851 已终止（SIGTERM · 退出码 143）` / `已崩溃` / `启动失败`）、SL 模块与权限 chip、`随宿主自启` chip；运行中时通过代理拉取 `/health` 显示摘要；右侧是 Edge 风格拨动开关。
  - **ai-copilot 卡片内只读副驾**（运行中时）：提示「只读副驾 · 只分析，不执行任何动作（离线规则引擎，不调用外部模型）」，两个按钮 **总结最近聊天**（把最近 60 条聊天上下文发给 `POST /ext/ai-copilot/copilot/summarize`，显示参与者/话题/待回应要点）与 **推荐附近交互**（把玩家 `pos` + `interactions` + 可选意图文本框发给 `POST /ext/ai-copilot/copilot/recommend`，显示按距离/意图排序的建议：`1. 坐下 · 观海长椅 · 0.7 m` + 理由 + 「只读建议，不执行」）；截图 `docs/screenshots/player-host-copilot.png`。
  - **marketplace 卡片内嵌沙盒商城**（运行中时，仅作本地沙盒演示/测试夹具）：显示沙盒钱包余额、5 件在售挂牌（`购买 L$xxx`）、最近 4 笔订单（状态徽标 `已投递`/`已付款 · 待投递`/`已取消`、`库存已同步/未同步`，以及 `投递`、`取消`、`重试写回` 按钮）；购买走 `POST /ext/marketplace/orders`，成功后钱包即时刷新（L$5000 → L$4820），toast 提示「已购买「…」· 扣款 L$180 · Direct Delivery → Received Items（库存已同步）」。`_shopAct` 在请求期间暂停面板轮询重绘，避免点击时重建卡片。
  - 拨动开关 → `POST …/enable|disable`，toast 提示新 PID 或被杀 PID；失败时卡片显示 `lastError`。
- 独立 Web 模式（无 C++ Host）：面板提示「扩展是宿主管理的独立进程，需要 C++ Host 模式才能启用」，仍列出锁定的核心模块。
- 浏览器验证截图：`docs/screenshots/player-host-extensions.png`（库存已开启、PID 存活）、`player-host-extensions-off.png`（已关闭、原 PID 已终止）、`player-host-marketplace.png`（marketplace 沙盒商城：钱包 L$4820、5 件挂牌、最近订单全部已投递且库存已同步）、`player-host-copilot.png`（ai-copilot 只读副驾：聊天摘要 + 意图「想坐下」→ 推荐观海长椅 0.7 m，不执行）、`player-standalone-extensions.png`（standalone 提示）。

## 9. 测试与验证（已实测）

```bash
cmake --build build
ctest --test-dir build --output-on-failure            # webviewer_tests (326 checks) + extensions_unit (6 suites, 99 tests)
timeout 150 node tests/e2e_extensions.mjs             # 扩展协议 e2e（93 项断言，含 ai-copilot 只读边界）
timeout 420 python3 tests/browser_e2e.py --mode both  # 含面板交互 + 截图（host & standalone，每次运行使用全新临时目录）
```

- 单测 `module_manager_manifest_validation_and_core_lock`：8 个目录的扫描结果（含路径穿越、绝对路径、`required:true`、非法 id、重复 id、坏 JSON、无清单目录），核心模块锁定，未知 id 拒绝。
- 单测 `module_manager_enable_running_disable_kills_process`：真实拉起 Python 侧车 → `/health` 200 → token 校验（缺 token 401）→ 幂等 enable → disable 后 `kill(pid,0)` 返回 `ESRCH`、记录 `lastPid/lastSignal` → 重新 enable 得到新 PID → 绕过宿主 `SIGKILL` 后 `poll()` 报 `crashed` → `shutdown()` 杀干净 → 入口立即退出的扩展报 `startup_failed` 且退出码为 3。
- 协议 e2e `tests/e2e_extensions.mjs`（93 项断言，每次启动宿主使用临时 `--library` / `--ext-log-dir` / `--ext-data-dir`）：清单/自启/核心锁定 400；enable 后 PID 存活、代理 `/health` 与查询参数转发（inventory 新种子 `16 个文件夹 · 24 件物品 · 5 件穿着中`、`/items?folder=Objects` 3 件、`/worn` 5 件、`/folders/Objects`、`/folders/Received%20Items` 收件箱 folderType=inbox / code 50 / 2 件种子 Direct Delivery 物品）；直连扩展端口无 token → 401；disable 后进程死亡、代理 503、`lastPid` 与 `SIGTERM` 记录；重新 enable 换新 PID 且 SQLite 数据保留（仍 24 件、5 穿着）；重启 social 换新 PID 且旧 PID 死亡、`/friends?online=1` → 3；宿主 SIGTERM 退出时所有侧车被杀；`--token` 模式下 `/api/extensions`、`POST`、`/ext/*` 均要求宿主 token，media `/now-playing` playing，marketplace `/summary`（5 挂牌 · 3 订单 2 已投递 · sandbox）、`/listings?maxPrice=400&sort=price_asc` → [180,240,360]、已投递订单带 `paidAt/deliveredAt/paymentRef`、排队投递指向 `Received Items`；经宿主代理 `POST /ext/marketplace/orders`：钱包初始 L$5000 → 下单 L$180 → `201` 即刻 `delivered`（`paymentRef=sandbox-pay-…`、新 `inventoryItemId`、投递 `Received Items`、`inventorySynced=true`）→ 钱包 L$4820、摘要 4 单 3 已投递；超额下单 `402 insufficient_funds` 钱包不变；`mode=live` → `400 live_mode_unavailable`；`POST /orders/<seed paid>/deliver` 续投成功并写回库存；随后在该宿主启用从未启动过的 inventory 侧车：摘要 `16 个文件夹 · 26 件物品 · 5 件穿着中`，`/items/<inventoryItemId>` 命中 `Matte Lipstick Set`（clothing/wearable，`folder=Received Items`，folderType inbox），续投的种子订单对应 `Island Hammock`（object），`Received Items` 共 4 件（2 种子 + 2 投递），marketplace 摘要 `inventorySynced=4 / inventoryUnsynced=0`；取消已投递订单 `409 order_not_cancellable`；`POST /api/scene` 仍 `405`、`POST /ext/core.scene/*` 仍 `404`。ai-copilot：enable 后进程存活，`/health` 报只读摘要，`/capabilities` 声明 `writesWorld/writesWallet/writesInventory/executesActions/callsLLM/networkCalls=false`；经宿主代理 `POST /ext/ai-copilot/copilot/summarize` 返回参与者/话题「灯塔」/待回应摘要；`POST /ext/ai-copilot/copilot/recommend` 在意图「找个座位坐下」下把 `bench_seat` 排在第一位且所有建议 `executed=false`；`POST /ext/ai-copilot/copilot/suggest-action` → `404`（无执行路由）；`/copilot/history` 显示隔离 SQLite 中已记录 2 次分析；disable 后进程死亡、代理 503；token 模式下无 token POST summarize → 401、带 token → 200 且 `readOnly=true`。
- 扩展单测 `tests/run_extension_tests.py`（`ctest` 的 `extensions_unit`，6 套件 99 例）：SDK（`open_sqlite` 的 WAL/NORMAL/busy_timeout、路由与 400/404/405、`q_int/q_flag/json_body`）、inventory 22（含 `receive_item` 入收件箱、重复/非法物品 409/400、旧库自动补建 inbox）、social 12、media 11、marketplace 34（含 SandboxWallet、下单→扣款→投递全链路、余额不足、超额/非法参数、续投重试、取消退款与幂等、跨重启持久化、投递写回 inventory 收件箱、桥接失败降级与幂等重试写回、0.3.x 库缺列自动迁移；详见 §11）、ai-copilot 17（消息裁剪/上限/坏项跳过、空聊天摘要、参与者/话题/问句提取、maxPoints 限幅、距离排序与「坐/触碰/付款」意图加权、坏坐标/空 interactions/limit 限幅、每条建议 `executed=false`、只读声明、SQLite WAL 审计与跨重启、路由表仅 GET+2 个计算 POST、无执行路由 404/405、坏 JSON/坏查询 400）。
- 浏览器 e2e：每次运行创建独立临时 `--library` / `--ext-log-dir` / `--ext-data-dir` 并在结束时删除（扩展已有持久化 SQLite，避免上次回归的库存/好友/播放状态污染断言）；HUD 徽标 `1/5`；面板 7 个核心（无开关）+ 5 张扩展卡；social 自动运行且摘要「5 位好友（3 在线）· 2 个群」经代理显示；打开 inventory 开关 → 卡片 `运行中 · PID n · port`、进程真实存活（`os.kill(pid,0)`）、摘要「16 个文件夹 · 24 件物品 · 5 件穿着中」、徽标 `2/5`；关闭开关 → `已关闭 · 原 PID n 已终止（SIGTERM · 退出码 143）`、进程真实消失、徽标回到 `1/5`；随后开启 marketplace → 卡片内嵌商城出现 5 件挂牌与「沙盒钱包 L$5000」→ 点击「购买 L$180」后钱包变 L$4820、toast 显示「已购买「Matte Lipstick Set」· 扣款 L$180 · Direct Delivery → Received Items（库存已同步）」→ 对种子已付款订单点击「投递」后该行变 `已投递` 且显示 `库存已同步` → 截图 `player-host-marketplace.png` → 关闭 marketplace 开关后进程真实死亡、徽标回到 `1/5`；随后开启 ai-copilot → 卡片显示「接口已连通：只读副驾 · 已分析 0 次 · 不执行任何动作」与只读提示 → 点击「总结最近聊天」显示含「访客」的聊天摘要 → 填写意图「想找个座位坐下」并点击「推荐附近交互」显示 `坐下 · 观海长椅 · 0.7 m` 等只读建议 → 截图 `player-host-copilot.png` → 关闭开关后进程真实死亡、徽标回到 `1/5`；关闭面板后无控制台报错；standalone 模式显示提示与 7 个锁定核心。

## 11. 模块重构规范（0.2.0）

扩展从「单文件 `http.server` 演示脚本」重构为可复用模块，四个模块同一套骨架：

```
extensions/
  _sdk/wv_ext.py             # 共享运行库
  <id>/main.py               # 薄入口（<60 行）：把 ../_sdk 加入 sys.path → 打开 service → build_app().run()
  <id>/wv_<id>/model.py      # SL 领域模型（dataclass + validate + to_dict + 状态机）
  <id>/wv_<id>/seed.py       # 默认库（首次启动播种一次）
  <id>/wv_<id>/store.py      # SQLite 持久化 <id>.sqlite3（全部经 open_sqlite → WAL）
  <id>/wv_<id>/service.py    # 业务规则 + RLock 串行化 + 可注入 clock
  <id>/wv_<id>/api.py        # 路由（/health、/summary 由 SDK 提供）
  <id>/tests/test_<id>.py    # unittest，自带临时数据目录
  <id>/README.md
```

### 11.1 `wv_ext.py`（共享 SDK）

- `open_sqlite(path)`：所有扩展数据库统一开启 `PRAGMA journal_mode=WAL`、`PRAGMA synchronous=NORMAL`、`PRAGMA busy_timeout=5000`，并设置 `sqlite3.Row`。侧车随时可能被宿主的 SIGTERM/SIGKILL 终止，WAL 让强杀后的 `-wal` 可恢复、避免锁库或半写损坏；marketplace 连接另开 `PRAGMA foreign_keys=ON`。
- `ExtensionApp`：`GET /health`（`{ok,id,version,api,summary}`）、`GET /summary`、`<param>` 路由、`Request.q/q_flag/q_int/json_body`、`ApiError` → `{"error","message"}`（400/401/404/405/500）、token 校验（`X-WV-Ext-Token`）、SIGTERM/SIGINT 干净退出。
- 数据目录：`WV_EXT_DATA_DIR`（宿主按 `<ext-data-dir>/<id>` 创建，0700）；缺省回退 `$XDG_DATA_HOME/webviewer/ext-data/<id>` 或 `~/.local/share/webviewer/ext-data/<id>`。

### 11.2 模块对照

> 新增的 `ai-copilot`（目录名 `extensions/ai-copilot`，Python 包 `wv_copilot`）沿用同一 SDK/SQLite/进程约定，但它不是 SL 领域数据模型：没有种子库，只有 append-only 审计表 `analyses`；`POST` 只传上下文用于无副作用计算，不提供任何执行 SL 动作的接口。

| 模块 | 对齐的 SL 语义 | 种子数据 | 单测 |
| --- | --- | --- | --- |
| `inventory` | `LLPermissions`（五组掩码 + `fix()` 生效权限：owner=base&owner；everyone 永不含 modify；nextOwner=base&nextOwner）、`LLAssetType`/`LLInventoryType`/`LLFolderType` 数值、`LLSaleInfo`、物品 flags/subtype | 16 文件夹（root→13 子目录 + Outfits/Current Outfit + Received Items 收件箱）、24 物品（含 2 件种子投递物品）、5 件当前穿着；`receive_item` 写入收件箱并补全 owner 权限 | 22 |
| `social` | `LLRelationship` 好友权限位（seeOnline/seeOnMap/modifyObjects）、群组角色、`LLIMModel` 会话（未读、最后一条消息、置顶排序） | 5 好友（3 在线）、2 群、3 条 IM 会话（3 未读） | 12 |
| `media` | `LLParcel::getMusicURL`（parcel_audio）、`LLMediaEntry`（media_on_prim：home URL、auto play/loop/scale/zoom、controls=standard/mini、尺寸）、`LLStreamingAudio` 单流播放 | 3 条流（2 parcel + 1 prim）、s-001 播放中（`elapsedSec` 按 `started_at` 实时算，重启续播） | 11 |
| `ai-copilot` | 只读副驾（离线确定性规则，不调用 LLM/网络）：`normalize_messages`/`analyze_chat`、`normalize_interactions`/`rank_interactions`；无种子数据 | 无（仅有请求时写入的本地审计表） | 17 |
| `marketplace` | 挂牌 + **下单→扣款→Direct Delivery 投递到 `Received Items`**：`orders`（status 状态机 `ORDER_FLOW`、`paid_at`、`payment_ref`、`delivered_at`）、`deliveries`（method、folder、attempts、`inventory_item_id`、`inventory_synced`、`inventory_error`、error）、`wallet`（沙盒余额）；订单/投递带 `mode`（`sandbox`/`live`）+ CHECK 约束与 FK，`live` 订单必须显式交易号 | 5 挂牌（L$180–1600）、3 笔 sandbox 订单（2 已投递、1 已扣款待投递）、3 条投递记录（2 delivered 且已写回库存、1 queued）、钱包 L$5000 | 34 |

> marketplace 0.4.0 已开放沙盒写接口并完成跨扩展写回：`POST /orders` 在服务层临界区内完成下单→扣款→建投递→投递（`pending→paid→delivering→delivered`）；投递完成后由 `wv_marketplace/received_items.py`（`InventoryReceipts`）把同一个 `inventoryItemId`、标题、类别映射的 asset/inventory 类型和 `Direct Delivery · 订单 <id>` 描述写入 inventory 扩展的 SQLite `Received Items`（folderType inbox，默认 owner 满权限），并记录 `inventorySynced / inventoryError`。桥接目标目录默认是 marketplace 数据目录的同级 `inventory`（可用 `WV_MARKETPLACE_INVENTORY_DIR` 覆盖）；inventory 若尚未运行，桥接会按其种子初始化该库（16 文件夹 · 24 物品）再收货。库存写回失败不回滚已付款投递（`inventorySynced=false`），`POST /orders/<id>/deliver` 对已 delivered 但未同步的订单幂等重试写回；`POST /orders/<id>/cancel` 取消 `pending`/`paid` 并退款。`live` 模式表结构已留好，写接口返回 `400 live_mode_unavailable`。0.3.x 旧库启动时自动 `ALTER TABLE` 补列。

## 10. 后续可扩展方向

- 把 `media` 换成真实 `llaudio`/流地址播放（浏览器 `<audio>` + 扩展下发 URL）；
- `social` 接 IM 中继（WebSocket 事件由宿主转发到扩展）；
- 增加进程资源限制（`setrlimit` / cgroup）与崩溃自动重启退避；
- 扩展清单签名（Ed25519）与按 `permissions` 的细粒度宿主授权；
- 把登录网关（`docs/sl-login-gateway-notes.md`）做成一个不可关闭的宿主内建模块，供各扩展共用会话。