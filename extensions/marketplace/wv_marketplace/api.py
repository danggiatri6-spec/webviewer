"""HTTP surface of the marketplace extension (mounted at /ext/marketplace)."""
from __future__ import annotations

from typing import Optional

from wv_ext import ExtensionApp, bad_request

from .service import MarketplaceService


def _price(raw: Optional[str], name: str) -> Optional[int]:
    if raw is None or raw == "":
        return None
    try:
        value = int(raw)
    except ValueError:
        raise bad_request("bad_" + name, f"{name} must be an integer")
    if value < 0:
        raise bad_request("bad_" + name, f"{name} must be >= 0")
    return value


def build_app(service: MarketplaceService, version: str, ext_id: str = "marketplace") -> ExtensionApp:
    app = ExtensionApp(ext_id, version, service)

    @app.get("/listings")
    def listings(req):
        return service.listings(
            q=req.q("q"),
            max_price=_price(req.q("maxPrice"), "maxPrice"),
            min_price=_price(req.q("minPrice"), "minPrice"),
            sort=req.q("sort"),
            category=req.q("category"),
            status=req.q("status"),
        )

    @app.get("/listings/<listing_id>")
    def listing(req, listing_id):
        return service.listing(listing_id)

    @app.get("/orders")
    def orders(req):
        return service.orders(
            status=req.q("status"), mode=req.q("mode"), listing_id=req.q("listingId"), buyer=req.q("buyer"),
        )

    @app.get("/orders/<order_id>")
    def order(req, order_id):
        return service.order(order_id)

    # ---- write API (sandbox only; host proxies POST /ext/marketplace/*) ----
    @app.get("/wallet")
    def wallet(req):
        return service.wallet()

    @app.post("/orders")
    def place_order(req):
        body = req.json_body()
        from wv_ext import Response
        return Response(service.place_order(body), status=201)

    @app.post("/orders/<order_id>/deliver")
    def deliver_order(req, order_id):
        return service.deliver_order(order_id)

    @app.post("/orders/<order_id>/cancel")
    def cancel_order(req, order_id):
        return service.cancel_order(order_id)

    @app.get("/deliveries")
    def deliveries(req):
        return service.deliveries(status=req.q("status"), order_id=req.q("orderId"), mode=req.q("mode"))

    @app.get("/deliveries/<delivery_id>")
    def delivery(req, delivery_id):
        return service.delivery(delivery_id)

    return app