"""wv_marketplace — SL Marketplace listings, orders and Direct Delivery records.

Aligned with Second Life's marketplace fulfilment flow:

    listing (active / unlisted)
        │  place order            order: pending
        ▼  charge buyer (L$)      order: paid          payment_ref recorded
    deliver via Direct Delivery  order: delivering → deliveries row: queued
        ▼  item copied to avatar order: delivered     deliveries row: delivered
           "Received Items"      (inventory_item_id = new item in inventory)

Every order and delivery carries `mode`:
    sandbox — simulated L$/delivery used by the webviewer demo wallet
    live    — reserved for a real SL session (same columns, real payment_ref /
              inventory_item_id), so switching sources needs no schema rewrite.
"""

__all__ = ["model", "seed", "store", "service", "api"]