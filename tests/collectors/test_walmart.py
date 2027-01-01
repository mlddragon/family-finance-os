"""Everything here is SYNTHETIC: made-up orders, products, prices, cards and pages."""

import json
from datetime import date
from decimal import Decimal as D

import pytest

from family_finance_os.collectors import browser
from family_finance_os.collectors.checks import item_costs, order_problems
from family_finance_os.collectors.matching import Charge, match_payments
from family_finance_os.collectors.orders import Item
from family_finance_os.collectors.sorting import Memory, sort_item
from family_finance_os.collectors.store import Folder
from family_finance_os.collectors.walmart import keep, parse_order

from test_stores import page  # noqa: F401  (the browser fixture)


def line(name, price, quantity=1, top="976759", extras=()):
    return {
        "quantity": quantity,
        "productInfo": {"name": name, "usItemId": f"id-{name}", "categoryPathId": f"0:{top}:1"},
        "priceInfo": {"linePrice": {"value": price}},
        "addOns": [line(n, p) for n, p in extras],
    }


def group(**categories):
    return {"status": {"statusType": "DELIVERED"}, "categories": [{"type": k, "items": v} for k, v in categories.items()]}


def value(amount, label=""):
    return {"label": label, "value": amount}


def walmart_order(**changes):
    return {
        "id": "900000001",
        "orderDate": "2026-03-04T09:00:00-05:00",
        "customer": {"address": "1 Synthetic Way"},
        "groups_2101": [
            group(REGULAR=[line("Syn Beans", 4.0, 4)], UNAVAILABLE=[line("Syn Gone", 9.0)]),
            group(WEIGHT_ADJUSTED=[line("Syn Ham", 6.5, 1.25)], CANCELED=[line("Syn Never", 3.0)]),
            group(SUBSTITUTED=[line("Syn Mop", 10.0, top="1115193")]),
        ],
        "priceDetails": {
            "subTotal": value(20.5),
            "taxTotal": value(1.0),
            "fees": [value(0, "Free delivery"), value(5, "3 hours or less")],
            "discounts": [],
            "refund": None,
            "driverTip": value(4.0),
            "grandTotal": value(26.5),
            "grandTotalWithTips": value(30.5),
        },
        "paymentMethods": [card(), cash()],
        **changes,
    }


def card(amount=None, last4="1111"):
    return {
        "cardType": "VISA",
        "paymentType": "CREDITCARD",
        "description": f"Ending in {last4}",
        "displayValues": [amount] if amount else None,
    }


def cash(amount=None):
    return {
        "cardType": "WMTRC",
        "paymentType": "GIFTCARD",
        "description": "Walmart Cash",
        "displayValues": [amount] if amount else None,
    }


def test_only_what_was_charged_is_counted_and_it_adds_up():
    order = parse_order(keep(walmart_order(), [cash("$1.50"), card("$29.00")]))
    assert [(i.name, i.amount, i.quantity) for i in order.items] == [
        ("Syn Beans", D("4.00"), 4),
        ("Syn Ham", D("6.50"), 1),
        ("Syn Mop", D("10.00"), 1),
    ]
    assert (order.total, order.tax, order.fees, order.tip) == (D("30.50"), D("1.00"), D("5.00"), D("4.00"))
    assert [(t.amount, t.last4, t.on_statement) for t in order.tenders] == [
        (D("1.50"), None, False),
        (D("29.00"), "1111", True),
    ]
    assert order_problems(order) == []
    assert sum(item_costs(order)) == order.total


def test_a_payment_without_an_amount_goes_on_the_card():
    order = parse_order(keep(walmart_order(), None))
    assert [(t.amount, t.last4) for t in order.tenders] == [(D("30.50"), "1111")]
    two = walmart_order(paymentMethods=[card(), card(last4="2222")])
    assert "several ways" in order_problems(parse_order(keep(two, None)))[0]


def test_a_store_page_total_that_differs_is_reported():
    raw = keep(walmart_order(), None)
    raw["order"]["groups_2101"][0]["categories"][0]["items"][0]["priceInfo"]["linePrice"]["value"] = 3.0
    assert "subtotal" in " ".join(order_problems(parse_order(raw)))


def test_a_returned_item_costs_nothing_and_its_refund_is_matched():
    prices = {
        "subTotal": value(30.0),
        "taxTotal": value(3.0),
        "refund": [value(-22.0, "Refund")],
        "grandTotal": value(11.0),
        "grandTotalWithTips": value(11.0),
    }
    raw = walmart_order(
        groups_2101=[group(REGULAR=[line("Syn Pan", 10.0)]), group(RETURNED=[line("Syn Rug", 20.0)])], priceDetails=prices
    )
    order = parse_order(keep(raw, [card("$33.00")]))
    assert order_problems(order) == []
    assert item_costs(order) == [D("11.00"), D("0.00")]
    charges = [Charge("credit", date(2026, 3, 5), D(a), "SYN") for a in ("33.00", "-22.00")]
    result = match_payments([order], charges)
    assert len(result.matches) == 2 and not result.orders_without_charge and not result.charges_without_order


def test_add_on_services_are_items_of_their_own():
    prices = {
        "subTotal": value(100.0),
        "taxTotal": value(8.0),
        "fees": [value(20.0, "Seller shipping fee"), value(30.0, "Add-on services")],
        "grandTotal": value(158.0),
    }
    bench = line("Syn Bench", 100.0, top="4125", extras=[("Syn Assembly", 30.0)])
    order = parse_order(keep(walmart_order(groups_2101=[group(REGULAR=[bench])], priceDetails=prices), None))
    assert [(i.name, i.amount) for i in order.items] == [("Syn Bench", D("100.00")), ("Syn Assembly", D("30.00"))]
    assert order.fees == D("20.00") and order_problems(order) == []


def test_departments_sort_what_phrases_do_not(tmp_path):
    order = parse_order(keep(walmart_order(), None))
    memory = Memory(tmp_path / "answers.json")
    assert [sort_item("walmart", i, memory).category for i in order.items] == ["groceries", "groceries", "household"]


def test_what_an_item_is_wins_over_where_it_is_sold(tmp_path):
    memory = Memory(tmp_path / "answers.json")

    def sort(name, department=None, food=None):
        return sort_item("walmart", Item(name=name, amount=D("1.00"), department=department, food=food), memory)

    assert sort("Glass Beads for Table Decor Crafts", "HOME").category == "crafts"
    assert sort("Silver Bracelet Charms 20 Pack", "APPAREL").category == "crafts"
    assert sort("Rubber Fetch Toy for Dogs", "PETS").category == "pets"
    assert sort("Birthday Candles 24 Count", food=True).category == "household"
    assert sort("Light Bulb Shaped Keychains").category == "toys_games"
    assert sort("Sticky Shower Hooks for Razor").category == "home"
    assert sort("Shoe Charms for Clogs").category == "clothing"
    assert sort("Coffee Filters 100 Count", food=True).category == "household"
    assert sort("Ground Coffee 12 oz", food=True).category == "groceries"


def test_an_order_charged_in_five_parts_on_one_day_is_matched():
    order = parse_order(keep(walmart_order(), None))
    parts = [Charge("credit", date(2026, 3, 6), D(a), "SYN") for a in ("10.00", "9.00", "8.00", "3.00", "0.50")]
    assert len(match_payments([order], parts).matches[0].charges) == 5
    extra = [*parts, Charge("credit", date(2026, 3, 6), D("1.00"), "SYN")]
    assert match_payments([order], extra).matches == []  # a guess is not a match


def next_data(**props):
    return f"<script id=__NEXT_DATA__ type=application/json>{json.dumps({'props': {'pageProps': props}})}</script>"


def listed(number, day, state="DELIVERED", in_store=False, total=30.500002):
    return {
        "id": number,
        "orderDate": f"{day}T09:00:00-05:00",
        "isInStore": in_store,
        "itemCount": 3,
        "groups": [{"status": {"statusType": "CANCELED"}}, {"status": {"statusType": state}}],
        "priceDetails": {"orderTotal": {"value": total}},
        "paymentMethods": [card("$30.50")],
    }


PAGES = [
    [listed("900000001", "2026-03-04"), listed("900000002", "2026-03-05", "ON_THE_WAY")],
    [listed("900000003", "2026-03-02", "IN_STORE", in_store=True)],
    [listed("900000004", "2026-01-02")],
    [listed("900000005", "2025-12-02")],
]


def serve(route):
    url = route.request.url

    def history(index):
        return {"data": {"purchaseHistory": {"orders": PAGES[index], "pageInfo": {"nextPageCursor": "more"}}}}

    if "/PurchaseHistoryV3/" in url:
        route.fulfill(json=history(int(url[-1])))
    elif url.endswith("/orders"):
        route.fulfill(
            body=next_data(phRedesignInitialData=history(0))
            + "<h1>Purchase history</h1><button>View details</button><button aria-label='Next page'>&gt;</button>"
            + "<script>let n = 0; document.querySelector('[aria-label]').onclick = () => fetch('/x/PurchaseHistoryV3/' + ++n)</script>",
            content_type="text/html",
        )
    elif url.endswith("/orders/900000001") or url.endswith("/orders/900000003?storePurchase=true"):
        number = url.split("/")[-1].split("?")[0]
        route.fulfill(body=next_data(initialData={"data": {"order": walmart_order(id=number)}}), content_type="text/html")
    else:
        route.abort()


def test_collecting_from_made_up_walmart_pages(page, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(browser, "PAUSE_SECONDS", 0)
    page.context.route("**/*", serve)
    folder, said = Folder(tmp_path / "data"), []
    browser.collect_walmart(page, folder, date(2026, 3, 1), date(2026, 3, 31), said.append)
    rows = {row["id"]: row["status"] for row in folder.read_list("walmart")}
    assert rows == {
        "900000001": "delivered",
        "900000002": "on_the_way",
        "900000003": "delivered",
        "900000004": "delivered",
    }
    assert folder.read_list("walmart")[0]["total"] == "30.50"
    saved = [p for p in folder.raw("walmart").glob("9*.json")]
    assert len(saved) == 2
    for path in saved:
        assert order_problems(parse_order(json.loads(path.read_text()))) == []
        assert "Synthetic Way" not in path.read_text()


def test_an_order_page_without_its_order_stops_collection(page, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(browser, "PAUSE_SECONDS", 0)

    def empty(route):
        if "/orders/9" in route.request.url:
            route.fulfill(body=next_data(initialData={}), content_type="text/html")
        else:
            serve(route)

    page.context.route("**/*", empty)
    with pytest.raises(browser.CollectError, match="did not open"):
        browser.collect_walmart(page, Folder(tmp_path / "data"), date(2026, 3, 1), date(2026, 3, 31), print)
