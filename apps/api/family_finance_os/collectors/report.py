"""Check everything collected for a period and say plainly what is wrong."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from family_finance_os.collectors import amazon, meijer_online, meijer_receipt, shipt, walmart
from family_finance_os.collectors.checks import item_costs, order_problems
from family_finance_os.collectors.matching import (
    Charge,
    MatchResult,
    match_payments,
    read_activity_csv,
    read_card_statement,
    read_debit_statement,
    read_venmo_csv,
)
from family_finance_os.collectors.orders import ZERO, Order
from family_finance_os.collectors.sorting import Memory, Sorted, sort_item
from family_finance_os.collectors.store import Folder

READERS = {
    "card": read_card_statement,
    "debit": read_debit_statement,
    "activity_csv": read_activity_csv,
    "venmo_csv": read_venmo_csv,
}


def pdf_text(path: Path) -> str:
    from pypdf import PdfReader

    return "\n".join(page.extract_text(extraction_mode="layout") for page in PdfReader(path).pages)


def _parse(source: str, path: Path, food_field: Optional[str]) -> Order:
    if source == "meijer_store":
        return meijer_receipt.parse_receipt(pdf_text(path))
    if source == "meijer_online":
        return meijer_online.parse_order_page(path.read_text())
    if source == "amazon":
        return amazon.parse_order(json.loads(path.read_text()))
    if source == "walmart":
        return walmart.parse_order(json.loads(path.read_text()))
    return shipt.parse_order(json.loads(path.read_text()), food_field)


SUFFIXES = {"meijer_store": ".pdf", "meijer_online": ".txt", "shipt": ".json", "walmart": ".json", "amazon": ".json"}


@dataclass
class Report:
    orders: list[Order] = field(default_factory=list)
    problems: dict[str, list[str]] = field(default_factory=dict)
    answers: list[tuple[Order, int, Decimal, Sorted]] = field(default_factory=list)
    match: MatchResult = field(default_factory=MatchResult)


def read_charges(accounts: dict[str, Any], base: Path) -> list[Charge]:
    found: list[Charge] = []
    for statement in accounts.get("statements", []):
        path = base / statement["file"]
        text = pdf_text(path) if path.suffix.lower() == ".pdf" else path.read_text(encoding="utf-8-sig")
        found.extend(READERS[statement["kind"]](text, statement["account"], statement["merchant"]))
    return found


def build_report(folder: Folder, since: date, until: date, accounts: dict[str, Any], base: Path) -> Report:
    report = Report()
    for source, suffix in SUFFIXES.items():
        for row in folder.read_list(source):
            if not since.isoformat() <= row["day"] <= until.isoformat() or row.get("status", "delivered") != "delivered":
                continue
            label = f"{source} {row['day']}"
            path = folder.page_path(source, row["id"], suffix)
            if not path.exists():
                report.problems[label + f" ({row['total']})"] = ["listed by the store but not collected"]
                continue
            try:
                order = _parse(source, path, accounts.get("food_field"))
            except (ValueError, KeyError, TypeError) as error:
                report.problems[label + f" ({path.name})"] = [f"could not be read: {type(error).__name__}: {error}"]
                continue
            problems = order_problems(order)
            # The store's list is a second opinion on the total and the count.
            # Amazon lists what the card paid, before any refund.
            credit = sum((t.amount for t in order.tenders if not t.on_statement and t.amount > 0), Decimal(0))
            listed = {order.total, order.total - order.tip}
            if source == "amazon":
                listed = {order.total + order.refund - credit}
            if row["total"] is not None and Decimal(row["total"]) not in listed:
                problems.append(f"the store's list says {row['total']}, the order says {order.total}")
            if problems:
                report.problems[f"{label} ({order.order_id})"] = problems
            report.orders.append(order)

    memory = Memory(folder.root / "answers.json")
    for order in report.orders:
        for index, (item, cost) in enumerate(zip(order.items, item_costs(order))):
            report.answers.append((order, index, cost, sort_item(order.source, item, memory)))
    report.match = match_payments(report.orders, read_charges(accounts, base), accounts.get("cards"))
    return report


def as_text(report: Report, since: date, until: date) -> str:
    match = report.match
    # Statements reach past the period, so only its own charges can be missing an order.
    extra = [c for c in match.charges_without_order if since <= c.posted_on <= until]
    total = sum((order.total for order in report.orders), ZERO)
    unsure = sum(answer.unsure for *_, answer in report.answers)
    lines = [
        f"# Purchases {since} to {until}",
        "",
        f"- Orders read: {len(report.orders)}, {total} in all",
        f"- Orders with a problem: {len(report.problems)}",
        f"- Payments matched to a charge: {len(match.matches)}; not matched: {len(match.orders_without_charge)}",
        f"- Charges with no order: {len(extra)}",
        f"- Items: {len(report.answers)}, unsure: {unsure}",
        "",
        "## Problems",
        *([f"- {name}: {'; '.join(found)}" for name, found in report.problems.items()] or ["None."]),
        "",
        "## Payments with no charge",
        *(
            [f"- {o.purchased_on} {o.source} {t.amount} {t.kind} {t.last4 or ''}" for o, t in match.orders_without_charge]
            or ["None."]
        ),
        "",
        "## Charges with no order",
        *([f"- {c.posted_on} {c.account} {c.amount} {c.description}" for c in extra] or ["None."]),
        "",
        "## By category",
    ]
    by_category: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for _, _, cost, answer in report.answers:
        by_category[answer.category] += cost
    business = by_category["business"]
    lines += [f"- Family spending: {sum(by_category.values(), ZERO) - business}", f"- Business, kept apart: {business}", ""]
    del by_category["business"]
    lines += [f"- {name}: {value}" for name, value in sorted(by_category.items(), key=lambda row: -row[1])]
    lines += ["", "## Items", "", "| # | Day | Item | Cost | Category | How |", "|---|---|---|---|---|---|"]
    for number, (order, index, cost, answer) in enumerate(report.answers, 1):
        name = order.items[index].name.replace("|", "/")
        lines.append(f"| {number} | {order.purchased_on} | {name} | {cost} | {answer.category} | {answer.how} |")
    return "\n".join(lines) + "\n"
