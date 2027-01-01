"""Match how orders were paid to what the card and bank statements show.

The statements are the independent check. A charge with no order means a
purchase was missed; a payment with no charge means a statement is missing.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from itertools import combinations
from typing import Iterable, Optional

from family_finance_os.collectors.orders import Order, Tender

DAYS_BEFORE = 1
DAYS_AFTER = 7
DAYS_AFTER_BY_STORE = {"amazon": 21}  # charged when it ships
DAYS_AFTER_REFUND = 45
STORE_NAMES = {"amazon": r"amazon|amzn", "meijer": r"meijer", "shipt": r"shipt", "walmart": r"wal-?mart"}


@dataclass(frozen=True)
class Charge:
    account: str
    posted_on: date
    amount: Decimal
    description: str


@dataclass
class Match:
    order: Order
    tender: Tender
    charges: list[Charge]


@dataclass
class MatchResult:
    matches: list[Match] = field(default_factory=list)
    orders_without_charge: list[tuple[Order, Tender]] = field(default_factory=list)
    charges_without_order: list[Charge] = field(default_factory=list)


def _names_another_store(description: str, source: str) -> bool:
    named = {store for store, words in STORE_NAMES.items() if re.search(words, description, re.I)}
    return bool(named) and source.split("_")[0] not in named


def match_payments(
    orders: Iterable[Order],
    charges: Iterable[Charge],
    accounts: Optional[dict[str, str]] = None,
) -> MatchResult:
    """Give every charge to at most one payment.

    accounts maps a card's last four digits to an account name. A card that is
    listed only matches that account; an unlisted one can match any.
    """
    accounts = accounts or {}
    payments = [(order, tender) for order in orders for tender in order.tenders if tender.on_statement]
    pool = list(charges)

    def possible(payment: int, charge: int, in_parts: bool = False) -> bool:
        order, tender = payments[payment]
        latest = DAYS_AFTER
        if tender.amount < 0:
            latest = DAYS_AFTER_REFUND
        elif not in_parts:  # over more days, small charges can add up to anything
            latest = DAYS_AFTER_BY_STORE.get(order.source, DAYS_AFTER)
        if _names_another_store(pool[charge].description, order.source):
            return False
        account = accounts.get(tender.last4 or "")
        days = (pool[charge].posted_on - order.purchased_on).days
        return -DAYS_BEFORE <= days <= latest and account in (None, pool[charge].account)

    def distance(payment: int, charge: int) -> int:
        return abs((pool[charge].posted_on - payments[payment][0].purchased_on).days)

    options = {
        p: sorted(
            (c for c in range(len(pool)) if pool[c].amount == payments[p][1].amount and possible(p, c)),
            key=lambda c, p=p: distance(p, c),
        )
        for p in range(len(payments))
    }
    taken: dict[int, int] = {}  # charge -> payment

    def place(payment: int, seen: set[int]) -> bool:
        for charge in options[payment]:
            if charge not in taken:
                taken[charge] = payment
                return True
        for charge in options[payment]:  # move an earlier choice if it has another place to go
            if charge not in seen:
                seen.add(charge)
                if place(taken[charge], seen):
                    taken[charge] = payment
                    return True
        return False

    result = MatchResult()
    left = [p for p in sorted(options, key=lambda p: len(options[p])) if not place(p, set())]
    result.matches = [Match(*payments[p], [pool[c]]) for c, p in sorted(taken.items())]

    # An online order can be charged in parts, usually two or three.
    used = set(taken)
    for p in left:
        order, tender = payments[p]
        free = [c for c in range(len(pool)) if c not in used and possible(p, c, in_parts=True) and pool[c].amount > 0]
        groups = [
            group
            for size in (2, 3)
            for group in combinations(free, size)
            if sum(pool[c].amount for c in group) == tender.amount
        ]
        if not groups:
            # More parts than that only count when they are everything one account was
            # charged on one day, because enough small charges can add up to anything.
            days: dict[tuple[str, date], list[int]] = {}
            for c in free:
                days.setdefault((pool[c].account, pool[c].posted_on), []).append(c)
            groups = [
                tuple(day) for day in days.values() if len(day) > 3 and sum(pool[c].amount for c in day) == tender.amount
            ]
        if len(groups) == 1:  # more than one answer is a guess, so leave it unmatched
            used.update(groups[0])
            result.matches.append(Match(order, tender, [pool[c] for c in groups[0]]))
        else:
            result.orders_without_charge.append((order, tender))
    result.charges_without_order = [pool[c] for c in range(len(pool)) if c not in used]
    return result


def read_card_statement(text: str, account: str, merchant: str) -> list[Charge]:
    """Charges from a statement's text, where lines read: MM/DD  description  amount."""
    period = re.search(r"(\d\d/\d\d/\d\d)\s*-\s*(\d\d/\d\d/\d\d)", text)
    if period is None:
        raise ValueError("statement period not found")
    closes = datetime.strptime(period[2], "%m/%d/%y").date()
    found = []
    for line in text.splitlines():
        row = re.match(r"^\s*(\d\d)/(\d\d)\s+(\S.*?)\s+(-?)\$?([\d,]*\.\d\d)\s*$", line)
        if row is None or not re.search(merchant, row[3], re.I):
            continue
        month, day = int(row[1]), int(row[2])
        year = closes.year if (month, day) <= (closes.month, closes.day) else closes.year - 1
        amount = Decimal(row[5].replace(",", ""))
        found.append(Charge(account, date(year, month, day), -amount if row[4] else amount, row[3]))
    return found


def read_activity_csv(text: str, account: str, merchant: str) -> list[Charge]:
    """Purchases from a card-activity export: Date, Merchant, Amount, Type (DEBIT or CREDIT)."""
    found = []
    for row in csv.DictReader(io.StringIO(text)):
        if not re.search(merchant, row["Merchant"], re.I):
            continue
        amount = Decimal(row["Amount"].replace("$", "").replace(",", ""))
        credit = "CREDIT" in (row.get("Transaction") or "").upper()
        posted = datetime.fromisoformat(row["Date"].replace("Z", "+00:00")).astimezone().date()
        found.append(Charge(account, posted, -amount if credit else amount, row["Merchant"]))
    return found


def read_debit_statement(text: str, account: str, merchant: str) -> list[Charge]:
    """Purchases from a statement whose lines read: MM/DD/YYYY  description  - $amount."""
    found = []
    for line in text.replace("\xa0", " ").splitlines():
        row = re.match(r"^\s*(\d\d/\d\d/\d{4})\s+(\S.*?)\s+([-+]?)\s*\$([\d,]+\.\d\d)\s*$", line)
        if row is None or not re.search(merchant, row[2], re.I):
            continue
        amount = Decimal(row[4].replace(",", ""))
        posted = datetime.strptime(row[1], "%m/%d/%Y").date()
        found.append(Charge(account, posted, amount if row[3] == "-" else -amount, row[2]))
    return found


def read_venmo_csv(text: str, account: str, merchant: str) -> list[Charge]:
    """Card purchases from a Venmo statement, whose header is a few rows down."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if "Datetime" in line)
    found = []
    for row in csv.DictReader(io.StringIO("\n".join(lines[start:]))):
        amount = re.match(r"^([-+]) \$([\d,]+\.\d\d)$", row["Amount (total)"] or "")
        if amount is None or not re.search(merchant, row["To"] or "", re.I):
            continue
        posted = datetime.fromisoformat(row["Datetime"]).date()
        value = Decimal(amount[2].replace(",", ""))
        found.append(Charge(account, posted, value if amount[1] == "-" else -value, row["To"]))
    return found
