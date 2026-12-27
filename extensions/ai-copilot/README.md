# ai-copilot — AI 只读副驾（v0.1.0）

`extensions/ai-copilot` 是 webviewer 的第一个 AI 副驾驶扩展：**只读、离线、不执行任何动作**。
它把前端已有的「最近公屏聊天」与场景 `interactions`（touchables / seats / payTargets）当作上下文，
返回聊天摘要与附近交互点排序，供玩家自己决定是否操作；从不向 Host 发送 `input/chat/touch/sit/pay`，
也不触碰钱包或库存。

## 能力

| 方法 + 路径 | 说明 |
| --- | --- |
| `GET /health` | 标准健康检查（`id: "ai-copilot"`, summary） |
| `GET /summary` | `{readOnly:true, analyses, lastKind, text}` |
| `GET /capabilities` | 只读声明：`writesWorld/writesWallet/writesInventory/executesActions/callsLLM/networkCalls` 全为 `false` |
| `POST /copilot/summarize` | 请求 `{messages:[{name,text,from?,timeMs?}], maxPoints?}` → 参与者统计、高频话题、待回应问题、`summary` 文本 |
| `POST /copilot/recommend` | 请求 `{player:{pos}, interactions:{touchables,seats,payTargets}, intent?, limit?}` → 按距离/意图排序的 `suggestions`（每条 `executed:false`） |
| `GET /copilot/history?limit=20` | 本地审计日志（最近分析记录） |

`POST` 仅用于传递上下文做**无副作用计算**；路由表里没有 `suggest-action` / 执行类入口，未知 POST 返回 404，方法不符 405。

## 实现

- **纯函数模型** `wv_copilot/model.py`：`normalize_messages`（上限 60 条 / 单条 400 字 / 名称 48 字，丢弃非法项）、
  `analyze_chat`（参与者计数、中英文关键词提取、问句提取、最多 5 条要点）、`normalize_interactions`（裁剪/丢弃坏项）、
  `rank_interactions`（3D 距离排序 + `坐/触碰/付款` 意图加权，绝不执行）。
- **SQLite** `wv_copilot/store.py`：`WV_EXT_DATA_DIR/copilot.sqlite3`（WAL / synchronous=NORMAL / busy_timeout），
  仅保存 `meta` 与 append-only `analyses(id, kind, created_at, digest, input_count, result_json)` 审计行——不存 SL 世界/账号状态。
- **服务** `wv_copilot/service.py`：`CopilotService` 封装校验、分析、审计与 `capabilities()` 只读声明；输入错误统一 `400 bad_request`。
- **当前“AI”是离线确定性规则引擎**（无外部模型/网络调用、无密钥），便于测试与隐私安全；后续可替换为本地模型 provider，但接口与只读边界不变。

## 前端

扩展面板中 `ai-copilot` 卡片启用后出现两个按钮：**总结最近聊天**、**推荐附近交互**。
前端把最近 60 条聊天、玩家当前位置与场景 interactions 作为上下文发给侧车；结果显示在卡片内，
并标注「只读副驾 · 只分析，不执行任何动作」。旧端/观战端不会发送动作。

## 测试

```bash
python3 tests/run_extension_tests.py      # 含 extensions/ai-copilot/tests/test_copilot.py（17 tests）
ctest --test-dir build --output-on-failure
timeout 120 node tests/e2e_extensions.mjs  # 通过 host 代理启用/调用/关闭 ai-copilot
```
