"""Read the text of a Meijer.com order page."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal

from family_finance_os.collectors.orders import ZERO, Item, Order, Tender

MONEY = re.compile(r"^(-?)\$([\d,]+\.\d{2})$")
QUANTITY = re.compile(r"^(\d+) at \$[\d,.]+ ea$")
BY_WEIGHT = re.compile(r"^\$[\d,.]+ ?/ ?lb\b")


class OrderPageError(ValueError):
    """The text is not an order page this reader understands."""


def _money(line: str) -> Decimal | None:
    if line.upper() == "FREE":
        return ZERO
    found = MONEY.match(line)
    return Decimal(found[1] + found[2].replace(",", "")) if found else None


def _read_items(lines: list[str]) -> tuple[list[Item], list[str]]:
    items, unread = [], []
    starts = [i for i, line in enumerate(lines) if QUANTITY.match(line) or BY_WEIGHT.match(line)]
    for position, start in enumerate(starts):
        end = starts[position + 1] if position + 1 < len(starts) else len(lines)
        name = lines[start - 1] if start else "unnamed item"
        amount = next((value for line in lines[start + 1 : end] if (value := _money(line)) is not None), None)
        if amount is None:
            unread.append(name)
            continue
        counted = QUANTITY.match(lines[start])
        items.append(Item(name, amount, int(counted[1]) if counted else 1))
    return items, unread


def parse_order_page(text: str) -> Order:
    lines = [line for raw in text.splitlines() if (line := re.sub(r"\s+", " ", raw).strip())]
    number = next((m[1] for line in lines if (m := re.match(r"^(?:Delivery|Pickup|Order) #(\d+)$", line))), None)
    summary = next((i for i, line in enumerate(lines) if line == "Order Summary"), None)
    first = next((i for i, line in enumerate(lines) if re.match(r"^\d+ items?$", line)), None)
    if number is None or summary is None or first is None:
        raise OrderPageError("order number, items or summary not found")
    # Replaced and unavailable items are listed before this point and were not charged.
    items, unread = _read_items(lines[first + 1 : summary])

    ordered = count = total = None
    amounts: dict[str, Decimal] = {}
    tenders: list[Tender] = []
    tail = lines[summary + 1 :]
    index = 0
    while index < len(tail):
        line = tail[index]
        following = _money(tail[index + 1]) if index + 1 < len(tail) else None
        if found := re.match(r"^Ordered \w+, (\w+ \d+, \d{4})\b", line):
            ordered = datetime.strptime(found[1], "%b %d, %Y").date()
        elif found := re.match(r"^Item Total \((\d+) Items?\)$", line):
            count = int(found[1])
            line = "Item Total"
        if total is None and following is not None:
            if line == "Order Total":
                total = following
            else:
                amounts[line] = following
            index += 2
            continue
        # After the total, each payment reads: amount, card, number, what it paid for.
        if total is not None and (paid := _money(line)) is not None:
            end = next((i for i in range(index + 1, len(tail)) if tail[i] in ("Order Total", "Tip Total")), None)
            if end is None:
                unread.append(f"payment of {paid}")
            else:
                words = tail[index + 1 : end]
                last4 = next((m[1] for word in words if (m := re.search(r"\*+ ?(\d{4})$", word))), None)
                tenders.append(Tender(words[0] if words else "unknown", paid, last4))
                index = end
        index += 1

    if ordered is None or total is None or "Item Total" not in amounts:
        raise OrderPageError("order date or totals not found")

    tip = amounts.pop("Tip (Charged Separately)", ZERO)
    goods = amounts.pop("Item Total")
    saved = abs(amounts.pop("Savings", ZERO))
    extra = amounts.pop("Taxes & Fees", ZERO)
    tax = amounts.pop("Estimated Taxes", amounts.pop("Taxes", ZERO))
    deposits = sum((amounts.pop(name) for name in list(amounts) if "Deposit" in name), ZERO)
    fees = sum((amounts.pop(name) for name in list(amounts) if name.endswith("Fee")), ZERO)
    unread.extend(f"{name} {value}" for name, value in amounts.items())
    charges = tax + deposits + fees + tip
    charged = goods - saved + charges
    # The page counts a separate tip in both figures; allow for either way.
    if extra not in (charges, charges - tip):
        unread.append(f"taxes and fees {extra}")
    if total not in (charged, charged - tip):
        unread.append(f"order total {total}")
    # Most savings are already in the item prices. What is left came off the whole
    # order, and can never be negative or more than the savings the page states.
    left = sum((item.amount for item in items), ZERO) - (goods - saved)
    return Order(
        source="meijer_online",
        order_id=number,
        purchased_on=ordered,
        total=charged,
        items=items,
        tenders=tenders,
        tax=tax,
        deposits=deposits,
        fees=fees,
        tip=tip,
        savings=left if ZERO <= left <= saved else ZERO,
        stated_item_count=count,
        unread_lines=unread,
    )
