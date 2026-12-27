# social — 好友 / 群组 / IM 会话扩展（重构版 0.2.0）

对应 Second Life / Firestorm 的 `llimview`、`llinstantmessage`、`llfloaterfriends` 与 `LLRelationship` 好友权限位。`autostart: true`，宿主启动时自动拉起，点灭即整组杀进程。

## 目录结构

```
extensions/social/
├── manifest.json           # id=social, autostart=true
├── main.py                 # 薄入口
├── wv_social/
│   ├── model.py            # Friend（含 rights: seeOnline/seeOnMap/modifyObjects）/ Group / IMSession
│   ├── seed.py             # 5 位好友（3 在线）、2 个群、3 条 IM 会话
│   ├── store.py            # SQLite social.sqlite3（friends / groups / im_sessions）
│   ├── service.py          # 业务层
│   └── api.py              # HTTP 路由
└── tests/test_social.py    # 12 个单测
```

## HTTP API

| 方法与路径 | 说明 |
| --- | --- |
| `GET /health`、`GET /summary` | summary 为 `5 位好友（3 在线）· 2 个群`；另含 `friends/online/groups/ims/unread` |
| `GET /friends?online=1&q=` | 好友列表（在线优先排序）；兼容 0.1.x 的 `friends` 字段与 `total` |
| `GET /friends/<friend_id>` | 好友详情：`username`、`rights`、`lastSeen`、关联 `sessions` |
| `GET /groups?q=` | 群组列表（名称/章程过滤） |
| `GET /groups/<group_id>` | 群组详情：`members/role/openJoin/charter/fee/sessions` |
| `GET /ims?kind=direct|group&unread=1` | IM 会话列表（按最近消息时间倒序），含 `lastMessage` 与未读合计 |
| `GET /ims/<session_id>` | 单条会话摘要 |

错误：`404 unknown_friend / unknown_group / unknown_session`，`400 bad_query`（`online`/`unread` 仅接受 0/1），非 GET `405 method_not_allowed`。

## 数据

数据目录 `$WV_EXT_DATA_DIR`（宿主注入 `ext-data/social`），文件 `social.sqlite3`，首次启动自动播种且重启不重复写入。

## 测试

```bash
python3 extensions/social/tests/test_social.py        # 12 tests, OK
```