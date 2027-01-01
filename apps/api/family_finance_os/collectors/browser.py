"""Open the stores in a real browser window and save the orders they show.

A person signs in by hand the first time; the browser profile remembers it. If a
store blocks the browser or asks for a check, this stops and says so. It never
types a password, answers a challenge or disguises itself.
"""

from __future__ import annotations

import json
import re
import time
from contextlib import contextmanager, suppress
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import unquote

from family_finance_os.collectors import amazon, walmart
from family_finance_os.collectors.store import Folder

MEIJER_ORDERS = "https://www.meijer.com/shopping/orders"
SHIPT_ORDERS = "https://www.shipt.com/shop/account/orders"
AMAZON_ORDERS = "https://www.amazon.com/your-orders/orders"
WALMART_ORDERS = "https://www.walmart.com/orders"
PAUSE_SECONDS = 2
SIGN_IN_MINUTES = 30
CHECK_SECONDS = 180
ORDER_SECONDS = 45


class CollectError(RuntimeError):
    """Collection stopped; the message says why and what to do."""


@contextmanager
def open_browser(folder: Folder, store: str, person: str | None = None) -> Iterator[Any]:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as error:
        raise CollectError("Install the extra first: pip install 'family-finance-os[collectors]'") from error
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            str(folder.profile(store, person)), channel="chrome", headless=False
        )
        try:
            yield context.pages[0] if context.pages else context.new_page()
        except Error as error:
            if "has been closed" in str(error):
                raise CollectError("The browser window was closed.") from error
            raise CollectError(f"The browser failed: {str(error).splitlines()[0]}") from error
        finally:
            with suppress(Error):
                context.close()


def _wait_until(
    page: Any,
    ready: Callable[[], bool],
    what: str,
    seconds: float,
    say: Callable[[str], None] | None = None,
) -> None:
    """Wait for the page. Give `say` only at a sign-in, where a person can answer the store's check."""
    deadline = time.monotonic() + seconds
    checked_at = None
    while time.monotonic() < deadline:
        if page.is_closed():
            raise CollectError("The browser window was closed.")
        if re.search(r"access denied|robot check|robot or human|verify you are (a )?human", page.title(), re.I):
            if checked_at is None:
                checked_at = time.monotonic()
                if say:
                    say("The store shows a check or a block. If it is a check, only you can answer it, in the window.")
            if not say or time.monotonic() - checked_at > CHECK_SECONDS:
                raise CollectError(f"{page.url.split('?')[0]} blocked this browser. Nothing was worked around.")
            page.wait_for_timeout(500)
            continue
        checked_at = None
        if ready():
            return
        page.wait_for_timeout(500)
    where = f"{page.url.split('?')[0]}, titled {page.title()!r}"
    raise CollectError(f"Gave up waiting for {what}. The window shows {where}.")


def _open(page: Any, url: str, ready: Callable[[], bool], what: str) -> None:
    """Open a page, and once more if it does not finish. A block still stops it at once."""
    page.goto(url, wait_until="domcontentloaded")
    try:
        _wait_until(page, ready, what, ORDER_SECONDS)
    except CollectError as error:
        if "Gave up" not in str(error):
            raise
        page.wait_for_timeout(PAUSE_SECONDS * 1000)
        page.goto(url, wait_until="domcontentloaded")
        _wait_until(page, ready, what, ORDER_SECONDS)


def _sign_in(page: Any, url: str, ready: Callable[[], bool], say: Callable[[str], None]) -> None:
    """Open the page, and if the store wants a sign-in, wait for the person to do it."""
    page.goto(url, wait_until="domcontentloaded")
    try:
        _wait_until(page, ready, "the order list", 20, say)
        say("Already signed in.")
        return
    except CollectError as error:
        if "Gave up" not in str(error):
            raise
    say("Please sign in in the browser window. Collection starts by itself after that.")
    asked = time.monotonic()
    last_try = asked

    def signed_in() -> bool:
        nonlocal last_try
        # Stores often land on the home page after a sign-in, so look again from there.
        # Any other page may be one the person is still using, so leave it alone.
        home = re.fullmatch(r"https://www\.\w+\.com(/shop|/shopping)?/?", page.url.split("?")[0])
        if home and not ready() and time.monotonic() - last_try > 15:
            last_try = time.monotonic()
            page.goto(url, wait_until="domcontentloaded")
        return ready()

    _wait_until(page, signed_in, "the sign-in", SIGN_IN_MINUTES * 60, say)
    say("Signed in.")


def _in_range(day: date, since: date, until: date) -> bool:
    return since <= day <= until


def collect_meijer(page: Any, folder: Folder, since: date, until: date, say: Callable[[str], None]) -> None:
    seen: dict[str, Any] = {}

    def watch(response: Any) -> None:
        url = response.url.split("?")[0]
        if url.endswith("/receipts/v1/receipts") and response.request.method == "GET":
            seen["receipts status"] = response.status
        if response.status == 200 and response.request.method == "GET":
            if url.endswith("/receipts/v1/receipts"):
                seen["receipts"] = response
            elif url.endswith("/shoppingcart/v1/orders"):
                seen["orders"] = response

    page.on("response", watch)
    tab = page.get_by_role("tab", name="In-Store")
    _sign_in(page, MEIJER_ORDERS, lambda: tab.count() > 0 and "orders" in seen, say)
    online = seen["orders"].json()
    if online["pagination"]["totalPages"] > 1:
        say("Meijer has more than one page of online orders; only the newest page was read.")
    folder.save_list(
        "meijer_online",
        [
            {
                "id": o["code"],
                "day": _local_day(o["placed"]),
                "total": str(o["total"]["value"]),
                "items": o["totalItems"],
                "status": "delivered" if o["status"] in ("DELIVERED", "COMPLETED") else o["status"].lower(),
            }
            for o in online["orders"]
        ],
    )

    for row in folder.read_list("meijer_online"):
        if row["status"] != "delivered" or not _in_range(date.fromisoformat(row["day"]), since, until):
            continue
        path = folder.page_path("meijer_online", row["id"], ".txt")
        if _settled(path, row["day"]):
            continue
        page.wait_for_timeout(PAUSE_SECONDS * 1000)
        page.goto(f"{MEIJER_ORDERS}/order-details/{row['id']}", wait_until="domcontentloaded")
        body = page.locator("main")
        _wait_until(page, lambda: body.count() > 0 and "Order Total" in body.inner_text(), "an online order", 60)
        page.wait_for_timeout(1000)
        folder.write(path, body.inner_text().encode())
        say(f"Saved the online order from {row['day']}.")

    # The online orders come first, so trouble with the store receipts doesn't lose them.
    rows = page.get_by_test_id("receipt-row")
    for attempt in (1, 2):
        seen.pop("receipts", None)
        page.wait_for_timeout(PAUSE_SECONDS * 1000)
        page.goto(MEIJER_ORDERS, wait_until="domcontentloaded")
        _wait_until(page, lambda: tab.count() > 0, "the order page", 60)
        page.wait_for_timeout(PAUSE_SECONDS * 1000)  # an early click does nothing
        tab.click()
        try:
            _wait_until(page, lambda: "receipts" in seen and rows.count() > 0, "the store receipts", ORDER_SECONDS)
            break
        except CollectError as error:
            if "Gave up" not in str(error) or attempt == 2:
                answer = seen.get("receipts status", "none")
                raise CollectError(f"{error} Meijer's answer: {answer}; rows shown: {rows.count()}.") from error
    receipts = seen["receipts"].json()
    if rows.count() != len(receipts):
        raise CollectError(f"The page shows {rows.count()} receipts but the list has {len(receipts)}.")
    if len(receipts) >= 100:
        say("Meijer listed its limit of 100 receipts, so older ones may be missing.")
    # Meijer labels these times UTC, but they are the store's own clock.
    listed = [
        {"id": r["receiptId"], "day": r["transactionDate"][:10], "total": str(r["totalSpent"]), "items": r["numberOfItems"]}
        for r in receipts
    ]
    folder.save_list("meijer_store", listed)
    for index, row in enumerate(listed):
        if not _in_range(date.fromisoformat(row["day"]), since, until):
            continue
        target = folder.page_path("meijer_store", row["id"], ".pdf")
        if target.exists():  # a store receipt never changes
            continue
        page.wait_for_timeout(PAUSE_SECONDS * 1000)
        with page.expect_response(
            lambda r: "/receipts/v1/receipts/" in r.url and r.request.method == "GET", timeout=60_000
        ) as waiting:
            rows.nth(index).get_by_role("button").first.click()
        # The button answers with the receipt's own address; its popup is not needed.
        if row["id"] not in unquote(waiting.value.url):
            raise CollectError("The button opened a different receipt than its row.")
        pdf = page.context.request.get(waiting.value.json()["receiptUrl"])
        if not pdf.ok or not pdf.body().startswith(b"%PDF"):
            raise CollectError(f"The receipt from {row['day']} did not download (status {pdf.status}).")
        folder.write(target, pdf.body())
        for popup in page.context.pages:
            if popup != page:
                popup.close()
        say(f"Saved the store receipt from {row['day']}.")


def _local_day(text: str) -> str:
    """The day, on this computer's clock, for a time given in UTC."""
    return datetime.fromisoformat(text[:19] + "+00:00").astimezone().date().isoformat()


def collect_shipt(page: Any, folder: Folder, since: date, until: date, say: Callable[[str], None]) -> None:
    links = page.locator("a[href*='/account/orders/']")
    _sign_in(page, SHIPT_ORDERS, lambda: links.count() > 0, say)
    shown = -1
    while links.count() != shown:  # older orders load as the page is scrolled
        shown = links.count()
        page.mouse.wheel(0, 20_000)
        page.wait_for_timeout(PAUSE_SECONDS * 1000)
    numbers = {
        found[1]
        for link in links.all()
        if (found := re.search(r"/account/orders/(\d+)", link.get_attribute("href") or ""))
    }
    rows = []
    for number in sorted(numbers, reverse=True):
        page.wait_for_timeout(PAUSE_SECONDS * 1000)
        with page.expect_response(
            lambda r, n=number: f"/v1/order/{n}" in r.url and r.request.method == "GET" and r.status == 200,
            timeout=60_000,
        ) as waiting:
            page.goto(f"{SHIPT_ORDERS}/{number}", wait_until="domcontentloaded")
        raw = waiting.value.json()
        day = _local_day(raw.get("delivered_at") or raw["created_at"])
        rows.append({"id": number, "day": day, "total": None, "items": None, "status": raw["status"]})
        if raw["status"] == "delivered":
            folder.write(folder.page_path("shipt", number, ".json"), json.dumps(_without_address(raw)).encode())
            say(f"Saved the Shipt order from {day}.")
    folder.save_list("shipt", rows)


def _without_address(raw: dict[str, Any]) -> dict[str, Any]:
    """Keep what the budget needs, not the address or who delivered."""
    keep = ("id", "created_at", "delivered_at", "status", "display_values", "order_lines", "payment_methods")
    return {key: raw[key] for key in keep if key in raw}


# Anything not named here is collected, so a new word for "delivered" is never skipped.
WALMART_UNFINISHED = ("PLACED", "PREPARING", "SCHEDULED", "ON_THE_WAY", "DELAYED", "CANCELED")


def _walmart_data(page: Any) -> Any:
    """What the page was built from, which holds the same details it shows."""
    text = page.locator("script#__NEXT_DATA__").first.text_content(timeout=30_000)
    return json.loads(text)["props"]["pageProps"]


def collect_walmart(page: Any, folder: Folder, since: date, until: date, say: Callable[[str], None]) -> None:
    heading = page.get_by_role("heading", name=re.compile("purchase history", re.I))
    details = page.get_by_role("button", name=re.compile("^view details", re.I))
    _sign_in(page, WALMART_ORDERS, lambda: heading.count() > 0 and details.count() > 0, say)
    page.goto(WALMART_ORDERS, wait_until="domcontentloaded")  # a sign-in can leave an older page behind
    history = _walmart_data(page)["phRedesignInitialData"]["data"]["purchaseHistory"]
    listed: dict[str, Any] = {}
    while True:
        orders = history["orders"]
        listed.update({order["id"]: order for order in orders})
        # The list is only roughly newest first, so read a month past the start.
        newest = max((date.fromisoformat(o["orderDate"][:10]) for o in orders), default=date.min)
        if newest < since - timedelta(days=30) or not history["pageInfo"]["nextPageCursor"]:
            break
        page.wait_for_timeout(PAUSE_SECONDS * 1000)
        following = page.get_by_role("button", name="Next page")
        _wait_until(page, lambda b=following: b.count() > 0, "the next page of orders", 60)
        with page.expect_response(
            lambda r: "/PurchaseHistoryV3/" in r.url and r.status == 200, timeout=60_000
        ) as waiting:
            following.first.click()
        history = waiting.value.json()["data"]["purchaseHistory"]

    rows = []
    for number, order in listed.items():
        states = [(group.get("status") or {}).get("statusType") for group in order["groups"]]
        waiting_for = sorted((s for s in states if s in WALMART_UNFINISHED), key=lambda s: s == "CANCELED")
        finished = len(waiting_for) < len(states)
        rows.append(
            {
                "id": number,
                "day": order["orderDate"][:10],
                "total": f"{order['priceDetails']['orderTotal']['value']:.2f}",  # sent as 9.9900002 at times
                "items": order["itemCount"],
                "status": "delivered" if finished else waiting_for[0].lower() if waiting_for else "unknown",
            }
        )
    folder.save_list("walmart", rows)
    for row in rows:
        if row["status"] != "delivered" or not _in_range(date.fromisoformat(row["day"]), since, until):
            continue
        page.wait_for_timeout(PAUSE_SECONDS * 1000)
        order = listed[row["id"]]
        in_store = "?storePurchase=true" if order["isInStore"] else ""
        page.goto(f"{WALMART_ORDERS}/{row['id']}{in_store}", wait_until="domcontentloaded")
        _wait_until(page, lambda: page.locator("script#__NEXT_DATA__").count() > 0, "an order", 60)
        found = ((_walmart_data(page).get("initialData") or {}).get("data") or {}).get("order")
        if not found:
            raise CollectError(f"The order from {row['day']} did not open.")
        kept = walmart.keep(found, order.get("paymentMethods"))
        folder.write(folder.page_path("walmart", row["id"], ".json"), json.dumps(kept).encode())
        say(f"Saved the order from {row['day']}.")


AMAZON_CARDS = r"""() => {
  const number = /\b(?:D\d{2}|\d{3})-\d{7}-\d{7}\b/;
  const found = {};
  for (const card of document.querySelectorAll('.order-card, .js-order-card, [data-order-id], div.a-box-group')) {
    const id = (card.innerText.match(number) || [])[0];
    if (!id || found[id]) continue;
    const link = [...card.querySelectorAll('a')].find((a) => /order-details|order-summary|orderID=/i.test(a.href));
    found[id] = {id, text: card.innerText, href: link ? link.href : null};
  }
  return Object.values(found);
}"""

# Reads the items by what they are, a product link with a price beside it, rather
# than by where Amazon happens to place them today.
AMAZON_ORDER = r"""() => {
  const price = /\$\s*[\d,]+\.\d\d/;
  const extras = '[class*=carousel], [id*=carousel], [class*=p13n], [id*=sims], [id*=rhf], [id*=nav]';
  const product = (a) => (a.href.match(/\/(?:dp|gp\/product)\/(\w+)/) || [])[1];
  const buttons = /^(buy it again|view your item|view item|write a product review|track package|get product support|return.*)$/i;
  const links = [...document.querySelectorAll('a[href]')].filter(
    (a) => product(a) && a.innerText.trim() && !price.test(a.innerText) && !buttons.test(a.innerText.trim()) && !a.closest(extras));
  const titled = links.filter((a) => a.closest('[data-component=itemTitle]') || /ppx_hzod_title/.test(a.href));
  const titles = titled.length ? titled : links;
  const items = titles.map((a) => {
    let box = a;
    while (box.parentElement && !titles.some((b) => b !== a && box.parentElement.contains(b))) {
      if (price.test(box.innerText)) break;
      box = box.parentElement;
    }
    const text = box.innerText;
    const after = text.slice(text.indexOf(a.innerText.trim()) + a.innerText.trim().length);
    let whole = box;  // the count sits on the picture, which can be a step further out
    while (whole.parentElement && !titles.some((b) => b !== a && whole.parentElement.contains(b))) {
      if (whole.querySelector('.od-item-view-qty')) break;
      whole = whole.parentElement;
    }
    const badge = whole.querySelector('.od-item-view-qty');
    const count = badge ? badge.innerText.match(/\d+/) : text.match(/(?:qty|quantity)\s*:?\s*(\d+)/i);
    return {
      id: product(a), name: a.innerText.trim(),
      price: (after.match(price) || text.match(price) || [null])[0],
      quantity: count ? Number(count[1] || count[0]) : 1,
    };
  });
  const lines = document.body.innerText.split('\n').map((line) => line.trim()).filter(Boolean);
  const kept = [];
  const label = /^(items?\b.*subtotal|subtotal|shipping|free shipping|total before tax|estimated tax|tax|grand total|order total|refund|gift card|rewards?|promotion|.*(savings|coupon|discount|fee|tip|points|deposit))\b.*$/i;
  // Inside the order summary every line is a label or an amount, so a label nobody has seen before is kept.
  const first = lines.findIndex((line) => /^items?\b.*subtotal/i.test(line));
  const last = lines.findIndex((line, i) => i > first && /^(grand|order) total/i.test(line));
  lines.forEach((line, i) => {
    if (first >= 0 && i >= first && i <= last && last - first < 60) { kept.push(line); return; }
    if (!price.test(line) && !(label.test(line) && price.test(lines[i + 1] || ''))) return;
    kept.push(line);
  });
  const all = lines.join('\n');
  return {
    placed: (all.match(/(?:order placed|ordered on|digital order:?|placed on)\s*:?\s*([A-Z][a-z]+ \d{1,2}, \d{4})/i) || [])[1] || '',
    lines: kept,
    cards: [...all.matchAll(/(?:ending in|[•*]{2,})\s*(\d{4})\b/gi)].map((m) => m[1]),
    items,
  };
}"""


def collect_amazon(page: Any, folder: Folder, since: date, until: date, say: Callable[[str], None]) -> None:
    def address(year: int) -> str:
        return f"{AMAZON_ORDERS}?timeFilter=year-{year}"

    chosen = page.locator("select[name=timeFilter], select#time-filter, select[name=orderFilter]")
    _sign_in(page, address(until.year), lambda: chosen.count() > 0, say)
    listed: dict[str, Any] = {}
    for year in range(until.year, since.year - 1, -1):
        page.wait_for_timeout(PAUSE_SECONDS * 1000)
        _open(page, address(year), lambda: chosen.count() > 0, "the order list")
        if chosen.first.input_value() != f"year-{year}":
            raise CollectError(f"Amazon did not show the orders of {year}, so nothing was assumed about them.")
        while True:
            page.wait_for_timeout(PAUSE_SECONDS * 1000)
            cards = page.evaluate(AMAZON_CARDS)
            fresh = [card for card in cards if card["id"] not in listed]
            for card in fresh:
                day = amazon.long_date(card["text"])
                if day is None:
                    raise CollectError(f"The order list shows order {card['id']} without a date.")
                listed[card["id"]] = {**card, "day": day}
            following = page.locator("li.a-last:not(.a-disabled) a")
            # The list is newest first, so the rest is older still.
            if not fresh or min(listed[c["id"]]["day"] for c in cards) < since or not following.count():
                break
            # Open the address itself: a click is sometimes swallowed while the page is still loading.
            address_of_next = following.first.evaluate("a => a.href")
            _open(page, address_of_next, lambda: chosen.count() > 0, "the next page of orders")

    rows = []
    for number, card in listed.items():
        total = re.search(r"\btotal\s*:?\s*(\$[\d,]+\.\d\d)", card["text"], re.I)
        stopped = re.search(r"\bcancell?ed\b", card["text"], re.I)
        rows.append(
            {
                "id": number,
                "day": card["day"].isoformat(),
                "total": str(amazon.money(total[1])) if total else None,
                "items": None,
                "status": "canceled" if stopped and (total is None or not amazon.money(total[1])) else "delivered",
            }
        )
    folder.save_list("amazon", rows)
    body = page.locator("body")
    missed: list[str] = []
    in_a_row = 0
    for row in rows:
        if row["status"] != "delivered" or not _in_range(date.fromisoformat(row["day"]), since, until):
            continue
        path = folder.page_path("amazon", row["id"], ".json")
        if _settled(path, row["day"]):
            continue
        page.wait_for_timeout(PAUSE_SECONDS * 1000)
        link = listed[row["id"]]["href"] or f"https://www.amazon.com/your-orders/order-details?orderID={row['id']}"
        page.goto(link, wait_until="domcontentloaded")
        shown = lambda: bool(re.search(r"(grand|order) total", body.inner_text(), re.I))  # noqa: E731
        if "/ap/" in page.url:  # Amazon asks again for some orders
            say("Amazon wants you to sign in again in the browser window.")
            _wait_until(page, shown, "the sign-in", SIGN_IN_MINUTES * 60)
        try:
            _wait_until(page, shown, f"the order from {row['day']}", ORDER_SECONDS)
        except CollectError as error:
            if "Gave up" not in str(error):  # a block or a closed window ends it
                raise
            missed.append(row["day"])
            in_a_row += 1
            say(str(error))
            if in_a_row == 3:  # one odd page is skipped, but don't keep asking a store that stopped answering
                raise CollectError("Three orders in a row did not open, so it stopped. Saved orders are kept.") from error
            continue
        in_a_row = 0
        kept = {"id": row["id"], **page.evaluate(AMAZON_ORDER)}
        kept["placed"] = kept["placed"] or date.fromisoformat(row["day"]).strftime("%B %d, %Y")
        folder.write(path, json.dumps(kept).encode())
        say(f"Saved the order from {row['day']}.")
    if missed:
        raise CollectError(f"{len(missed)} orders did not open: {', '.join(missed)}. The others are saved.")


def _settled(path: Path, day: str) -> bool:
    """Saved just now, or long enough after the order that returns are behind it."""
    if not path.exists():
        return False
    saved = datetime.fromtimestamp(path.stat().st_mtime)
    return datetime.now() - saved < timedelta(days=1) or saved.date() - date.fromisoformat(day) > timedelta(days=60)


STORES = {"amazon": collect_amazon, "meijer": collect_meijer, "shipt": collect_shipt, "walmart": collect_walmart}
