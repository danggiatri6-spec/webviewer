"""Default Marketplace seed: 5 listings, 3 sandbox orders, 3 Direct Delivery records.

Prices follow the store catalogue: skins bundle 1600, skin pack 560, shape pack
360, lipstick 180, hammock 240 (L$).
"""
from __future__ import annotations

from typing import List, Tuple

from .model import RECEIVED_ITEMS_FOLDER, WALLET_STARTING_BALANCE, Delivery, Listing, Order, SandboxWallet

LISTING_IDS = [
    "b2000000-0000-4000-8000-000000000001",
    "b2000000-0000-4000-8000-000000000002",
    "b2000000-0000-4000-8000-000000000003",
    "b2000000-0000-4000-8000-000000000004",
    "b2000000-0000-4000-8000-000000000005",
]
ORDER_IDS = [
    "0d000000-0000-4000-8000-000000000001",
    "0d000000-0000-4000-8000-000000000002",
    "0d000000-0000-4000-8000-000000000003",
]
DELIVERY_IDS = [
    "de100000-0000-4000-8000-000000000001",
    "de100000-0000-4000-8000-000000000002",
    "de100000-0000-4000-8000-000000000003",
]
# inventory item ids the DD records landed on (a0000000-…-000000000004 is 灯芯绒外套 etc.)
DELIVERED_ITEM_IDS = [
    "a0000000-0000-4000-8000-000000000047",
    "a0000000-0000-4000-8000-000000000048",
]

BUYER = "sandbox.buyer"
BASE_TIME = 1766970000


def default_listings() -> List[Listing]:
    return [
        Listing(id=LISTING_IDS[0], title="Skins-Bundle-And-Shape", price=1600, seller="Atelier Miku",
                rating=4.8, category="avatars", description="完整角色套装：皮肤 + 身形。", created_at=BASE_TIME),
        Listing(id=LISTING_IDS[1], title="Summer Skin Pack", price=560, seller="Atelier Miku",
                rating=4.6, category="skins", description="夏日主题皮肤包。", created_at=BASE_TIME + 60),
        Listing(id=LISTING_IDS[2], title="Avatar Shape Pack", price=360, seller="Atelier Miku",
                rating=4.7, category="shapes", description="三套预设身形。", created_at=BASE_TIME + 120),
        Listing(id=LISTING_IDS[3], title="Matte Lipstick Set", price=180, seller="Atelier Miku",
                rating=4.9, category="cosmetics", description="哑光口红套装。", created_at=BASE_TIME + 180),
        Listing(id=LISTING_IDS[4], title="Island Hammock", price=240, seller="Driftwood Co.",
                rating=4.5, category="furniture", description="海岛吊床，可坐。", created_at=BASE_TIME + 240),
    ]


def default_orders() -> List[Order]:
    # Order 1: paid + delivered (completed Direct Delivery)
    o1 = Order(id=ORDER_IDS[0], listing_id=LISTING_IDS[3], buyer=BUYER, quantity=1, unit_price=180,
               status="paid", mode="sandbox", payment_ref="sandbox-pay-000001",
               created_at=BASE_TIME + 1000, paid_at=BASE_TIME + 1005)
    o1.transition("delivering", BASE_TIME + 1010)
    o1.transition("delivered", BASE_TIME + 1012)
    # Order 2: paid + delivered
    o2 = Order(id=ORDER_IDS[1], listing_id=LISTING_IDS[2], buyer=BUYER, quantity=1, unit_price=360,
               status="paid", mode="sandbox", payment_ref="sandbox-pay-000002",
               created_at=BASE_TIME + 2000, paid_at=BASE_TIME + 2004)
    o2.transition("delivering", BASE_TIME + 2008)
    o2.transition("delivered", BASE_TIME + 2010)
    # Order 3: charged, waiting for Direct Delivery (delivery row is queued)
    o3 = Order(id=ORDER_IDS[2], listing_id=LISTING_IDS[4], buyer=BUYER, quantity=1, unit_price=240,
               status="paid", mode="sandbox", payment_ref="sandbox-pay-000003",
               created_at=BASE_TIME + 3000, paid_at=BASE_TIME + 3003)
    return [o1, o2, o3]


def default_deliveries(orders: List[Order]) -> List[Delivery]:
    out = []
    for idx in (0, 1):
        order = orders[idx]
        d = Delivery(id=DELIVERY_IDS[idx], order_id=order.id, listing_id=order.listing_id, recipient=BUYER,
                     method="direct_delivery", folder=RECEIVED_ITEMS_FOLDER, mode=order.mode,
                     status="queued", created_at=order.paid_at + 5)
        d.mark_delivered(order.delivered_at, DELIVERED_ITEM_IDS[idx])
        # the two seed deliveries are reflected in inventory's Received Items seed
        d.mark_inventory_synced(True)
        out.append(d)
    # queued delivery for order 3 (paid, not yet delivered)
    out.append(Delivery(id=DELIVERY_IDS[2], order_id=orders[2].id, listing_id=orders[2].listing_id, recipient=BUYER,
                        method="direct_delivery", folder=RECEIVED_ITEMS_FOLDER, mode=orders[2].mode,
                        status="queued", attempts=0, created_at=orders[2].paid_at + 5))
    return out


def default_wallet() -> SandboxWallet:
    """Demo wallet used for 下单 → 扣款; starts at L$5000."""
    return SandboxWallet(balance=WALLET_STARTING_BALANCE)


def default_marketplace() -> Tuple[List[Listing], List[Order], List[Delivery], SandboxWallet]:
    listings = default_listings()
    orders = default_orders()
    deliveries = default_deliveries(orders)
    return listings, orders, deliveries, default_wallet()