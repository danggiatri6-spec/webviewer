# marketplace — SL Marketplace 扩展（0.3.0：浏览 + 沙盒下单/扣款/投递）

按 SL 实际投递模型建模：**下单（order）→ 扣款（payment_ref / sandbox 钱包）→ Direct Delivery 投递到库存 `Received Items`（delivery）**。订单与投递记录都带 `mode` 字段区分 `sandbox`（演示钱包）与 `live`（真实 SL 交易，表结构已留好，目前写接口对 live 返回 `400 live_mode_unavailable`）。

## 目录结构

```
extensions/marketplace/
├── manifest.json             # id=marketplace, version=0.3.0, autostart=false
├── main.py                   # 薄入口
├── wv_marketplace/
│   ├── model.py              # Listing / Order（状态机 ORDER_FLOW + transition）/ Delivery（mark_delivered / mark_failed）/ SandboxWallet
│   ├── seed.py               # 5 件挂牌、3 笔 sandbox 订单（2 已投递 / 1 已扣款待投递）、3 条 DD 记录、钱包 L$5000
│   ├── store.py              # SQLite marketplace.sqlite3（listings / orders / deliveries / wallet，带 CHECK 与 FK）
│   ├── service.py            # 查询 + 写流程 place_order / deliver_order / cancel_order / wallet
│   └── api.py                # HTTP 路由（GET 查询 + POST 写）
└── tests/test_marketplace.py # 29 个单测（模型 + 状态机 + SQLite 约束 + 写流程 + API）
```

## 数据模型（对齐 Direct Delivery）

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| `listings` | `price`(L$)、`seller`、`rating`、`category`、`status`(active/unlisted)、`delivery_method`(direct_delivery/legacy_box) | 挂牌目录 |
| `orders` | `listing_id`、`quantity`、`unit_price`、`status`、`mode`、`payment_ref`、`created_at`、`paid_at`、`delivered_at` | 订单；`totalPrice = quantity × unitPrice` |
| `deliveries` | `order_id`、`listing_id`、`recipient`、`method`、`folder`(默认 `Received Items`)、`mode`、`status`(queued/delivered/failed)、`attempts`、`inventory_item_id`、`error`、`delivered_at` | Direct Delivery 记录；成功后写入新库存物品 UUID |
| `wallet` | `balance`、`currency` | 本扩展持有的沙盒 L$ 钱包（初始 L$5000），扣款/退款都走它 |

订单状态机 `ORDER_FLOW`：`pending → paid | cancelled`；`paid → delivering | delivered | failed | cancelled`；`delivering → delivered | failed`；`delivered / failed / cancelled` 为终态。`Order.transition()` 在 `paid` 时记录 `paid_at` 与 `payment_ref`（sandbox 自动生成 `sandbox-pay-…`，live 必须显式传交易号），`delivered` 时记录 `delivered_at`。

DB 层护栏：`mode` / `status` / `method` 的 `CHECK` 约束、数量与价格非负、`deliveries.order_id` 外键、`wallet.balance >= 0`。

## HTTP API

只读查询（GET）：

| 方法与路径 | 说明 |
| --- | --- |
| `GET /health`、`GET /summary` | summary 为 `5 件挂牌 · L$180–L$1600 · 3 笔订单（2 已投递）`；另含 `listings/minPrice/maxPrice/orders/deliveredOrders/paidOrders/sandboxOrders/liveOrders/deliveries/queuedDeliveries/sandboxBalance` |
| `GET /listings?q=&minPrice=&maxPrice=&category=&status=&sort=` | 目录过滤；`sort` ∈ `price_asc/price_desc/rating_desc/title_asc/newest`；错误码 `bad_sort`、`bad_maxPrice`、`bad_minPrice` |
| `GET /listings/<id>` | 挂牌详情 + `orderIds` + `deliveredCount` |
| `GET /orders?status=&mode=&listingId=&buyer=` | 订单列表（新→旧），含 `listingTitle`、`deliveries` 与 `grossTotal` |
| `GET /orders/<id>` | 订单详情：金额、`paidAt/deliveredAt/paymentRef`、`sandbox` 与投递记录 |
| `GET /deliveries?status=&orderId=&mode=` | Direct Delivery 记录（默认 `folder=Received Items`） |
| `GET /deliveries/<id>` | 单条投递详情 |
| `GET /wallet` | 沙盒钱包 `{currency:"L$", balance, mode:"sandbox"}` |

写接口（POST，由宿主 `POST /ext/marketplace/...` 反向代理；仅 sandbox）：

| 方法与路径 | 请求体 / 行为 | 状态码 |
| --- | --- | --- |
| `POST /orders` | `{listingId, quantity?=1, buyer?="sandbox.buyer", mode?="sandbox"}`：建 pending 订单 → 扣沙盒钱包 → `paid`（生成 `sandbox-pay-…`）→ 建 queued 投递 → 立即投递到 `Received Items`（分配新 `inventoryItemId`）→ `delivered` | `201` 订单详情（含 `deliveries`）；`402 insufficient_funds`；`404 unknown_listing`；`409 listing_unlisted`；`400 bad_listing/bad_quantity/bad_mode/bad_buyer/live_mode_unavailable` |
| `POST /orders/<id>/deliver` | 对 `paid`/`delivering` 订单执行或重试 Direct Delivery（`failed` 投递会重试，`attempts+1`）；已 `delivered` 幂等返回 | `200`；`404 unknown_order`；`409 order_not_deliverable`（pending/cancelled/failed） |
| `POST /orders/<id>/cancel` | 取消 `pending`/`paid` 订单：已扣款的足额退回沙盒钱包，`queued` 投递标记 `failed`（`error="order cancelled"`）；已 `cancelled` 幂等不重复退款 | `200`；`404 unknown_order`；`409 order_not_cancellable`（delivered/delivering/failed） |

写流程统一在服务层 `RLock` 内串行执行并即时落库（WAL），进程中途被杀时最坏留下 `paid`/`queued` 状态，可由 `POST /orders/<id>/deliver` 续投或 `cancel` 退款。`mode=live` 目前一律 `400 live_mode_unavailable`，等接入真实 SL 会话后在同一张表上放开。

## 数据

`$WV_EXT_DATA_DIR/marketplace.sqlite3`（宿主注入 `ext-data/marketplace`），WAL 模式；首次启动播种，重启不重复写入。外键约束为连接级开关（`PRAGMA foreign_keys=ON`）。

## 测试

```bash
python3 extensions/marketplace/tests/test_marketplace.py        # 29 tests, OK
```