# marketplace — SL Marketplace 扩展（重构版 0.2.0）

只读浏览 SL Marketplace，并按 SL 实际投递模型建模：**下单（order）→ 扣款（paid）→ Direct Delivery 投递到库存 `Received Items`（delivery）**。订单与投递记录都带 `mode` 字段区分 `sandbox`（演示钱包）与 `live`（真实 SL 交易），后续接通真实会话不需要改表结构。

## 目录结构

```
extensions/marketplace/
├── manifest.json             # id=marketplace, autostart=false
├── main.py                   # 薄入口
├── wv_marketplace/
│   ├── model.py              # Listing / Order（含状态机 ORDER_FLOW + transition）/ Delivery（mark_delivered / mark_failed）
│   ├── seed.py               # 5 件挂牌、3 笔 sandbox 订单（2 已投递 / 1 已扣款待投递）、3 条 DD 记录
│   ├── store.py              # SQLite marketplace.sqlite3（listings / orders / deliveries，带 CHECK 与 FK）
│   ├── service.py            # 业务层：过滤 / 排序 / 订单与投递查询
│   └── api.py                # HTTP 路由
└── tests/test_marketplace.py # 17 个单测（模型 + 状态机 + SQLite 约束 + API）
```

## 数据模型（对齐 Direct Delivery）

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| `listings` | `price`(L$)、`seller`、`rating`、`category`、`status`(active/unlisted)、`delivery_method`(direct_delivery/legacy_box) | 挂牌目录 |
| `orders` | `listing_id`、`quantity`、`unit_price`、`status`、`mode`、`payment_ref`、`created_at`、`paid_at`、`delivered_at` | 订单；`totalPrice = quantity × unitPrice` |
| `deliveries` | `order_id`、`listing_id`、`recipient`、`method`、`folder`(默认 `Received Items`)、`mode`、`status`(queued/delivered/failed)、`attempts`、`inventory_item_id`、`error`、`delivered_at` | Direct Delivery 记录；成功后写入库存物品 UUID |

订单状态机 `ORDER_FLOW`：`pending → paid | cancelled`；`paid → delivering | delivered | failed | cancelled`；`delivering → delivered | failed`；`delivered / failed / cancelled` 为终态。`Order.transition()` 在 `paid` 时记录 `paid_at` 与 `payment_ref`（sandbox 自动生成 `sandbox-pay-…`，live 必须显式传交易号），`delivered` 时记录 `delivered_at`。

DB 层护栏：`mode` / `status` / `method` 的 `CHECK` 约束、数量与价格非负、`deliveries.order_id` 外键；`deliveries.status='delivered'` 时模型层要求 `inventory_item_id` 为 UUID 且 `delivered_at > 0`。

## HTTP API

| 方法与路径 | 说明 |
| --- | --- |
| `GET /health`、`GET /summary` | summary 为 `5 件挂牌 · L$180–L$1600 · 3 笔订单（2 已投递）`；另含 `listings/minPrice/maxPrice/orders/deliveredOrders/paidOrders/sandboxOrders/liveOrders/deliveries/queuedDeliveries` |
| `GET /listings?q=&minPrice=&maxPrice=&category=&status=&sort=` | 目录过滤；`sort` ∈ `price_asc/price_desc/rating_desc/title_asc/newest`；错误码 `bad_sort`、`bad_maxPrice`、`bad_minPrice`（兼容 0.1.x） |
| `GET /listings/<id>` | 挂牌详情 + `orderIds` + `deliveredCount` |
| `GET /orders?status=&mode=&listingId=&buyer=` | 订单列表（新→旧），含 `listingTitle`、`deliveries` 与 `grossTotal` |
| `GET /orders/<id>` | 订单详情：金额、`paidAt/deliveredAt/paymentRef`、`sandbox` 与投递记录 |
| `GET /deliveries?status=&orderId=&mode=` | Direct Delivery 记录（默认 `folder=Received Items`） |
| `GET /deliveries/<id>` | 单条投递详情 |

错误：`404 unknown_listing / unknown_order / unknown_delivery`，`400 bad_query`（非法 status/mode），非 GET `405 method_not_allowed`。

## 数据

`$WV_EXT_DATA_DIR/marketplace.sqlite3`（宿主注入 `ext-data/marketplace`），WAL 模式；首次启动播种，重启不重复写入。外键约束为连接级开关（`PRAGMA foreign_keys=ON`）。

## 测试

```bash
python3 extensions/marketplace/tests/test_marketplace.py        # 17 tests, OK
```