"""Read the text of a Meijer store receipt."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal

from family_finance_os.collectors.orders import Item, Order, Tender

MONEY = r"\d[\d,]*\.\d{2}"
ITEM = re.compile(rf"^\*?(\d{{4,14}})\s+(\S.*?)\s+({MONEY})(-?)\s*([+A-Z ]*)$")
ITEM_NO_PRICE = re.compile(r"^\*(\d{4,14})\s+(\S.*)$")
SALE_PRICE = re.compile(rf"^was\s+{MONEY}\s+now\s+({MONEY})(-?)\s*([+A-Z ]*)$", re.I)
DEPARTMENT = re.compile(r"^[A-Z][A-Z&/' -]+$")
TENDER = re.compile(rf"^(.+?)\s+TENDER\s+({MONEY})(-?)$")
CARD = re.compile(r"^[X*]{4,}(\d{4})\b")
TRANSACTION = re.compile(r"Tx:\s*(\d+).*?Tm:\s*(\d+)\s+St:\s*(\d+)")


class ReceiptFormatError(ValueError):
    """The text is not a receipt this reader understands."""


def _money(digits: str, minus: str = "") -> Decimal:
    value = Decimal(digits.replace(",", ""))
    return -value if minus else value


def _flags(text: str) -> dict[str, bool]:
    letters = set(text.replace("+", "").replace(" ", ""))
    return {"taxable": "T" in letters, "food": "F" in letters}


def parse_receipt(text: str) -> Order:
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]

    items: list[Item] = []
    tenders: list[Tender] = []
    unread: list[str] = []
    department = None
    waiting: tuple[str, str] | None = None  # a sale item whose price is on the next line
    purchased_on = total = count = transaction = None
    tax = Decimal("0.00")
    section = "header"

    for line in lines:
        if found := TRANSACTION.search(line):
            transaction = found
        if found := re.match(r"^NUMBER OF ITEMS (\d+)$", line):
            count = int(found[1])
            section = "done"
            continue

        if section == "header":
            if purchased_on is None and (found := re.match(r"^(\d\d/\d\d/\d\d)\b", line)):
                purchased_on = datetime.strptime(found[1], "%m/%d/%y").date()
            if DEPARTMENT.match(line):
                department = line
            if ITEM.match(line) or ITEM_NO_PRICE.match(line):
                section = "items"

        if section == "items":
            if line == "TOTAL" or re.match(r"^(mPerks #|TOTAL |SUBTOTAL)", line, re.I):
                section = "totals"
            elif waiting and (found := SALE_PRICE.match(line)):
                items.append(
                    Item(waiting[1], _money(found[1], found[2]), 1, waiting[0], department, **_flags(found[3]))
                )
                waiting = None
                continue
            elif found := ITEM.match(line):
                items.append(
                    Item(found[2], _money(found[3], found[4]), 1, found[1], department, **_flags(found[5]))
                )
                continue
            elif found := ITEM_NO_PRICE.match(line):
                if waiting:
                    unread.append(" ".join(waiting))
                waiting = (found[1], found[2])
                continue
            elif DEPARTMENT.match(line):
                department = line
                continue
            else:
                unread.append(line)
                continue

        if section == "totals":
            if line == "PAYMENTS":
                section = "payments"
            elif found := re.match(rf"^TOTAL TAX ({MONEY})(-?)$", line):
                tax = _money(found[1], found[2])
            elif found := re.match(rf"^TOTAL ({MONEY})(-?)$", line):
                total = _money(found[1], found[2])
        elif section == "payments":
            if found := TENDER.match(line):
                tenders.append(Tender(found[1].strip(), _money(found[2], found[3])))
            elif tenders and tenders[-1].last4 is None and (found := CARD.match(line)):
                tenders[-1].last4 = found[1]
            elif found := re.match(rf"^CHANGE(?: DUE)? ({MONEY})$", line):
                tenders.append(Tender("CHANGE", -_money(found[1])))

    if waiting:
        unread.append(" ".join(waiting))
    missing = [
        name
        for name, value in (("date", purchased_on), ("total", total), ("transaction", transaction))
        if value is None
    ]
    if missing:
        raise ReceiptFormatError(f"receipt has no {', '.join(missing)}")

    return Order(
        source="meijer_store",
        order_id=f"{transaction[3]}-{transaction[2]}-{transaction[1]}-{purchased_on:%Y%m%d}",
        purchased_on=purchased_on,
        total=total,
        items=items,
        tenders=tenders,
        tax=tax,
        stated_item_count=count,
        unread_lines=unread,
    )
