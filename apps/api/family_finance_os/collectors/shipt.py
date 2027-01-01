"""Read the order details that Shipt's own order page loads."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

from family_finance_os.collectors.orders import CENT, ZERO, Item, Order, Tender


def _cents(value: Any) -> Decimal:
    return Decimal(str(value).replace("$", "").replace(",", "")).quantize(CENT)


def parse_order(raw: dict[str, Any], food_field: Optional[str] = None) -> Order:
    """food_field names the product field, if any, that marks an item as food."""
    when = raw.get("delivered_at") or raw["created_at"]
    # Seconds can carry nine digits, which fromisoformat refuses.
    day = datetime.fromisoformat(when[:19] + "+00:00").astimezone().date()
    stated = {row["key"]: _cents(row["value"]) for row in raw["display_values"]}
    unread: list[str] = []

    items = []
    for line in raw["order_lines"]:
        if line["not_found"] or not line["actual_qty"]:
            continue
        product = line.get("actual_product") or line["requested_product"]
        quantity = line["actual_qty"]
        whole = int(quantity) if float(quantity).is_integer() else 1  # sold by weight
        name = " ".join(part for part in (product.get("brandName"), product["name"]) if part)
        items.append(
            Item(name, _cents(line["actual_total"]), whole, str(product["id"]), food=product.get(food_field) if food_field else None)
        )

    total, tip = stated.pop("total"), stated.pop("tip", ZERO)
    subtotal = stated.pop("subtotal")
    if subtotal != sum((item.amount for item in items), ZERO):
        unread.append(f"subtotal {subtotal}")
    tax, savings = stated.pop("tax", ZERO), abs(stated.pop("savings", ZERO))
    deposits = sum((stated.pop(key) for key in list(stated) if "deposit" in key), ZERO)
    fees = sum((stated.pop(key) for key in list(stated) if key.endswith("fee")), ZERO)
    unread.extend(f"{key} {value}" for key, value in stated.items() if value)

    tenders = [
        Tender(method["display_brand"], _cents(method["chargeable_amount_total"]), method["last_4_digits"])
        for method in raw["payment_methods"]
        if method["chargeable_amount_total"]
    ]
    # The tip is its own charge, which the payment list leaves out. It goes on the
    # card that covers whatever the fixed payments do not.
    if tip and total - sum((t.amount for t in tenders), ZERO) == tip:
        card = next((m for m in raw["payment_methods"] if m["payment_type"] == "dynamic"), None)
        if card:
            tenders.append(Tender(card["display_brand"], tip, card["last_4_digits"]))

    return Order(
        source="shipt",
        order_id=str(raw["id"]),
        purchased_on=day,
        total=total,
        items=items,
        tenders=tenders,
        tax=tax,
        deposits=deposits,
        fees=fees,
        tip=tip,
        savings=savings,
        unread_lines=unread,
    )
