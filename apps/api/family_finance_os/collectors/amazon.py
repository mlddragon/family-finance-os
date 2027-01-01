"""Read what the collector noted down from an Amazon order page.

The collector keeps only the order date, the lines that carry an amount, the way
it was paid and the items, so no address or name is ever saved.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

from family_finance_os.collectors.orders import ZERO, Item, Order, Tender

ORDER_ID = r"(?:D\d{2}|\d{3})-\d{7}-\d{7}"
MONEY = re.compile(r"(-?)\s*\$\s*([\d,]+\.\d\d)")
LONG_DATE = re.compile(r"\b([A-Z][a-z]{2,8}) (\d{1,2}), (\d{4})\b")


def money(text: str) -> Optional[Decimal]:
    found = MONEY.search(text)
    if found is None:
        return None
    amount = Decimal(found[2].replace(",", ""))
    return -amount if found[1] else amount


def long_date(text: str) -> Optional[date]:
    for found in LONG_DATE.finditer(text):
        for style in ("%B %d %Y", "%b %d %Y"):
            try:
                return datetime.strptime(" ".join(found.groups()), style).date()
            except ValueError:
                continue
    return None


def summary(lines: list[str]) -> list[tuple[str, Decimal]]:
    """The first order summary on the page, as (label, amount) from subtotal to grand total,
    and a refund total if one follows. The label can sit on the line before its amount."""
    found: list[tuple[str, Decimal]] = []
    label = ""
    before: Optional[Decimal] = None
    started = finished = False
    for line in lines:
        amount = money(line)
        words = MONEY.sub("", line).strip(" :-")
        if words:
            label = words
        if amount is None:
            continue
        repeated, before = amount == before, amount
        if not label:
            # Pages saved earlier can miss the label of a discount. An amount repeated
            # for screen readers is not a second one.
            if started and not finished and amount < 0 and not repeated:
                found.append(("discount", amount))
            continue
        started = started or bool(re.search(r"subtotal", label, re.I))
        if started and (not finished or re.match(r"refund total", label, re.I)):
            found.append((label, amount))
        if started and re.match(r"(grand|order) total", label, re.I):
            finished = True
        label = ""  # a second amount under the same label is the same one, repeated for screen readers
    return found


def parse_order(raw: dict[str, Any]) -> Order:
    day = long_date(raw["placed"])
    if day is None:
        raise ValueError("order date not found")
    items = []
    unread = []
    for row in raw["items"]:
        price = money(row["price"] or "")
        if price is None:
            unread.append("an item without a price")
            continue
        quantity = int(row["quantity"] or 1)
        items.append(Item(row["name"], price * quantity, quantity, row["id"]))

    subtotal: Optional[Decimal] = None
    grand: Optional[Decimal] = None
    tax = fees = savings = credit = refund = ZERO
    for label, amount in summary(raw["lines"]):
        if re.search(r"before tax", label, re.I):
            continue
        if re.search(r"subtotal", label, re.I):
            subtotal = amount
        elif re.match(r"(grand|order) total", label, re.I):
            grand = amount
        elif re.match(r"refund", label, re.I):
            refund += abs(amount)
        elif re.search(r"gift card|reward|points", label, re.I):
            credit += abs(amount)
        elif re.search(r"\btax\b", label, re.I):
            tax += amount
        elif amount < 0:
            savings -= amount
        else:  # shipping, a tip, a recycling fee
            fees += amount
    if grand is None:
        raise ValueError("grand total not found")
    if subtotal is not None and subtotal != sum((item.amount for item in items), ZERO):
        unread.append(f"subtotal {subtotal}, items {sum((item.amount for item in items), ZERO)}")

    cards = sorted(set(raw["cards"]))
    if len(cards) > 1 and grand:
        unread.append("paid with several cards, without amounts")
    last4 = cards[0] if len(cards) == 1 else None
    tenders = [
        Tender("card", grand, last4),
        Tender("gift card or points", credit, on_statement=False),
        Tender("refund", -refund, last4 if grand else None, on_statement=bool(grand)),  # else back to points
    ]
    return Order(
        source="amazon",
        order_id=raw["id"],
        purchased_on=day,
        total=grand + credit - refund,
        items=items,
        tenders=[tender for tender in tenders if tender.amount],
        tax=tax,
        fees=fees,
        savings=savings,
        refund=refund,
        unread_lines=unread,
    )
