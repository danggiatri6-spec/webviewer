# InRealm 项目定位与功能清单

> 更新：2026-12-27　｜　用途：统一产品、研发与验收口径

## 一、我们的项目是什么

**InRealm 是一个兼容 Second Life（SL）的虚拟世界与客户端平台。**  
最终目标不是做一个静态演示或 mock 网页，而是：**让真实 SL 账号在手机端稳定、流畅地使用 InRealm 客户端进入真实 SL 世界并完成基础互动。**

项目由“一个产品、两条客户端路线、配套云端”组成：

| 组成 | 仓库 / 形态 | 角色 |
|---|---|---|
| 原生客户端主线 | `danggiatri6-spec/sl-hybrid-viewer`（基于 Linden 官方 Second Life Viewer 26.5.1） | 最终产品主线：真实 SL 能力 + InRealm 独立世界运行时 |
| 手机 / Web 轻量客户端 | `danggiatri6-spec/webviewer`（C++ 无头 Host + three.js + WASM） | 手机浏览器入口与快速验证线：Player Mode、真实 SL 登录/入区网关、串流与模块化界面 |
| 配套云端与站点 | `imago` / `inrealm2back` / `inrealm2front`（inrealm.cc） | 账号、场景包与部署、地块权限、串流网关与手机 Watch 页 |
| 官方 Viewer 基线 | Second Life 官方 Viewer 26.5.1 Linux x64 | 只用于验证账号、网络、环境与官方行为，不是我们的产品代码 |

### 明确不做什么 / 不以什么为基线

- **不以 Firestorm 为开发基线**。`phoenix-firestorm` 只是历史参考分支，不再作为主线功能来源或验收目标。
- **不以本地沙盒、纯静态 `.inrealm` 场景包演示为最终产品**。它们只用于验证 InRealm 独立世界运行时、Player Mode 与渲染链路。
- **不把假接口当真实 SL 能力**。真实 SL 的登录、区域连接、资产、库存与聊天必须以 Linden 服务端为准。

## 二、原生客户端主线：`sl-hybrid-viewer`

一个基于官方 Viewer 的 C++ 应用，内部包含两个权威模式与过渡层：

- **SL 原生模式**：区域、Agent 状态、化身外观/附件、库存、HUD、聊天/IM、社交和原生对象交互均由 SL 服务端权威决定。
- **InRealm 模式**：InRealm 运行时权威决定本地角色移动/碰撞、场景实体、在线存在、对象编辑和持久化世界状态。
- **HybridWorld 过渡层**：统一管理输入、相机、场景资源、网络会话，以及退出 InRealm 时对 SL 状态的无残留恢复。

### 已有代码与功能模块

| 能力 | 内容 |
|---|---|
| 双模式与权限 | **Player Mode**（默认只读体验）与 **Full Mode / Creator**（场景创作）分离；Full Mode 受服务端地块 ACL、地块 UUID、区域绑定和权限刷新约束，失败默认拒绝并回退 Player |
| 本地 `.inrealm` 场景 | 场景包发现/安装/安全导入、本地持久化、生命周期、本地资产加载、地形/水面/GLB 场景构建 |
| 可见性策略 | Parcel 多边形 footprint 可见性策略；按图层与高度区间控制场景显示 |
| 场景保存 / 发布 | 本地场景包保存、云端场景提交审核、适配 API 调用与权限校验 |
| Avatar Catalog / Outfit | 化身目录、Outfit 卡片、文件夹选择、穿戴/替换，保留完整 SL Avatar Look 语义 |
| Viewer 会话身份安全 | 以服务端可校验的按 avatar 会话凭证替换 Viewer 内置共享 HMAC 密钥 |
| 资源与 GLB 安全 | 资源来源/大小/超时/完整性校验，GLB buffer/view/accessor/stride/range 等边界校验 |
| 沉浸式第一人称 | `InRealmImmersiveFP`：真身体防穿模（隐藏头/头发挂点，保留躯干与双手）、呼吸/步态微晃、侧移倾斜、动态 FOV、本地脚步声、可调强度与前移、关闭即恢复原生 Mouselook |
| 手机 Web 串流配套 | Companion / Clean Feed / Sidecar 采集与远程传输入口，为手机浏览器观看与受限控制提供通道 |

> 现状说明：以上原生模块多数已经有代码、单元测试或源码守卫，但 **全量 Viewer 构建与实机验收尚未全部完成**；以 `doc` / `docs` 中的 backlog 与验收记录为准。

## 三、手机 / Web 轻量客户端：`webviewer`

定位是 InRealm 的 **Player Mode 轻量实现与手机端入口**，采用“无头 C++ Host + 浏览器 three.js 渲染 + 共享 WASM 核心”的混合架构。

### 运行形态

1. **Host 模式（PC / 云主机串流到手机）**：`webviewer-host` 为权威世界，提供 HTTP + WebSocket；绑定 `0.0.0.0` 时自动生成访问令牌，手机浏览器扫码/打开带令牌 URL 即可进入。
2. **Standalone 轻量 Web 模式**：无 C++ 进程，浏览器加载与原生同源的 C++ WASM 核心（`wvcore.wasm`）或 JS 回退，直接打开静态场景包。

### 已有并验证的功能

- **五大基础互动**：行走/奔跑/跳跃、聊天、触碰、坐下/站起、沙盒 L$ 付款（桌面键鼠 + 手机触控）。
- **真实 SL 登录与入区链路**：LLSD `login.cgi`（含 MFA/TOS/重定向）、区域 UDP 电路握手、CAPS；C++ Host `/sl-api/*` 反向代理；浏览器 SL 登录面板。已用真实 SL 账号登录 `online` 并进入 `Halosaur`（位置、UDP 握手、10 项 CAPS、报文计数、退出清理均验证）。
- **真实 SL 世界同步（Stage 13）**：实时地形 `LayerData` 高度场、对象/化身快照（含距离分级、对象名称/材质、伪随机扰动）、`GetTexture` J2K→WebP、`GetMesh2` LOD、`EventQueueGet` 事件长轮询、公聊/私聊/脚本弹窗、触碰、坐下/站起、传送/坐标/SLurl/回家、余额与两步确认 L$ 付款、库存与社交读取。本次实机验证到地形 4096 高度点、110 个对象与 6 个化身快照、L$ 余额；其余链路由 65 项 gateway 单测与浏览器 E2E 覆盖。
- **原生菜单复用**：从 `sl-hybrid-viewer` 抽取原生菜单树并在 Web 页面渲染，未接通项明确灰显并说明原因；支持 `World → Sign In to InRealm…` 等入口。
- **扩展式模块系统**：核心模块锁定；可选 SL 模块（inventory / social / media / marketplace / ai-copilot）以独立进程组运行，统一 SDK、SQLite 数据隔离、健康检查、令牌校验；开关即启动/终止整个进程组。
- **手机 App 抽屉与底部快捷栏**：右侧可滑动模块抽屉，拖拽模块到底部 Dock，自动吸附、排序与移除，顺序本地持久化。
- **移动端体验**：Pocket Mode（切后台挂机停渲染，保持网络与聊天在线）、移动端 DPR/DRS/视距质量策略、触控摇杆/拖拽视角/快捷按钮。
- **多端会话**：单写者 `controller`、只读 `standby`、`spectate` 观战链接、跨端一键接管、只读观战模式。
- **只读 AI 副驾**：`ai-copilot` 本地规则引擎，做聊天摘要与附近互动点推荐，不写世界/钱包/库存、不调用 LLM。
- **安全边界**：Web 端不能修改场景；编辑类消息统一返回 `read_only`，核心模块禁止禁用；真实 SL 会话凭据不落盘、不写日志。

### 当前真实 SL 能力边界

- 已打通：**真实 SL 登录 + 区域入区 + UDP/CAPS + 实时地形 + 对象/化身快照 + 纹理/Mesh 下载 + EventQueue 事件同步**，并已接入 three.js 世界渲染与基础交互。
- 仍需实机验收：手机真机端到端稳定性、实际化身外观/骨骼动画的完整还原、复杂区域的长时运行、区域切换/远距离传送边界、完整媒体同步；本地流程在 `webviewer-host` 浏览器 E2E 中已通过。
- 当前真实 SL 会话已不再只显示状态：打开「同步真实 SL 3D 世界」后，场景使用真实区域地形、对象与化身数据；本地 demo pack 仍作为未登录/独立世界模式的后备场景。

## 四、当前目标与未完成项（摘要）

- **验收总目标**：真实 SL 账号登录 → 进入真实区域 → InRealm 功能实机可用 → 手机浏览器稳定流畅查看并交互。
- **当前 backlog**：11 项开发目标，0 项完成最终验收（8 项已写代码待全量构建+实机验证、2 项部分实现、1 项仓库与文档对齐）。
- **当前最近步骤**：`webviewer` Stage 13 已合并到 `main` 并完成本机验证（65 项 gateway 单测、8 项 Web 单元测试、host 模式浏览器 E2E 全通过、真实账号登录 `Halosaur` 并读取实时地形/对象/化身）；`sl-hybrid-viewer` Linux 全量构建仍待继续。
- **最高优先级缺口**：手机真机对真实 SL 区域的端到端验收（触控、视角、串流、省电与长时稳定性），以及 `sl-hybrid-viewer` 全量构建与实机验证。