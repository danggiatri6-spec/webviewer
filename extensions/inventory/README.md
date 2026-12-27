# inventory — SL 库存目录扩展（0.3.0：重构版 + Received Items 收件箱）

对应 Second Life / Firestorm 的 `llinventory`、`llviewerinventory`、`llviewerinventoryfetch` 三个模块：库存文件夹树、物品、权限位、出售信息、当前穿着（Current Outfit），以及 Direct Delivery 落到 `Received Items`（`LLFolderType::FT_INBOX = 50`）的收货入口。作为 webviewer 可选扩展进程运行，由 `webviewer-host` 拉起 / 杀停，数据落在各自 SQLite 文件里，不污染宿主。

## 目录结构

```
extensions/inventory/
├── manifest.json              # webviewer-ext/1 清单（id=inventory, autostart=false）
├── main.py                    # 薄入口：定位 _sdk、打开 service、注册路由
├── wv_inventory/
│   ├── model.py               # SL 领域模型：Permissions / Category / Item + 枚举校验
│   ├── seed.py                # 默认库存库：16 文件夹（含 Received Items）/ 24 物品 / 5 件穿着
│   ├── store.py               # SQLite 持久化（inventory.sqlite3）
│   ├── service.py             # 业务层：树、文件夹、物品过滤、详情、搜索、worn、ensure_inbox/receive_item
│   └── api.py                 # HTTP 路由（挂在宿主 /ext/inventory 下）
└── tests/test_inventory.py    # 22 个单测（模型 + 服务 + HTTP 契约 + 收货）
```

## 与 SL 源码的对齐

| 领域概念 | SL 头文件 | 说明 |
| --- | --- | --- |
| 权限位 | `indra/llinventory/llpermissionsflags.h` | `PERM_TRANSFER=1<<13`、`PERM_MODIFY=1<<14`、`PERM_COPY=1<<15`、`PERM_MOVE=1<<19` |
| 生效权限 | `llpermissions.cpp` `fix()` | owner=base&owner；everyone=base&everyone&owner 且永不含 modify；nextOwner=base&nextOwner |
| 资产类型 | `indra/llcommon/llassettype.h` | texture 0 … mesh 49, settings 56, material 57, gltf 58, gltf_bin 59 |
| 库存类型 | `llinventorytype.h` | wearable 18, animation 19, gesture 20, mesh 22 … gltf_bin 28 |
| 文件夹类型 | `llfoldertype.h` | root_inventory 8, trash 14, inbox 50（Received Items）, current_outfit 46, outfit 47, my_outfits 48 … |
| 出售 | `llsaleinfo.h` | not / original / copy + L$ 价格 |

## HTTP API

所有接口需宿主注入的 `X-WV-Ext-Token`（直连回环端口缺 token 返回 401）。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /health` | `{ok,id,version,summary}`，summary 为 `16 个文件夹 · 24 件物品 · 5 件穿着中` |
| `GET /summary` | `{id,rootId,folders,items,worn,forSale,text}` |
| `GET /tree` | 从 `root_inventory` 展开的文件夹树，每个节点含直属物品数 `count` |
| `GET /folders/<folder_id>` | 文件夹详情（支持 UUID 或唯一名称，如 `Objects`）：`children`、`items`、`wornIds` |
| `GET /items?q=&folder=&type=&assetType=&worn=1&limit=&offset=` | 物品列表过滤；`total` 为过滤后总数 |
| `GET /items/<item_id>` | 物品详情：`permissions`（五组掩码 + 生效权限）、`rights`、`saleType/price`、`folder`、`worn/slot` |
| `GET /search?q=&limit=` | 跨全库搜名称/描述，`q` 必填 |
| `GET /worn` | 当前穿着：按槽位排序（skin → hair → shirt → pants → shoes），含物品与权限 |

错误返回 `{"error": "<code>", "message": "..."}`：未知文件夹 `404 unknown_folder`、未知物品 `404 unknown_item`、坏参数 `400 bad_query`、非 GET `405 method_not_allowed`。

## 跨扩展收货（`InventoryService.ensure_inbox` / `receive_item`）

不新增 HTTP 路由，供同机侧车（marketplace 的 Direct Delivery 桥）以 Python 调用：

- `ensure_inbox()`：返回 `folderType=inbox` 的 `Received Items` 文件夹（固定 id `f0000000-0000-4000-8000-00000000000f`），旧库缺该文件夹时自动补建（幂等，`__init__` 也会调用）。
- `receive_item(item)`：校验 SL 字段后插入 `items`，`parent_id` 必须是 inbox id（否则 `400 invalid_item`），重复 id 返回 `409 item_exists`，`permissions=None` 时默认给 owner 满权限（`copy/modify/transfer/move`，模仿 SL Direct Delivery 默认权限）；返回物品详情（含 `folder` 与 `receivedAt`）。
- 两个侧车共用同一 SQLite 文件（WAL + `busy_timeout=5000`），即便 inventory 侧车未运行或正在读，写入后下一次查询立即可见。
- 种子 inbox 里预置了 2 件物品（`Matte Lipstick Set`、`Avatar Shape Pack`），对应 marketplace 种子里两笔已投递订单的 `inventory_item_id`（`…0047/0048`）。

## 数据

- 数据目录：`$WV_EXT_DATA_DIR`（宿主为每个扩展创建 `ext-data/<id>`，0700），否则 `$XDG_DATA_HOME/webviewer/ext-data/inventory`，否则 `~/.local/share/webviewer/ext-data/inventory`。
- 文件：`inventory.sqlite3`，表 `meta / categories / items / worn`；首次启动自动播种（`meta.seeded=1`），之后重启不会重复写入。
- 除 `receive_item` 写入的收货记录外，目录数据是演示库，结构按 SL 字段建模，后续接真实 SL 会话时可直接映射 `LLInventoryItem/LLInventoryCategory` 载荷。

## 测试

```bash
python3 extensions/inventory/tests/test_inventory.py        # 22 tests, OK
```