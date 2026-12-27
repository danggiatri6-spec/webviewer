# InRealm WebViewer — 手机玩真实 Second Life 快速联调指南

## 1. 源码版本
Stage 13 已直接包含在仓库源码与 `demo/coastal-demo.inrealm` 中，无需额外应用补丁。

## 2. 一键启动（PC 宿主机 + SL 网关）
确保 PC 与手机处于同一局域网，运行：

```bash
chmod +x scripts/run-sl-mobile.sh
./scripts/run-sl-mobile.sh
```

脚本会自动：
1. 编译 `webviewer-host`（优先 CMake，无 CMake 时自动回退 `g++` 直编）；
2. 在 `127.0.0.1:8788` 启动 Python SL 网关（凭据与 CAPS URL 仅留存本机内存）；
3. 在 `0.0.0.0:${WV_PORT:-8080}` 启动 C++ Host；绑定 `0.0.0.0` 时会自动生成访问令牌并打印带 `?token=` 的手机访问 URL。
4. 若 8080 端口已被其他服务占用，可运行 `WV_PORT=8090 ./scripts/run-sl-mobile.sh`。

## 3. 手机浏览器联调检查项
1. **登录与入区**：点击底部 Dock「SL 登录」→ 输入 SL 账号（支持 Agni/Aditi 与 MFA）→ 点击「进入区域」并勾选「同步真实 SL 3D 世界」。
2. **视角与防晕动**：
   - 按 `V` 或点右上角相机按钮在第一人称 / 弹簧臂第三人称间切换（背靠白墙自动内缩 + 背面剔除）。
   - 打开「沉浸第一人称」微调呼吸/脚步/防晕动开关。
3. **五大核心动作**：行走（摇杆/WASD）、公聊与 1:1 私聊、准星磁吸触碰（自动弹出 LSL 蓝框菜单）、坐下/站起、两步确认 L$ 付款（含实时余额与 `PayPrice` 档位）。
4. **实景扩展与省电**：
   - 打开「扩展」开关启用 `inventory`、`social`、`media`、`ai-copilot` 查看实时 SL 库存/在线好友/地块音频与只读推荐。
   - 点击右上角 256m 雷达小地图可直接选点填入传送坐标；切入「挂机模式」自动停止 3D 轮询并保留 `8s` 聊天/私聊保活。
