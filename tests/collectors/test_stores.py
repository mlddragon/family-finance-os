"""Everything here is SYNTHETIC: made-up orders, products, prices, cards and pages."""

import json
import os
from datetime import date
from decimal import Decimal as D

import pytest

from family_finance_os.collectors import browser
from family_finance_os.collectors.__main__ import main
from family_finance_os.collectors.checks import order_problems
from family_finance_os.collectors.matching import read_debit_statement, read_venmo_csv
from family_finance_os.collectors.meijer_online import OrderPageError, parse_order_page
from family_finance_os.collectors.report import as_text, build_report
from family_finance_os.collectors.shipt import parse_order
from family_finance_os.collectors.store import Folder
from family_finance_os.runtime import DataRootConfigurationError

ONLINE = """
Delivery #1000000001
Payment Method
Visa **** 1111
items (3)
Substitutions (1)
Syn Replaced Soap
1 at $9.00 ea
$9.00
Replaced with:
Syn Soap
1 at $8.00 ea - $8.00
Delivery Wed, Mar 4 at 1:00 PM - 2:00 PM
3 items
Syn Soap
1 at $8.00 ea
$8.00
Low Stock
Syn Bread
2 at $3.00 ea
Buy 2 for $5.00
Save $0.50 ea
$5.00
Syn Asparagus
$5.00 / lb | Approx. 1.25 lb
$5.00 per lb, approximately 1.25 lb
$4.50
Final Cost by Weight
Order Summary
Ordered Wed, Mar 4, 2026 at 9:00 am
Item Total (4 Items)
$18.50
Savings
-$2.00
Taxes & Fees
$7.00
Delivery Fee
$2.00
Bottle Deposits
$0.10
Estimated Taxes
$0.90
Tip (Charged Separately)
$4.00
Order Total
$23.50
$19.50
Visa
Visa ****1111
Order Total
$4.00
Visa
Visa ****1111
Tip Total
View Activity
"""


def shipt_line(name, quantity, total, food=True, missing=False):
    product = {"id": 7, "name": name, "brandName": "Syn", "syn_food": food}
    return {
        "actual_qty": 0 if missing else quantity,
        "not_found": missing,
        "actual_total": None if missing else total,
        "actual_product": None if missing else product,
        "requested_product": product,
    }


def shipt_order():
    values = {"subtotal": "$12.00", "delivery_fee": "$0.00", "tip": "$2.00", "tax": "$0.50", "total": "$14.50"}
    return {
        "id": 500000001,
        "status": "delivered",
        "created_at": "2026-03-04T17:00:00.123456789Z",
        "delivered_at": "2026-03-04T18:30:00.123456789Z",
        "customer_address": {"street1": "1 Synthetic Way"},
        "display_values": [{"key": k, "value": v} for k, v in values.items()],
        "order_lines": [
            shipt_line("Beans", 4, 7.56),
            shipt_line("Brush", 1, 4.44, food=False),
            shipt_line("Gone", 2, None, missing=True),
        ],
        "payment_methods": [
            {"display_brand": "Visa", "chargeable_amount_total": 4.94, "last_4_digits": "1111", "payment_type": "dynamic"},
            {"display_brand": "Other", "chargeable_amount_total": 7.56, "last_4_digits": "2222", "payment_type": "fixed"},
        ],
    }


def test_online_order_adds_up_with_deals_weights_and_a_separate_tip():
    order = parse_order_page(ONLINE)
    assert [(i.name, i.amount, i.quantity) for i in order.items] == [
        ("Syn Soap", D("8.00"), 1),
        ("Syn Bread", D("5.00"), 2),
        ("Syn Asparagus", D("4.50"), 1),
    ]
    assert (order.purchased_on, order.total, order.tip, order.fees) == (date(2026, 3, 4), D("23.50"), D("4.00"), D("2.00"))
    assert (order.savings, order.deposits) == (D("1.00"), D("0.10"))  # the part not in the item prices
    assert [(t.amount, t.last4) for t in order.tenders] == [(D("19.50"), "1111"), (D("4.00"), "1111")]
    assert order_problems(order) == []


def test_online_order_with_a_missing_item_or_new_charge_is_reported():
    missing = parse_order_page(ONLINE.replace("Syn Soap\n1 at $8.00 ea\n$8.00\nLow Stock\n", ""))
    assert any("differ from the total" in p for p in order_problems(missing))
    new = parse_order_page(ONLINE.replace("Estimated Taxes\n$0.90", "Estimated Taxes\n$0.40\nMystery Charge\n$0.50"))
    assert any("Mystery Charge" in p for p in order_problems(new))
    with pytest.raises(OrderPageError):
        parse_order_page("Please sign in")


def test_shipt_order_adds_up_and_the_tip_is_its_own_payment():
    order = parse_order(shipt_order(), "syn_food")
    assert order.purchased_on == date(2026, 3, 4)
    assert [(i.name, i.amount, i.quantity, i.food) for i in order.items] == [
        ("Syn Beans", D("7.56"), 4, True),
        ("Syn Brush", D("4.44"), 1, False),
    ]
    assert [(t.amount, t.last4) for t in order.tenders] == [(D("4.94"), "1111"), (D("7.56"), "2222"), (D("2.00"), "1111")]
    assert order_problems(order) == []


def test_debit_statement():
    text = "  03/04/2026   SYNTHETIC #1      -\xa0$1,004.94\n   Purchase\n 03/05/2026  SYNTHETIC #1  + $2.00\n 03/05/2026 OTHER - $1.00"
    assert [(c.posted_on.day, c.amount) for c in read_debit_statement(text, "debit", "synthetic")] == [
        (4, D("1004.94")),
        (5, D("-2.00")),
    ]


def test_venmo_statement():
    text = (
        "Account Statement\n,ID,Datetime,Type,To,Amount (total)\n,,,,,\n"
        ',1,2026-03-04T10:00:00,Card,SYNTHETIC #1,"- $1,005.00"\n,2,2026-03-05T10:00:00,Payment,Someone,- $1.00\n'
    )
    assert [(c.posted_on.day, c.amount) for c in read_venmo_csv(text, "venmo", "synthetic")] == [(4, D("1005.00"))]


def test_private_folder_cannot_be_inside_a_repository(tmp_path):
    (tmp_path / ".git").mkdir()
    with pytest.raises(DataRootConfigurationError):
        Folder(tmp_path / "data")


def test_report_checks_lists_payments_and_gaps(tmp_path, monkeypatch, capsys):
    folder = Folder(tmp_path / "data")
    folder.write(folder.page_path("meijer_online", "1000000001", ".txt"), ONLINE.encode())
    folder.write(folder.page_path("shipt", "500000001", ".json"), json.dumps(shipt_order()).encode())
    folder.save_list(
        "meijer_online",
        [
            {"id": "1000000001", "day": "2026-03-04", "total": "19.5", "items": 4, "status": "delivered"},
            {"id": "1000000002", "day": "2026-03-05", "total": "7.0", "items": 1, "status": "delivered"},
            {"id": "1000000003", "day": "2026-03-05", "total": "7.0", "items": 1, "status": "cancelled"},
        ],
    )
    folder.save_list("shipt", [{"id": "500000001", "day": "2026-03-04", "total": None, "status": "delivered"}])
    (tmp_path / "debit.txt").write_text(
        "03/05/2026 SYNTHETIC - $19.50\n03/05/2026 SYNTHETIC - $4.00\n03/05/2026 SYNTHETIC - $4.94\n"
        "03/05/2026 SYNTHETIC - $2.00\n03/20/2026 SYNTHETIC - $9.99\n"
    )
    accounts = {
        "cards": {"1111": "debit", "2222": "second"},
        "statements": [{"file": "debit.txt", "kind": "debit", "account": "debit", "merchant": "synthetic"}],
    }
    report = build_report(folder, date(2026, 3, 1), date(2026, 3, 31), accounts, tmp_path)
    assert list(report.problems.values()) == [["listed by the store but not collected"]]
    assert len(report.match.matches) == 4
    assert [t.last4 for _, t in report.match.orders_without_charge] == ["2222"]
    assert sum(cost for _, _, cost, _ in report.answers) == D("38.00")
    assert "9.99" in as_text(report, date(2026, 3, 1), date(2026, 3, 31))

    (tmp_path / "accounts.json").write_text(json.dumps(accounts))
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data"))
    assert main(["check", "--since", "2026-03-01", "--until", "2026-03-31", "--accounts", str(tmp_path / "accounts.json")]) == 1
    assert "Orders read: 2, 38.00 in all" in capsys.readouterr().out


@pytest.fixture
def page():
    """A browser whose only internet is the made-up pages below."""
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        try:
            started = playwright.chromium.launch(executable_path=os.environ.get("TEST_BROWSER"))
        except sync_api.Error:
            pytest.skip("no browser installed here")
        yield started.new_page()
        started.close()


MEIJER_PAGE = """<main><button role=tab>Online</button><button role=tab id=s>In-Store</button><ul id=l></ul></main><script>
fetch('https://api.meijer.com/digital/shoppingcart/v1/orders?currentPage=0');
s.onclick = async () => {
  const rows = await (await fetch('https://api.meijer.com/digital/receipts/v1/receipts?maxResults=100')).json();
  for (const r of rows) {
    const li = document.createElement('li'); li.dataset.testid = 'receipt-row'; li.innerHTML = '<button>Download</button>';
    li.firstChild.onclick = async () => {
      const w = window.open('');
      const r2 = await (await fetch('https://api.meijer.com/digital/receipts/v1/receipts/' + encodeURIComponent(r.receiptId))).json();
      w.location.href = r2.receiptUrl;
    };
    l.append(li);
  }
};</script>"""


def serve(route):
    url = route.request.url
    cors = {"access-control-allow-origin": "*"}
    receipts = [
        {"receiptId": "abc==", "transactionDate": "2026-03-04T23:30:00+00:00", "totalSpent": 21.08, "numberOfItems": 4},
        {"receiptId": "old==", "transactionDate": "2026-01-04T23:30:00+00:00", "totalSpent": 1, "numberOfItems": 1},
    ]
    orders = {
        "orders": [
            {"code": "1000000001", "placed": "2026-03-04T14:00:00+0000", "total": {"value": 19.5}, "totalItems": 4, "status": "DELIVERED"}
        ],
        "pagination": {"totalPages": 1},
    }
    if "/receipts/v1/receipts/" in url:
        route.fulfill(json={"receiptUrl": "https://static.meijer.com/r.pdf"}, headers=cors)
    elif "/receipts/v1/receipts" in url:
        route.fulfill(json=receipts, headers=cors)
    elif "/shoppingcart/v1/orders" in url:
        route.fulfill(json=orders, headers=cors)
    elif url.endswith(".pdf"):
        route.fulfill(body="%PDF-synthetic", content_type="application/pdf")
    elif "order-details" in url:
        route.fulfill(body=f"<main style='white-space:pre'>{ONLINE}</main>", content_type="text/html")
    elif "meijer.com/shopping/orders" in url:
        route.fulfill(body=MEIJER_PAGE, content_type="text/html")
    elif "/v1/order/" in url:
        route.fulfill(json=shipt_order(), headers=cors)
    elif url.endswith("/account/orders/500000001"):
        route.fulfill(body="<script>fetch('https://member-api.shipt.com/x/v1/order/500000001?a=1')</script>", content_type="text/html")
    elif url.endswith("/account/orders"):
        route.fulfill(body="<a href='/shop/account/orders/500000001'>an order</a>", content_type="text/html")
    else:
        route.abort()


class Answer:
    ok, status = True, 200

    def body(self):
        return b"%PDF-synthetic"


def test_collecting_from_made_up_pages(page, tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(type(page.context.request), "get", lambda self, url: Answer())  # not covered by routes
    page.context.route("**/*", serve)
    folder, said = Folder(tmp_path / "data"), []
    browser.collect_meijer(page, folder, date(2026, 3, 1), date(2026, 3, 31), said.append)
    browser.collect_shipt(page, folder, date(2026, 3, 1), date(2026, 3, 31), said.append)
    assert [row["day"] for row in folder.read_list("meijer_store")] == ["2026-03-04", "2026-01-04"]
    assert len(list(folder.raw("meijer_store").glob("*.pdf"))) == 1
    assert order_problems(parse_order_page((folder.raw("meijer_online") / "1000000001.txt").read_text())) == []
    saved = (folder.raw("shipt") / "500000001.json").read_text()
    assert order_problems(parse_order(json.loads(saved))) == []
    assert "Synthetic Way" not in saved


def test_a_block_page_stops_collection(page, tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "CHECK_SECONDS", 1)
    page.context.route("**/*", lambda route: route.fulfill(body="<title>Access Denied</title>", content_type="text/html"))
    with pytest.raises(browser.CollectError, match="blocked"):
        browser.collect_meijer(page, Folder(tmp_path / "data"), date(2026, 3, 1), date(2026, 3, 31), print)


def test_a_check_at_sign_in_waits_for_the_person(page):
    page.context.route(
        "**/*", lambda route: route.fulfill(body="<title>Robot or human?</title>", content_type="text/html")
    )
    said = []

    def say(text):
        said.append(text)
        if "only you can answer" in text:  # the person answers the check
            page.evaluate("setTimeout(() => { document.title = 'Orders' }, 700)")

    browser._sign_in(page, "https://www.example.com/orders", lambda: page.title() == "Orders", say)
    assert len(said) == 2


def test_a_check_after_sign_in_stops_at_once(page):
    page.set_content("<title>Robot or human?</title>")
    with pytest.raises(browser.CollectError, match="blocked"):
        browser._wait_until(page, lambda: True, "an order", 60)


def test_each_person_keeps_their_own_sign_in(tmp_path):
    folder = Folder(tmp_path / "data")
    assert folder.profile("meijer") != folder.profile("meijer", "second")
    with pytest.raises(ValueError):
        folder.profile("meijer", "../second")


def test_store_receipts_that_do_not_load_are_tried_once_more(page, tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(browser, "ORDER_SECONDS", 1)
    monkeypatch.setattr(type(page.context.request), "get", lambda self, url: Answer())
    asked, failures = [], 1

    def flaky(route):
        if route.request.url.endswith("receipts?maxResults=100"):
            asked.append(1)
            if len(asked) <= failures:
                return route.fulfill(status=503, body="busy", headers={"access-control-allow-origin": "*"})
        return serve(route)

    page.context.route("**/*", flaky)
    days = (date(2026, 3, 1), date(2026, 3, 31))
    browser.collect_meijer(page, Folder(tmp_path / "one"), *days, print)
    assert len(asked) == 2
    failures = 9
    folder = Folder(tmp_path / "two")
    with pytest.raises(browser.CollectError, match="answer: 503; rows shown: 0"):
        browser.collect_meijer(page, folder, *days, print)
    assert len(list(folder.raw("meijer_online").glob("*.txt"))) == 1
