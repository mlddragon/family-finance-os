"""Read the text of a Meijer store receipt."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Optional

from family_finance_os.collectors.orders import ZERO, Item, Order, Tender

MONEY = r"-?[\d,]*\.\d{2}"  # amounts under a dollar are printed as .89
FLAGS = r"([+A-Z ]*)"
ITEM = re.compile(rf"^\*?(\d{{3,14}})\s+(\S.*?)\s+({MONEY})\s*{FLAGS}$")
ITEM_NO_PRICE = re.compile(r"^\*?(\d{3,14})\s+(\S.*)$")
COUNTED = re.compile(rf"^(\d+) @ {MONEY}(?: ({MONEY})\s*{FLAGS})?$")
SALE_PRICE = re.compile(rf"^was\s+{MONEY}\s+now\s+({MONEY})\s*{FLAGS}$", re.I)
DISCOUNT = re.compile(rf"^=> .* (-[\d,]*\.\d{{2}})\s*{FLAGS}$")
WEIGHT = re.compile(r"^[\d.]+ lb @ ")  # the price is already on the item's own line
FUEL = re.compile(rf"^[\d.]+ G @ [\d.]+ ({MONEY})\s*{FLAGS}$")
SAVED = re.compile(r"^YOUR TOTAL SAVINGS -([\d,]*\.\d{2})$")
DEPARTMENT = re.compile(r"^[A-Z][A-Z&/' -]+$")
TENDER = re.compile(rf"^(.+?)\s+TENDER\s+({MONEY})$")
CARD = re.compile(r"^[X*]{4,}(\d{4})\b")
TRANSACTION = re.compile(r"Tx:\s*(\d+)(?:.*?Tm:\s*(\d+))?.*?St:\s*(\d+)")


class ReceiptFormatError(ValueError):
    """The text is not a receipt this reader understands."""


def _money(digits: str) -> Decimal:
    return Decimal(digits.replace(",", ""))


def _flags(text: Optional[str]) -> dict[str, bool]:
    # T, CT and NT are taxed; F is food; N is neither.
    letters = set((text or "").replace("+", "").replace(" ", ""))
    return {"taxable": "T" in letters, "food": "F" in letters}


@dataclass
class _Items:
    """Reads the item part, where one item can take several lines."""

    items: list[Item] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)
    department: Optional[str] = None
    deposits: Decimal = ZERO
    deposit_count: int = 0
    savings: Decimal = ZERO
    waiting: Optional[tuple[str, str, int]] = None  # code, name and quantity; price still to come

    def read(self, line: str) -> None:
        if found := ITEM.match(line):
            self.drop_waiting()
            self._add(found[1], found[2], _money(found[3]), 1, found[4])
        elif found := ITEM_NO_PRICE.match(line):
            self.drop_waiting()
            self.waiting = (found[1], found[2], 1)
        elif self.waiting and (found := COUNTED.match(line)):
            code, name, _ = self.waiting
            self.waiting = (code, name, int(found[1]))
            if found[2]:
                self._add(code, name, _money(found[2]), int(found[1]), found[3])
                self.waiting = None
        elif self.waiting and (found := SALE_PRICE.match(line)):
            self._add(*self.waiting[:2], _money(found[1]), self.waiting[2], found[2])
            self.waiting = None
        elif self.items and not self.waiting and (found := DISCOUNT.match(line)):
            self.items[-1].amount += _money(found[1])
        elif found := FUEL.match(line):
            self.items.append(Item("FUEL", _money(found[1]), 1, None, "FUEL", **_flags(found[2])))
        elif found := SAVED.match(line):
            self.savings += _money(found[1])
        elif WEIGHT.match(line) or re.match(r"^[\w ]+ Offer$", line):
            pass
        elif DEPARTMENT.match(line):
            self.department = line
        else:
            self.unread.append(line)

    def _add(self, code: str, name: str, amount: Decimal, quantity: int, flags: Optional[str]) -> None:
        if name.upper() == "DEPOSIT":
            self.deposits += amount
            self.deposit_count += quantity
        elif name.upper() == "BOTTLE REFUND":
            self.deposits += amount
        else:
            self.items.append(Item(name, amount, quantity, code, self.department, **_flags(flags)))

    def drop_waiting(self) -> None:
        if self.waiting:
            self.unread.append(f"{self.waiting[0]} {self.waiting[1]}")
            self.waiting = None


def parse_receipt(text: str) -> Order:
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]

    body = _Items()
    tenders: list[Tender] = []
    purchased_on = total = count = transaction = None
    tax = ZERO
    section = "header"

    for line in lines:
        if found := TRANSACTION.search(line):
            transaction = found
        if found := re.match(r"^NUMBER OF ITEMS (\d+)$", line):
            count = int(found[1])
            section = "done"
            continue

        if section == "header":
            if purchased_on is None:  # the store's address is above the date
                if found := re.match(r"^(\d\d/\d\d/\d\d)\b", line):
                    purchased_on = datetime.strptime(found[1], "%m/%d/%y").date()
                continue
            if ITEM.match(line) or ITEM_NO_PRICE.match(line) or FUEL.match(line):
                section = "items"
            elif DEPARTMENT.match(line):
                body.department = line

        if section == "items":
            if line != "TOTAL" and not re.match(r"^(mPerks #|TOTAL |SUBTOTAL)", line, re.I):
                body.read(line)
                continue
            section = "totals"

        if section == "totals":
            if line == "PAYMENTS":
                section = "payments"
            elif found := re.match(rf"^TOTAL TAX ({MONEY})$", line):
                tax = _money(found[1])
            elif found := re.match(rf"^TOTAL ({MONEY})$", line):
                total = _money(found[1])
        elif section == "payments":
            if found := TENDER.match(line):
                tenders.append(Tender(found[1].strip(), _money(found[2])))
            elif tenders and tenders[-1].last4 is None and (found := CARD.match(line)):
                tenders[-1].last4 = found[1]
            elif found := re.match(rf"^CHANGE(?: DUE)? ({MONEY})$", line):
                tenders.append(Tender("CHANGE", -abs(_money(found[1]))))

    body.drop_waiting()
    missing = [
        name
        for name, value in (("date", purchased_on), ("total", total), ("transaction", transaction))
        if value is None
    ]
    if missing:
        raise ReceiptFormatError(f"receipt has no {', '.join(missing)}")

    return Order(
        source="meijer_store",
        order_id=f"{transaction[3]}-{transaction[2] or 'pump'}-{transaction[1]}-{purchased_on:%Y%m%d}",
        purchased_on=purchased_on,
        total=total,
        items=body.items,
        tenders=tenders,
        tax=tax,
        deposits=body.deposits,
        savings=body.savings,
        # The receipt counts each deposit as an item.
        stated_item_count=None if count is None else count - body.deposit_count,
        unread_lines=body.unread,
    )
