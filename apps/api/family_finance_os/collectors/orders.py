"""The one shape every store's purchases are turned into."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Optional

CENT = Decimal("0.01")
ZERO = Decimal("0.00")


@dataclass
class Item:
    name: str
    amount: Decimal  # what was charged for the whole line, before tax
    quantity: int = 1
    product_id: Optional[str] = None
    department: Optional[str] = None
    taxable: Optional[bool] = None  # None: the store does not say
    food: Optional[bool] = None
    returned: bool = False


@dataclass
class Tender:
    """One way the order was paid. An order can have several."""

    kind: str
    amount: Decimal
    last4: Optional[str] = None
    on_statement: bool = True  # False: store credit, which no bank shows


@dataclass
class Order:
    source: str
    order_id: str
    purchased_on: date
    total: Decimal
    items: list[Item] = field(default_factory=list)
    tenders: list[Tender] = field(default_factory=list)
    tax: Decimal = ZERO
    deposits: Decimal = ZERO
    fees: Decimal = ZERO
    tip: Decimal = ZERO
    savings: Decimal = ZERO  # order-level savings not already in item prices
    refund: Decimal = ZERO  # given back after the order, already out of the total
    stated_item_count: Optional[int] = None
    unread_lines: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        def plain(value: Any) -> Any:
            if isinstance(value, dict):
                return {key: plain(inner) for key, inner in value.items()}
            if isinstance(value, list):
                return [plain(inner) for inner in value]
            return str(value) if isinstance(value, (Decimal, date)) else value

        return plain(asdict(self))

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> Order:
        data = dict(raw)
        data["purchased_on"] = date.fromisoformat(data["purchased_on"])
        for key in ("total", "tax", "deposits", "fees", "tip", "savings", "refund"):
            data[key] = Decimal(data.get(key, "0.00"))
        data["items"] = [Item(**{**item, "amount": Decimal(item["amount"])}) for item in data["items"]]
        data["tenders"] = [Tender(**{**t, "amount": Decimal(t["amount"])}) for t in data["tenders"]]
        return cls(**data)
