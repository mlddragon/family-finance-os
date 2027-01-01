"""Everything here is SYNTHETIC: made-up orders, products, prices, cards and pages."""

import json
from datetime import date
from decimal import Decimal as D

import pytest

from family_finance_os.collectors import browser
from family_finance_os.collectors.amazon import parse_order
from family_finance_os.collectors.checks import item_costs, order_problems
from family_finance_os.collectors.matching import Charge, match_payments
from family_finance_os.collectors.report import as_text, build_report
from family_finance_os.collectors.sorting import Memory, item_key, sort_item
from family_finance_os.collectors.store import Folder

from test_stores import page  # noqa: F401  (the browser fixture)

FIRST, SECOND, STOPPED, OLD = (f"111-111111{n}-1111111" for n in range(1, 5))


def noted(**changes):
    return {
        "id": FIRST,
        "placed": "March 4, 2026",
        "lines": [
            "Item(s) Subtotal:",
            "$25.00",
            "Shipping & Handling: $4.99",
            "Free Shipping: -$4.99",
            "Promotion Applied: -$5.00",
            "Total before tax: $20.00",
            "Estimated tax to be collected: $1.25",
            "Gift Card Amount: -$6.25",
            "Grand Total: $15.00",
        ],
        "cards": ["1111", "1111"],
        "items": [
            {"id": "B000000001", "name": "Syn Lamp", "price": "$10.00", "quantity": 2},
            {"id": "B000000002", "name": "Syn Cable", "price": "$5.00", "quantity": 1},
        ],
        **changes,
    }


def test_an_order_adds_up_with_a_promotion_and_a_gift_card():
    order = parse_order(noted())
    assert (order.purchased_on, order.total, order.tax) == (date(2026, 3, 4), D("21.25"), D("1.25"))
    assert (order.fees, order.savings) == (D("4.99"), D("9.99"))
    assert [(i.name, i.amount, i.quantity) for i in order.items] == [("Syn Lamp", D("20.00"), 2), ("Syn Cable", D("5.00"), 1)]
    assert [(t.amount, t.last4, t.on_statement) for t in order.tenders] == [(D("15.00"), "1111", True), (D("6.25"), None, False)]
    assert order_problems(order) == []
    assert sum(item_costs(order)) == order.total


def test_a_refund_lowers_the_cost_and_is_a_payment_back():
    order = parse_order(noted(lines=[*noted()["lines"], "Refund Total", "$5.25"]))
    assert (order.total, order.refund) == (D("16.00"), D("5.25"))
    assert order.tenders[-1].amount == D("-5.25")
    assert order_problems(order) == [] and sum(item_costs(order)) == D("16.00")


def test_a_missed_item_or_price_is_reported():
    assert "subtotal" in " ".join(order_problems(parse_order(noted(items=noted()["items"][:1]))))
    unpriced = [{**noted()["items"][0], "price": None}]
    assert "without a price" in " ".join(order_problems(parse_order(noted(items=unpriced))))
    with pytest.raises(ValueError, match="grand total"):
        parse_order(noted(lines=["Syn: $1.00"]))


def card(number, day, text):
    return f"""<div class=order-card>Order placed<br>{day}<br>{text}<br>Order # {number}
    <a href='/your-orders/order-details?orderID={number}'>View order details</a></div>"""


def listing(year, body, following=""):
    return f"<select name=timeFilter><option value=year-{year}>{year}</option></select>{body}<ul>{following}</ul>"


DETAIL = """<div>Order placed March 4, 2026</div><div>Syn Person</div><div>1 Synthetic Way</div>
<div>Visa ending in 1111</div>
<div><div>Item(s) Subtotal:</div><div>$25.00</div><div>Shipping &amp; Handling:</div><div>$0.00</div>
<div>Syn Unknown Saving:</div><div>-$1.00</div><div>Total before tax:</div><div>$24.00</div><div>Estimated tax to be collected:</div><div>$1.25</div>
<div>Grand Total:</div><div>$25.25</div></div>
<div><div><div class=od-item-view-qty><span>2</span></div><a href='/dp/B000000001'><img></a></div>
  <div><div><a href='/dp/B000000001?ref=ppx_hzod_title_1'>Syn Lamp</a></div><div>Sold by: Syn Seller</div><div>$10.00</div>
  <a href='/dp/B000000001'>Buy it again</a></div></div>
<div><div><a href='/dp/B000000002'><img></a></div>
  <div><div><a href='/dp/B000000002?ref=ppx_hzod_title_2'>Syn Cable</a></div><div>$5.00</div></div></div>
<div class=a-carousel><a href='/dp/B000000009'>Syn Advert</a> $99.00</div>"""


def serve(route):
    url = route.request.url
    if "order-details" in url:
        route.fulfill(body=DETAIL, content_type="text/html")
    elif "startIndex" in url:
        route.fulfill(body=listing(2026, card(OLD, "January 2, 2026", "Total $9.00")), content_type="text/html")
    elif "timeFilter=year-2026" in url:
        cards = card(SECOND, "March 9, 2026", "Total $25.25 Arriving tomorrow") + card(FIRST, "March 4, 2026", "Total $25.25")
        cards += card(STOPPED, "March 3, 2026", "Cancelled")
        more = "<li class=a-last><a href='/your-orders/orders?timeFilter=year-2026&startIndex=10'>Next</a></li>"
        route.fulfill(body=listing(2026, cards, more), content_type="text/html")
    else:
        route.fulfill(body=listing(2026, ""), content_type="text/html")


def test_collecting_from_made_up_amazon_pages(page, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(browser, "PAUSE_SECONDS", 0)
    page.context.route("**/*", serve)
    folder = Folder(tmp_path / "data")
    browser.collect_amazon(page, folder, date(2026, 3, 1), date(2026, 3, 31), lambda text: None)
    rows = {row["id"]: (row["day"], row["total"], row["status"]) for row in folder.read_list("amazon")}
    assert rows == {
        SECOND: ("2026-03-09", "25.25", "delivered"),
        FIRST: ("2026-03-04", "25.25", "delivered"),
        STOPPED: ("2026-03-03", None, "canceled"),
        OLD: ("2026-01-02", "9.00", "delivered"),
    }
    assert len(list(folder.raw("amazon").glob("1*.json"))) == 2
    saved = (folder.raw("amazon") / f"{FIRST}.json").read_text()
    order = parse_order(json.loads(saved))
    assert order_problems(order) == []
    assert [(i.name, i.amount, i.quantity) for i in order.items] == [("Syn Lamp", D("20.00"), 2), ("Syn Cable", D("5.00"), 1)]
    assert "Synthetic Way" not in saved and "Syn Person" not in saved


def test_a_year_amazon_does_not_show_stops_collection(page, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(browser, "PAUSE_SECONDS", 0)
    page.context.route("**/*", serve)
    with pytest.raises(browser.CollectError, match="2025"):
        browser.collect_amazon(page, Folder(tmp_path / "data"), date(2025, 12, 1), date(2025, 12, 31), print)


def test_an_order_that_will_not_open_is_named_and_the_rest_is_saved(page, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(browser, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(browser, "ORDER_SECONDS", 1)
    opened = []

    def one_bad(route):
        if "order-details" in route.request.url:
            opened.append(route.request.url)
            if SECOND in route.request.url:
                return route.fulfill(body="<title>Syn page</title>Nothing here", content_type="text/html")
        return serve(route)

    page.context.route("**/*", one_bad)
    folder, days = Folder(tmp_path / "data"), (date(2026, 3, 1), date(2026, 3, 31))
    with pytest.raises(browser.CollectError, match="1 orders did not open: 2026-03-09"):
        browser.collect_amazon(page, folder, *days, print)
    assert (folder.raw("amazon") / f"{FIRST}.json").exists()
    # The next run asks only for the one that is missing.
    opened.clear()
    page.context.unroute("**/*")
    page.context.route("**/*", lambda route: (opened.append(route.request.url), serve(route)))
    browser.collect_amazon(page, folder, *days, print)
    assert [SECOND in url for url in opened if "order-details" in url] == [True]


def test_the_list_total_is_what_the_card_paid(tmp_path):
    folder = Folder(tmp_path / "data")
    folder.write(folder.page_path("amazon", FIRST, ".json"), json.dumps(noted()).encode())
    row = {"id": FIRST, "day": "2026-03-04", "items": None, "status": "delivered"}
    for total, wrong in (("15.00", False), ("21.25", True)):
        folder.save_list("amazon", [{**row, "total": total}])
        report = build_report(folder, date(2026, 3, 1), date(2026, 3, 31), {}, tmp_path)
        assert bool([p for found in report.problems.values() for p in found if "list says" in p]) is wrong


def test_a_list_page_that_does_not_finish_is_opened_once_more(page, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(browser, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(browser, "ORDER_SECONDS", 1)
    tries = []

    def slow_once(route):
        if "startIndex" in route.request.url:
            tries.append(1)
            if len(tries) == 1:
                return route.fulfill(body="<title>Syn page</title>", content_type="text/html")
        return serve(route)

    page.context.route("**/*", slow_once)
    folder = Folder(tmp_path / "data")
    browser.collect_amazon(page, folder, date(2026, 3, 1), date(2026, 3, 31), print)
    assert len(tries) == 2 and len(folder.read_list("amazon")) == 4


def test_a_discount_that_lost_its_label_is_still_a_discount():
    lines = ["Item(s) Subtotal:", "$25.00", "Shipping & Handling:", "$0.00", "-$3.00", "-$3.00", "Total before tax:", "$22.00"]
    order = parse_order(noted(lines=[*lines, "Estimated tax to be collected:", "$1.00", "Grand Total:", "$23.00"]))
    assert order.savings == D("3.00") and order_problems(order) == []


def test_a_refund_of_an_order_paid_with_points_is_not_looked_for():
    lines = ["Item(s) Subtotal: $25.00", "Rewards Points: -$25.00", "Grand Total: $0.00", "Refund Total: $5.00"]
    order = parse_order(noted(lines=lines))
    assert order_problems(order) == [] and not any(t.on_statement for t in order.tenders)


def test_late_charges_and_refunds_match_but_not_another_stores():
    order = parse_order(noted(lines=["Item(s) Subtotal: $25.00", "Grand Total: $25.00", "Refund Total: $5.00"]))

    def paid(day, amount, name="AMAZON MKTPL"):
        return Charge("card", day, D(amount), name)

    good = [paid(date(2026, 3, 22), "25.00"), paid(date(2026, 4, 2), "-5.00")]
    other = [paid(date(2026, 3, 5), "25.00", "MEIJER STORE")]
    result = match_payments([order], good + other)
    assert len(result.matches) == 2 and result.charges_without_order == other


def test_a_suggestion_beats_the_word_rules_but_not_a_person(tmp_path):
    item = parse_order(noted()).items[0]
    (tmp_path / "suggestions.json").write_text(json.dumps({item_key("amazon", item): "crafts"}))
    memory = Memory(tmp_path / "answers.json")
    assert sort_item("amazon", item, memory).how == "suggested"
    memory.remember(item_key("amazon", item), "home")
    assert sort_item("amazon", item, memory).category == "home"


def test_business_purchases_are_kept_out_of_family_spending(tmp_path):
    folder = Folder(tmp_path / "data")
    folder.write(folder.page_path("amazon", FIRST, ".json"), json.dumps(noted()).encode())
    folder.save_list("amazon", [{"id": FIRST, "day": "2026-03-04", "total": "15.00", "items": None, "status": "delivered"}])
    cable = parse_order(noted()).items[1]
    (folder.root / "suggestions.json").write_text(json.dumps({item_key("amazon", cable): "business"}))
    days = (date(2026, 3, 1), date(2026, 3, 31))
    text = as_text(build_report(folder, *days, {}, tmp_path), *days)
    assert "- Family spending: 17.00" in text and "- Business, kept apart: 4.25" in text
