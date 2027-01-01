"""Everything here is SYNTHETIC: made-up store, products, prices and cards."""

from datetime import date
from decimal import Decimal as D

import pytest

from family_finance_os.collectors.checks import item_costs, order_problems, spread
from family_finance_os.collectors.matching import (
    Charge,
    match_payments,
    read_activity_csv,
    read_card_statement,
)
from family_finance_os.collectors.meijer_receipt import ReceiptFormatError, parse_receipt
from family_finance_os.collectors.orders import Item, Order, Tender
from family_finance_os.collectors.sorting import Memory, item_key, sort_item

RECEIPT = """
                 1 Synthetic Way
           Faketown, MI 00000 - #999
      03/04/26        Fastlane1
           MEIJER SAVINGS
      SPECIALS                     1.00
   SAVINGS TOTAL                   1.00
          YOUR TOTAL SAVINGS
            SINCE 01/01/26
               12.34
GENERAL MERCHANDISE
1000000001     SYN GADGET        5.00  CT

DRUGSTORE
1000000002     SYN ALLERGY PILL 10.00 + T
*1000000003    SYN SHAVE
     was     4.00      now       3.00   T

GROCERY
1000000004     SYN HOT DOG BUNS  2.00  F
            mPerks # -- ********00
TOTAL
              Sales Tax      1.08
              TOTAL TAX            1.08
              TOTAL               21.08
PAYMENTS
  VISA Payment         TENDER     19.08
XXXXXXXXXXXX1111       (X)
 APPROVAL CODE 000000
  OTHER CARD           TENDER      2.00
XXXXXXXXXXXX2222       (C) BAL    50.00
  Payment Total                   21.08
           NUMBER OF ITEMS         4
Tx:7  Op:1     Tm:2 St:999  10:00:00
"""


MANY_LINE_ITEMS = """
1540 Synthetic Street SE
01/02/26 Fastlane100
COUPONS 1.00
GROCERY
11111111111 SAMPLE SOUP .89 F
22222222222 SAMPLE JUICE
2 @ 3.00 6.00 F
=> 50% off 3.00 -1.50 N
4444 SAMPLE APPLES 2.00 F
TEST Offer
=> 10% off 2.00 -.20 F
2.50 lb @ 1 lb / .80
99980 DEPOSIT
2 @ .10 .20 F
GENERAL MERCHANDISE
*55555555555 SAMPLE CANDLE
4 @ 2.50
was 10.00 now 6.00 CT
66666666666 SAMPLE SNACK 5.00 NT
CREDIT
110 Bottle Refund -1.00 N
mPerks # -- ********00
TOTAL
Sales Tax .66
TOTAL TAX .66
TOTAL 18.05
PAYMENTS
VISA Payment TENDER 18.05
XXXXXXXXXXXX1111 (X)
NUMBER OF ITEMS 11
Tx:10 Op:500 Tm:100 St:99 10:00:00
"""

FUEL_RECEIPT = """
01/03/26
FUEL
UNL
10.000 G @ 4.000 40.00 N
YOUR TOTAL SAVINGS -1.00
TOTAL
TOTAL 39.00
PAYMENTS
CR TENDER 39.00
XXXXXXXXXXXX1111
NUMBER OF ITEMS 1
Tx: 12345678 Pump: 1 St: 99 10:00:00
"""


def order(order_id="a", day=4, amount="10.00", last4="1111", **extra):
    return Order(
        "synthetic", order_id, date(2026, 3, day), D(amount),
        items=[Item("thing", D(amount))], tenders=[Tender("VISA", D(amount), last4)], **extra,
    )


def charge(day, amount, account="card"):
    return Charge(account, date(2026, 3, day), D(amount), "SYNTHETIC STORE")


def test_receipt_reads_every_part_and_adds_up():
    receipt = parse_receipt(RECEIPT)
    assert receipt.purchased_on == date(2026, 3, 4)
    assert receipt.order_id == "999-2-7-20260304"
    assert [(i.name, i.amount, i.department, i.taxable, i.food) for i in receipt.items] == [
        ("SYN GADGET", D("5.00"), "GENERAL MERCHANDISE", True, False),
        ("SYN ALLERGY PILL", D("10.00"), "DRUGSTORE", True, False),
        ("SYN SHAVE", D("3.00"), "DRUGSTORE", True, False),
        ("SYN HOT DOG BUNS", D("2.00"), "GROCERY", False, True),
    ]
    assert [(t.amount, t.last4) for t in receipt.tenders] == [(D("19.08"), "1111"), (D("2.00"), "2222")]
    assert order_problems(receipt) == []


def test_items_that_take_several_lines():
    receipt = parse_receipt(MANY_LINE_ITEMS)
    assert [(i.name, i.amount, i.quantity, i.taxable) for i in receipt.items] == [
        ("SAMPLE SOUP", D("0.89"), 1, False),
        ("SAMPLE JUICE", D("4.50"), 2, False),
        ("SAMPLE APPLES", D("1.80"), 1, False),
        ("SAMPLE CANDLE", D("6.00"), 4, True),
        ("SAMPLE SNACK", D("5.00"), 1, True),
    ]
    assert receipt.deposits == D("-0.80")  # 0.20 paid, 1.00 returned
    assert order_problems(receipt) == []


def test_fuel_receipt():
    receipt = parse_receipt(FUEL_RECEIPT)
    assert (receipt.items[0].name, receipt.items[0].department) == ("FUEL", "FUEL")
    assert order_problems(receipt) == []


def test_a_missed_item_or_unknown_line_is_reported():
    missing = parse_receipt(RECEIPT.replace("1000000001     SYN GADGET        5.00  CT\n", ""))
    assert any("differ from the total" in p for p in order_problems(missing))
    assert "store says 4 items, found 3" in order_problems(missing)
    odd = parse_receipt(RECEIPT.replace("\nGROCERY", "\n 2 @ 1.50 something new\nGROCERY"))
    assert order_problems(odd) == ["unread line: 2 @ 1.50 something new"]


def test_text_that_is_not_a_receipt_is_refused():
    with pytest.raises(ReceiptFormatError):
        parse_receipt("Please sign in")


def test_order_survives_saving():
    receipt = parse_receipt(RECEIPT)
    assert Order.from_json(receipt.to_json()) == receipt


def test_shared_costs_follow_the_items_to_the_cent():
    receipt = parse_receipt(RECEIPT)
    receipt.tip, receipt.total = D("1.00"), D("22.08")
    costs = item_costs(receipt)
    assert sum(costs) == D("22.08")
    assert costs[3] == D("2.10")  # food carries a share of the tip and no tax
    assert spread(D("-1.00"), [D(1)] * 3) == [D("-0.34"), D("-0.33"), D("-0.33")]


def test_two_cards_match_two_accounts():
    receipt = parse_receipt(RECEIPT)
    charges = [charge(5, "19.08"), charge(4, "2.00", "second")]
    result = match_payments([receipt], charges, {"1111": "card", "2222": "second"})
    assert len(result.matches) == 2
    assert not result.orders_without_charge and not result.charges_without_order


def test_gaps_are_named_on_both_sides():
    result = match_payments([order(amount="10.00")], [charge(5, "9.99"), charge(25, "10.00")])
    assert len(result.orders_without_charge) == 1
    assert len(result.charges_without_order) == 2


def test_same_price_orders_each_get_their_own_charge():
    # The first order could take either charge; the second can only take the first.
    early, late = order("early", 1), order("late", 9)
    result = match_payments([late, early], [charge(8, "10.00"), charge(9, "10.00")])
    assert len(result.matches) == 2
    assert {m.order.order_id: m.charges[0].posted_on.day for m in result.matches} == {"early": 8, "late": 9}


def test_split_charge_matches_only_when_there_is_one_answer():
    assert len(match_payments([order()], [charge(4, "6.00"), charge(5, "4.00")]).matches) == 1
    unclear = [charge(4, "6.00"), charge(5, "4.00"), charge(6, "4.00")]
    assert match_payments([order()], unclear).matches == []


def test_statement_year_and_refunds():
    text = "Opening/Closing Date 12/16/25 - 01/15/26\n 12/20  SYNTHETIC STORE #1   5.00\n 01/03  SYNTHETIC STORE -1,002.00\n 01/04 OTHER 1.00"
    assert [(c.posted_on, c.amount) for c in read_card_statement(text, "card", "synthetic")] == [
        (date(2025, 12, 20), D("5.00")),
        (date(2026, 1, 3), D("-1002.00")),
    ]


def test_activity_returns_are_negative():
    text = "Date,Merchant,Amount,Location,Transaction,Type\n2026-03-04T17:00:00Z,Synthetic,$5.00,x,CREDIT,FOOD RETURN\n2026-03-04T17:00:00Z,Synthetic,$7.00,x,DEBIT,FOOD PURCHASE\n"
    assert [c.amount for c in read_activity_csv(text, "second", "synthetic")] == [D("-5.00"), D("7.00")]


@pytest.mark.parametrize(
    "item,category,how",
    [
        (Item("Hot Dog Buns", D(2)), "groceries", "phrase"),
        (Item("Chicken dog treats", D(2)), "pets", "phrase"),
        (Item("SYN TACO SAUCE", D(2), food=True), "groceries", "food"),
        (Item("FABRIC SOFTENE", D(2), department="GROCERY", food=False), "household", "phrase"),
        (Item("SYN PLUSH DOG TOY", D(2)), "pets", "phrase"),
        (Item("SYN CRACKERS", D(2), department="GROCERY", taxable=False), "groceries", "department"),
        (Item("SYN SPONGE", D(2), department="GROCERY", taxable=True), "uncategorized", "unsure"),
        (Item("SYN DOGMA BOOK", D(2)), "uncategorized", "unsure"),
    ],
)
def test_rules(tmp_path, item, category, how):
    answer = sort_item("synthetic", item, Memory(tmp_path / "m.json"))
    assert (answer.category, answer.how) == (category, how)


def test_a_correction_is_remembered_next_time(tmp_path):
    item = Item("SYN BUNS", D(2), product_id="1", food=True)
    Memory(tmp_path / "m.json").remember(item_key("synthetic", item), "pets")
    assert sort_item("synthetic", item, Memory(tmp_path / "m.json")).category == "pets"
    with pytest.raises(ValueError):
        Memory(tmp_path / "m.json").remember("x", "made up category")
