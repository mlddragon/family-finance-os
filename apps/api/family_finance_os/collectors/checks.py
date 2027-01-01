"""Does each order add up to the cent, and what did each item really cost?"""

from __future__ import annotations

from decimal import Decimal

from family_finance_os.collectors.orders import CENT, ZERO, Order


def order_problems(order: Order) -> list[str]:
    """Everything that stops this order from being trusted. Empty means it adds up."""
    problems: list[str] = []
    if not order.items:
        problems.append("no items")
    expected = (
        sum((item.amount for item in order.items), ZERO)
        + order.tax
        + order.deposits
        + order.fees
        + order.tip
        - order.savings
        - order.refund
    )
    if expected != order.total:
        problems.append(f"items and charges differ from the total by {expected - order.total}")
    paid = sum((tender.amount for tender in order.tenders), ZERO)
    if paid != order.total:
        problems.append(f"payments differ from the total by {paid - order.total}")
    if order.stated_item_count is not None:
        found = sum(item.quantity for item in order.items)
        if found != order.stated_item_count:
            problems.append(f"store says {order.stated_item_count} items, found {found}")
    problems.extend(f"unread line: {line}" for line in order.unread_lines)
    return problems


def spread(amount: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """Split an amount by weight so the parts add back up to it exactly."""
    total = sum(weights, ZERO)
    if not weights:
        return []
    if total <= 0:
        weights = [Decimal(1)] * len(weights)
        total = Decimal(len(weights))
    cents = int((amount / CENT).to_integral_value())
    exact = [Decimal(cents) * weight / total for weight in weights]
    floors = [int(value // 1) if value >= 0 else -int(-value // 1) for value in exact]
    left = cents - sum(floors)
    step = 1 if left >= 0 else -1
    by_remainder = sorted(range(len(exact)), key=lambda i: abs(exact[i] - floors[i]), reverse=True)
    for index in by_remainder[: abs(left)]:
        floors[index] += step
    return [Decimal(value) * CENT for value in floors]


def item_costs(order: Order) -> list[Decimal]:
    """Each item's full cost: its price with its share of tax, fees, tip and savings."""
    prices = [max(item.amount, ZERO) for item in order.items]
    taxed = [
        price if item.taxable is not False else ZERO for price, item in zip(prices, order.items)
    ]
    shared = spread(order.fees + order.tip + order.deposits - order.savings, prices)
    tax = spread(order.tax, taxed if any(taxed) else prices)
    costs = [item.amount + a + b for item, a, b in zip(order.items, shared, tax)]
    if order.refund:  # a refund lowers the cost of what went back
        back = [max(cost, ZERO) if item.returned else ZERO for cost, item in zip(costs, order.items)]
        refund = spread(order.refund, back if any(back) else [max(cost, ZERO) for cost in costs])
        costs = [cost - part for cost, part in zip(costs, refund)]
    return costs
