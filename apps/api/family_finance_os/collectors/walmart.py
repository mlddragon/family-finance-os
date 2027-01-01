"""Read the order details that Walmart's own order page carries."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Any, Optional

from family_finance_os.collectors.orders import CENT, ZERO, Item, Order, Tender

# Walmart's own top-level departments, by the number in an item's category path.
FOOD = "976759"
DEPARTMENT_NAMES = {
    "3944": "ELECTRONICS",
    "4044": "HOME",
    "4171": "TOYS",
    "2637": "HOUSEHOLD",  # party supplies and gift wrap
    "5427": "BABY",
    "5428": "HOME",
    "5438": "APPAREL",
    "5440": "PETS",
    "976760": "HEALTH",
    "1005862": "PERSONAL CARE",
    "1072864": "HOME",
    "1085632": "CRAFTS",
    "1085666": "PERSONAL CARE",
    "1115193": "HOUSEHOLD",
    "1229749": "HOUSEHOLD",
    "1334134": "CRAFTS",
    "6163033": "PERSONAL CARE",
}
NOT_CHARGED = ("UNAVAILABLE", "CANCELED")
STORE_CREDIT = ("WMTRC", "WMRTC", "GIFTCARD")


def _money(row: Optional[dict[str, Any]]) -> Decimal:
    return Decimal(str((row or {}).get("value") or 0)).quantize(CENT)


def _item(line: dict[str, Any], returned: bool) -> Item:
    product, quantity = line["productInfo"], line["quantity"]
    path = (product.get("categoryPathId") or "").split(":")
    top = path[1] if len(path) > 1 else ""
    return Item(
        name=product["name"],
        amount=_money(line["priceInfo"]["linePrice"]),
        quantity=int(quantity) if quantity and float(quantity).is_integer() else 1,  # else sold by weight
        product_id=product.get("usItemId"),
        department=DEPARTMENT_NAMES.get(top),
        food=True if top == FOOD else None,
        returned=returned,
    )


def _tenders(methods: list[dict[str, Any]], total: Decimal, refund: Decimal) -> tuple[list[Tender], list[str]]:
    found, unknown = [], []
    for method in methods:
        last4 = re.search(r"ending in (\d{4})$", method.get("description") or "", re.I)
        credit = method["paymentType"] == "GIFTCARD" or method["cardType"] in STORE_CREDIT
        tender = Tender(method["cardType"], ZERO, last4[1] if last4 and not credit else None, on_statement=not credit)
        shown = [Decimal(re.sub(r"[$,]", "", text)) for text in method.get("displayValues") or [] if text]
        if shown:
            tender.amount = sum(shown, ZERO)
            found.append(tender)
        else:
            unknown.append(tender)
    unread = []
    left = total + refund - sum((t.amount for t in found), ZERO)
    if left and unknown:  # the page often names the card but not the amount
        cards = [t for t in unknown if t.on_statement] or unknown
        if len(cards) > 1:
            unread.append("paid in several ways, without amounts")
        cards[0].amount = left
        found.append(cards[0])
    if refund:
        card = next((t for t in found if t.on_statement), None)
        found.append(Tender("refund", -refund, card.last4 if card else None, on_statement=card is not None))
    return [t for t in found if t.amount], unread


def parse_order(raw: dict[str, Any]) -> Order:
    """raw is the page's order, plus the payments shown in the order list."""
    order, prices = raw["order"], raw["order"]["priceDetails"]
    items: list[Item] = []
    plain = ZERO  # without add-on services, which Walmart leaves out of the subtotal
    for group in order["groups_2101"]:
        for category in group["categories"]:
            if category["type"] in NOT_CHARGED:
                continue
            returned = category["type"] == "RETURNED"
            for line in category["items"]:
                items.append(_item(line, returned))
                plain += items[-1].amount
                items.extend(_item(extra, returned) for extra in line.get("addOns") or [])

    unread = []
    if (subtotal := _money(prices["subTotal"])) != plain:
        unread.append(f"subtotal {subtotal}, items {plain}")
    total = _money(prices.get("grandTotalWithTips") or prices["grandTotal"])
    refund = -sum((_money(row) for row in prices.get("refund") or []), ZERO)
    fees = sum((_money(row) for row in prices.get("fees") or [] if row["label"] != "Add-on services"), ZERO)
    tenders, unclear = _tenders(raw.get("payments") or order["paymentMethods"], total, refund)
    return Order(
        source="walmart",
        order_id=str(order["id"]),
        purchased_on=date.fromisoformat(order["orderDate"][:10]),
        total=total,
        items=items,
        tenders=tenders,
        tax=_money(prices.get("taxTotal")),
        fees=fees,
        tip=_money(prices.get("driverTip")),
        savings=abs(sum((_money(row) for row in prices.get("discounts") or []), ZERO)),
        refund=refund,
        unread_lines=unread + unclear,
    )


def keep(order: dict[str, Any], payments: Optional[list[dict[str, Any]]]) -> dict[str, Any]:
    """Only what the budget needs: no address, phone, email or driver."""

    def line(item: dict[str, Any]) -> dict[str, Any]:
        product = item["productInfo"]
        return {
            "quantity": item["quantity"],
            "productInfo": {key: product.get(key) for key in ("name", "usItemId", "categoryPathId")},
            "priceInfo": {"linePrice": {"value": ((item.get("priceInfo") or {}).get("linePrice") or {}).get("value")}},
            "addOns": [line(extra) for extra in item.get("addOns") or []],
        }

    def method(row: dict[str, Any]) -> dict[str, Any]:
        text = row.get("description") or ""
        return {
            "cardType": row["cardType"],
            "paymentType": row["paymentType"],
            "description": None if "@" in text else text,  # PayPal shows an email address
            "displayValues": row.get("displayValues"),
        }

    return {
        "order": {
            "id": order["id"],
            "orderDate": order["orderDate"],
            "priceDetails": order["priceDetails"],
            "groups_2101": [
                {
                    "categories": [
                        {"type": c["type"], "items": [line(item) for item in c["items"]]} for c in group["categories"]
                    ]
                }
                for group in order["groups_2101"]
            ],
            "paymentMethods": [method(row) for row in order.get("paymentMethods") or []],
        },
        "payments": [method(row) for row in payments or []],
    }
