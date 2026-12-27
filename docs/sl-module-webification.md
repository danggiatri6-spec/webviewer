# Second Life Viewer 模块分析与 Web 改造评估

> 评估对象：本地 `sl-hybrid-viewer`（Linden 官方 viewer 基底，分支 `feat/inrealm-dualmode-outfit-stream` @ `aa689188a9`）。
> 规模数据为仓库实测：`newview` 1480 个源文件 / 687 个 `.cpp` / 约 73.4 万行。
> 目的：为 InRealm WebViewer / InRealm Viewer 轻量模式界定「运行必不可少」的最小闭包，并判断每个模块的 Web 改造手段。

## 1. 结论

- **运行必不可少的是一个小闭包**（约 15 个模块，见 §3），其余大部分是可砍或外置的体验、创作、社交功能。
- Web 改造分四类手段：
  1. **浏览器平台直接替代**（窗口/输入/渲染/UI/音频/WebRTC/媒体）
  2. **编译 WASM 复用 C++**（数学、解码、协议编解码、场景规则、动画采样）
  3. **必须放后端/BFF**（登录认证、Caps 代理、资产 CDN 跨域、多人同步）
  4. **保留原生或砍掉**（完整延迟渲染管线、Creator、编辑发布、插件、Dullahan 媒体）

## 2. 全模块盘点

| 模块（indra/…） | 规模（文件 / 行数） | 作用 | 运行必需度 | Web 改造判断 |
|---|---|---|---|---|
| `newview` | 1480 / 733,837 | Viewer 业务主体：登录、区域、对象、化身、UI 面板、渲染管线 | 拆开看（§3） | 只保留 Player 子集 |
| `llcommon` | 292 / 97,498 | 内存池、线程、定时器、字符串、UUID、socket、事件泵 | P0 必需 | 平台相关部分浏览器替代；纯工具可 WASM |
| `llmath` | 89 / 35,249 | 向量/矩阵/四元数、包围体、射线 | P0 必需 | 换 three.js 数学库，或 WASM 复用（零依赖） |
| `llrender` | 50 / 27,535 | OpenGL 封装、shader、纹理、VAO、LOD、GPU 缓冲 | P0 必需 | 重写为 WebGL2/WebGPU（three.js），GLSL 可平移 |
| `llui` | 229 / 99,128 | XUI 控件库、浮窗/面板 | P1（Player 仅用 HUD/聊天/对话框） | 不迁移，改 DOM/CSS |
| `llmessage` | 192 / 63,861 | SL 协议：UDP 消息、LLSD、Caps、区域握手、对象更新 | P0 必需 | 浏览器不能直连 UDP，必须后端网关 |
| `llcorehttp` | 62 / 16,694 | HTTP 传输、Caps 请求、资产下载 | P0 必需 | `fetch` 替代；CDN 跨域要 BFF 代理 |
| `llfilesystem` | 20 / 5,260 | 本地缓存 VFS | P0 必需 | IndexedDB / Cache API |
| `llimage` + `llimagej2coj` | 26 / 11,155 | 图片解码、JPEG2000（OpenJPEG） | P0 必需 | WASM 解码，或服务端转码 WebP/JPEG |
| `llprimitive` + `llmeshoptimizer` | 41 / 19,272 | 图元、Sculpt、GLTF 网格、网格优化 | P0 必需 | WASM 解析/优化；渲染用 `GLTFLoader` |
| `llxml` | 10 / 7,660 | XML 解析（XUI 界面、菜单） | P0（界面） | UI 重写为 HTML/CSS；解析器可 WASM |
| `llcharacter` + `llappearance` | 75 / 29,843 | 骨骼、动作采样、化身外观、服装层 | P0（有化身时） | 采样/权重 WASM；蒙皮换 three.js `SkinnedMesh` |
| `llwindow` | 44 / 24,013 | 窗口、GL 上下文、键鼠/触摸输入 | P0 必需 | 浏览器完全替代（canvas + Pointer Events） |
| `llinventory` | 43 / 16,425 | 库存模型、目录树 | P1 | REST + IndexedDB 只读精简版 |
| `llaudio` | 15 / 5,536 | 音频播放/混音 | P1 | WebAudio 直接替代 |
| `llwebrtc` + `media_plugins` + `llplugin` | 47 / 19,118 | 语音（WebRTC）、媒体插件（Dullahan/CEF）、外部插件进程 | P2 | 浏览器原生 WebRTC / `<video>`；插件机制丢弃 |
| `llphysicsextensionsos` | — | 物理扩展 | P2 | Player 行走用纯数学；完整物理可 WASM 或砍掉 |

## 3. P0 最小闭包（按启动/运行顺序）

| 阶段 | 原生模块 | 为什么必需 | Web 方案 | webviewer 现状 |
|---|---|---|---|---|
| 启动/环境 | `llcommon`、`llwindow` | 线程、定时器、事件泵、窗口与 GL 上下文 | 浏览器运行时替代；`llcommon` 纯工具可 WASM | 不需要 |
| 登录/认证 | `llstartup`、`llviewerlogin`、`llcorehttp`、`llmessage` | MFA、能力 URL 下发、区域握手 | **不能放浏览器**（跨域/凭证/UDP），必须后端 BFF | 未做（无 SL 登录） |
| 资产获取 | `llcorehttp`、`llfilesystem`、`llimage`、`llimagej2coj` | 下载网格/纹理并缓存、解 JPEG2000 | fetch + Cache API；J2C 解码 WASM 或服务端转码 | `.inrealm` 场景包绕过 |
| 场景/地形 | `llworld`、`llviewerregion`、`llviewerobject`、`llvovolume` | 区域数据结构、对象树、地形高度场 | JS 场景图；高度场/可见性规则 WASM | ✅ `local_scene_pack` + `visibility_policy` + WASM 核心 |
| 渲染 | `llrender`、`pipeline`、`lldrawpool*` | 天空、地形、水面、对象、化身绘制 | three.js / WebGL2 重写 | ✅ 基础版（天空/地形/水/GLB） |
| 输入/相机/移动 | `llwindow` 输入、`llagent`、`llviewercamera` | 移动、视角、碰撞、跳跃、坐下 | DOM 事件 + WASM `PlayerWorld` | ✅ 含坐下/站起状态机 |
| 化身/动画 | `llcharacter`、`llappearance`、`llvoavatar` | 骨骼、动作播放、外观 | three.js 蒙皮 + WASM 动作采样 | 未做（第一人称、无化身） |
| 聊天/IM | `llimview`、`llchatbar`、`llinstantmessage` | 本地聊天与私聊 | DOM + WebSocket 协议 | ✅ 仅本地频道 |

## 4. 改造手段分类

### A. 浏览器平台直接替代（不碰 C++，收益最高）
`llwindow`（输入/窗口）→ canvas + pointer/touch；`llrender` → three.js / WebGL2；`llui` → HTML/CSS；`llaudio` → WebAudio；`llwebrtc` → `RTCPeerConnection`；`media_plugins` → `<video>` / `<iframe>`。

### B. 编译 WASM 复用 C++（保持规则一致）
- `llmath`：零依赖，最易。
- `llcommon` 纯工具：UUID、哈希、时间。
- `llimage` / `llimagej2coj`：PNG/JPEG2000 解码。
- `llprimitive` / `llmeshoptimizer`：网格解析与优化。
- `llcharacter`：动作采样、骨骼计算。
- 场景/可见性/玩家移动规则：**已完成** —— `native/wasm/wasm_api.cpp` + `tools/build_wasm.sh` 把 `SceneRuntime` + `PlayerWorld` + `InteractionMap` 编成 `web/wasm/wvcore.wasm`（约 388 KB，只依赖 emscripten 的 zlib 端口），浏览器 standalone 模式直接加载，实测通过（见 README / architecture §13）。

### C. 必须在后端/BFF
登录与凭证、Caps 下发、UDP 区域协议、SL 资产 CDN 跨域代理与转码、多人在线同步、区域服务端模拟。

### D. 保留原生或砍掉
`llrender` 完整延迟管线/PBR/阴影/LOD 重写成本过高 → 完整画质留原生 Viewer；Creator 模式、构建/发布/编辑、库存管理、偏好设置、地图/搜索、`llplugin` 插件、Dullahan 媒体 → 不进 Web 轻量模式。

## 5. 现实约束

- **体积**：`newview` 约 60% 行数是 UI 面板、设置、构建、社交等非必需代码；最小 Player 闭包估计 8–12 万行量级。
- **多线程**：WASM pthread 需 COOP/COEP 响应头（SharedArrayBuffer），静态托管要配。
- **协议封口**：连真实 SL 区域必须有后端；纯前端只能跑 `.inrealm` 场景包（webviewer 路线）。
- **许可证**：上游 LGPL-2.1；WASM 分发同样需保留声明与源码可得性。
- **渲染差距**：PBR/GLTF 管线、化身骨骼与动画是 Web 化剩余最大的两块硬骨头。

## 6. 轻量模式推进顺序（建议）

1. 场景包 WASM 核心（✅ 已完成：`wvcore.wasm`）
2. 资产流式加载与 JPEG2000/WASM 解码
3. 化身网格与动画（three.js `SkinnedMesh` + WASM 动作采样）
4. 多人同步（WebSocket，后端中继）
5. 接 InRealm Viewer `/lite` 入口与场景发布流水线（`tools/export_web_bundle.py`）