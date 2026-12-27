"""Marketplace value objects: Listing, Order, Delivery + state transition rules."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

MONEY_MAX = 999_999
MONEY_MIN = 0
QTY_MAX = 100
CURRENCY = "L$"
RATING_MAX = 5.0

TRANSACTION_MODES = ("sandbox", "live")          # sandbox = demo wallet, live = real SL session
LISTING_STATUSES = ("active", "unlisted")
DELIVERY_METHODS = ("direct_delivery", "legacy_box")  # SL Direct Delivery is the default
ORDER_STATUSES = ("pending", "paid", "delivering", "delivered", "failed", "cancelled")
DELIVERY_STATUSES = ("queued", "delivered", "failed")
RECEIVED_ITEMS_FOLDER = "Received Items"          # SL inventory folder that receives DD items

# place order -> pay -> deliver -> done (or fail/cancel on the way)
ORDER_FLOW = {
    "pending": {"paid", "cancelled"},
    "paid": {"delivering", "delivered", "failed", "cancelled"},
    "delivering": {"delivered", "failed"},
    "delivered": set(),
    "failed": set(),
    "cancelled": set(),
}

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class ValidationError(ValueError):
    pass


class InsufficientFunds(ValidationError):
    """Sandbox wallet cannot cover an order total."""

    def __init__(self, balance: int, required: int):
        super().__init__(f"insufficient funds: balance L${balance}, required L${required}")
        self.balance = balance
        self.required = required


WALLET_MAX = 10_000_000
WALLET_STARTING_BALANCE = 5000


@dataclass
class SandboxWallet:
    """Demo L$ wallet owned by the marketplace sidecar (mode=sandbox only)."""

    balance: int = WALLET_STARTING_BALANCE
    currency: str = CURRENCY

    def validate(self) -> None:
        if isinstance(self.balance, bool) or not isinstance(self.balance, int) or not (0 <= self.balance <= WALLET_MAX):
            raise ValidationError(f"wallet.balance must be within [0, {WALLET_MAX}]")
        if self.currency != CURRENCY:
            raise ValidationError(f"wallet.currency must be {CURRENCY}")

    def debit(self, amount: int) -> None:
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise ValidationError("debit amount must be a non-negative integer")
        if amount > self.balance:
            raise InsufficientFunds(self.balance, amount)
        self.balance -= amount

    def credit(self, amount: int) -> None:
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise ValidationError("credit amount must be a non-negative integer")
        if self.balance + amount > WALLET_MAX:
            raise ValidationError("wallet balance overflow")
        self.balance += amount

    def to_dict(self) -> dict:
        return {"currency": self.currency, "balance": self.balance, "mode": "sandbox"}


def _is_uuid(value: str) -> bool:
    return isinstance(value, str) and bool(_UUID_RE.match(value))


def _text(value: str, name: str, limit: int, allow_empty: bool) -> None:
    if not isinstance(value, str):
        raise ValidationError(f"{name} must be a string")
    if not allow_empty and not value.strip():
        raise ValidationError(f"{name} must not be empty")
    if len(value.encode("utf-8")) > limit:
        raise ValidationError(f"{name} exceeds {limit} bytes")


def _money(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < MONEY_MIN or value > MONEY_MAX:
        raise ValidationError(f"{name} must be an integer within [0, {MONEY_MAX}]")


@dataclass
class Listing:
    """A Marketplace listing (what the browse/search pane shows)."""

    id: str
    title: str
    price: int
    seller: str
    rating: float = 0.0
    currency: str = CURRENCY
    category: str = "general"
    status: str = "active"
    delivery_method: str = "direct_delivery"
    description: str = ""
    created_at: int = 0

    def validate(self) -> None:
        if not _is_uuid(self.id):
            raise ValidationError("listing.id must be a UUID")
        _text(self.title, "listing.title", 127, allow_empty=False)
        _money(self.price, "listing.price")
        _text(self.seller, "listing.seller", 63, allow_empty=False)
        _text(self.category, "listing.category", 31, allow_empty=False)
        _text(self.description, "listing.description", 1024, allow_empty=True)
        if self.currency != CURRENCY:
            raise ValidationError(f"listing.currency must be {CURRENCY}")
        if isinstance(self.rating, bool) or not isinstance(self.rating, (int, float)) or not (0.0 <= float(self.rating) <= RATING_MAX):
            raise ValidationError(f"listing.rating must be within [0, {RATING_MAX}]")
        if self.status not in LISTING_STATUSES:
            raise ValidationError(f"listing.status must be one of {LISTING_STATUSES}")
        if self.delivery_method not in DELIVERY_METHODS:
            raise ValidationError(f"listing.deliveryMethod must be one of {DELIVERY_METHODS}")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "price": self.price,
            "currency": self.currency,
            "seller": self.seller,
            "rating": self.rating,
            "category": self.category,
            "status": self.status,
            "deliveryMethod": self.delivery_method,
            "description": self.description,
            "createdAt": self.created_at,
        }


@dataclass
class Order:
    """Place order -> charge (paid) -> Direct Delivery -> delivered."""

    id: str
    listing_id: str
    buyer: str
    quantity: int
    unit_price: int
    status: str = "pending"
    mode: str = "sandbox"
    payment_ref: str = ""
    created_at: int = 0
    paid_at: int = 0
    delivered_at: int = 0
    currency: str = CURRENCY

    @property
    def total_price(self) -> int:
        return self.quantity * self.unit_price

    @property
    def is_sandbox(self) -> bool:
        return self.mode == "sandbox"

    def validate(self) -> None:
        if not _is_uuid(self.id):
            raise ValidationError("order.id must be a UUID")
        if not _is_uuid(self.listing_id):
            raise ValidationError("order.listingId must be a UUID")
        _text(self.buyer, "order.buyer", 63, allow_empty=False)
        if isinstance(self.quantity, bool) or not isinstance(self.quantity, int) or not (1 <= self.quantity <= QTY_MAX):
            raise ValidationError(f"order.quantity must be within [1, {QTY_MAX}]")
        _money(self.unit_price, "order.unitPrice")
        if self.total_price > MONEY_MAX:
            raise ValidationError("order total exceeds limit")
        if self.currency != CURRENCY:
            raise ValidationError(f"order.currency must be {CURRENCY}")
        if self.status not in ORDER_STATUSES:
            raise ValidationError(f"order.status must be one of {ORDER_STATUSES}")
        if self.mode not in TRANSACTION_MODES:
            raise ValidationError(f"order.mode must be one of {TRANSACTION_MODES}")
        if self.status in ("paid", "delivering", "delivered", "failed") and self.paid_at <= 0:
            raise ValidationError("paid order requires paidAt")
        if self.status == "delivered" and self.delivered_at <= 0:
            raise ValidationError("delivered order requires deliveredAt")
        if self.mode == "sandbox" and self.payment_ref and not self.payment_ref.startswith("sandbox-"):
            raise ValidationError("sandbox payment_ref must start with 'sandbox-'")

    def transition(self, to: str, now: int, payment_ref: Optional[str] = None) -> None:
        if to not in ORDER_FLOW.get(self.status, set()):
            raise ValidationError(f"illegal order transition: {self.status} -> {to}")
        if to == "paid":
            ref = self.payment_ref if payment_ref is None else payment_ref
            if self.mode == "sandbox" and not ref:
                ref = f"sandbox-pay-{self.id[-6:]}"
            if not ref:
                raise ValidationError("paid transition requires payment_ref")
            self.payment_ref = ref
            self.paid_at = int(now)
        elif to == "delivered":
            self.delivered_at = int(now)
        self.status = to

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "listingId": self.listing_id,
            "buyer": self.buyer,
            "quantity": self.quantity,
            "unitPrice": self.unit_price,
            "totalPrice": self.total_price,
            "currency": self.currency,
            "status": self.status,
            "mode": self.mode,
            "sandbox": self.is_sandbox,
            "paymentRef": self.payment_ref,
            "createdAt": self.created_at,
            "paidAt": self.paid_at,
            "deliveredAt": self.delivered_at,
        }


@dataclass
class Delivery:
    """One Direct Delivery attempt: copies the purchased item to Received Items."""

    id: str
    order_id: str
    listing_id: str
    recipient: str
    method: str = "direct_delivery"
    folder: str = RECEIVED_ITEMS_FOLDER
    mode: str = "sandbox"
    status: str = "queued"
    attempts: int = 0
    inventory_item_id: str = ""
    inventory_synced: bool = False
    inventory_error: str = ""
    error: str = ""
    created_at: int = 0
    delivered_at: int = 0

    def validate(self) -> None:
        if not _is_uuid(self.id):
            raise ValidationError("delivery.id must be a UUID")
        if not _is_uuid(self.order_id):
            raise ValidationError("delivery.orderId must be a UUID")
        if not _is_uuid(self.listing_id):
            raise ValidationError("delivery.listingId must be a UUID")
        _text(self.recipient, "delivery.recipient", 63, allow_empty=False)
        _text(self.folder, "delivery.folder", 63, allow_empty=False)
        _text(self.error, "delivery.error", 254, allow_empty=True)
        _text(self.inventory_error, "delivery.inventoryError", 254, allow_empty=True)
        if not isinstance(self.inventory_synced, bool):
            raise ValidationError("delivery.inventory_synced must be a bool")
        if self.method not in DELIVERY_METHODS:
            raise ValidationError(f"delivery.method must be one of {DELIVERY_METHODS}")
        if self.status not in DELIVERY_STATUSES:
            raise ValidationError(f"delivery.status must be one of {DELIVERY_STATUSES}")
        if self.mode not in TRANSACTION_MODES:
            raise ValidationError(f"delivery.mode must be one of {TRANSACTION_MODES}")
        if self.status == "delivered":
            if not _is_uuid(self.inventory_item_id):
                raise ValidationError("delivered delivery requires inventory_item_id UUID")
            if self.delivered_at <= 0:
                raise ValidationError("delivered delivery requires deliveredAt")
        if self.status == "failed" and not self.error:
            raise ValidationError("failed delivery requires error text")
        if self.attempts < 0:
            raise ValidationError("delivery.attempts must be >= 0")

    def mark_delivered(self, now: int, inventory_item_id: str) -> None:
        if self.status == "delivered":
            raise ValidationError("delivery already completed")
        if not _is_uuid(inventory_item_id):
            raise ValidationError("inventory_item_id must be a UUID")
        self.status = "delivered"
        self.inventory_item_id = inventory_item_id
        self.inventory_synced = False
        self.inventory_error = ""
        self.error = ""
        self.delivered_at = int(now)
        self.attempts += 1

    def mark_inventory_synced(self, ok: bool, error: str = "") -> None:
        """Record whether the delivered item reached the inventory Received Items folder."""
        if self.status != "delivered":
            raise ValidationError("only delivered items can be synced to inventory")
        self.inventory_synced = bool(ok)
        self.inventory_error = "" if ok else (error or "inventory sync failed")[:254]

    def mark_failed(self, now: int, error: str) -> None:
        if self.status == "delivered":
            raise ValidationError("delivery already completed")
        if not error or not error.strip():
            raise ValidationError("error text is required")
        self.status = "failed"
        self.error = error.strip()
        self.attempts += 1

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "orderId": self.order_id,
            "listingId": self.listing_id,
            "recipient": self.recipient,
            "method": self.method,
            "folder": self.folder,
            "mode": self.mode,
            "sandbox": self.mode == "sandbox",
            "status": self.status,
            "attempts": self.attempts,
            "inventoryItemId": self.inventory_item_id,
            "inventorySynced": self.inventory_synced,
            "inventoryError": self.inventory_error,
            "error": self.error,
            "createdAt": self.created_at,
            "deliveredAt": self.delivered_at,
        }