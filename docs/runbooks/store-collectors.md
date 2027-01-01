# Store collectors (Meijer, Shipt, Walmart and Amazon)

Collects item-level purchases from the store accounts, checks that each order adds up to the cent, matches how it was paid to the card statements, and sorts the items into categories. It is a command, separate from the web app, and it does not write to the app's database yet.

## Set up

```bash
pip install -e ".[collectors]"
export DATA_ROOT="$HOME/some-private-folder"   # must be outside any repository
```

Google Chrome must be installed. Everything collected, including the browser profiles that hold the sign-ins, stays in `DATA_ROOT/collectors`. Treat that folder as private.

## Collect

```bash
python -m family_finance_os.collectors collect --since 2026-03-01 --until 2026-03-31
```

A Chrome window opens for each store. The first time, sign in there by hand; collection starts by itself. Later runs reuse the sign-in. Add `--store` with `meijer`, `shipt`, `walmart` or `amazon` for one store.

When two people have their own account at a store, add `--person` with a short name for the second one. Each keeps a separate sign-in, and the orders go in the same place. Each person signs in to their own account.

The collector never types a password, answers a check or hides what it is. If a store shows a check at sign-in, the window stays open for three minutes so the person can answer it. If a store blocks it, or shows a check later, it stops and says so.

## Check

```bash
python -m family_finance_os.collectors check --since 2026-03-01 --until 2026-03-31 --accounts accounts.json
```

`accounts.json` is private. It names which card belongs to which account, and the statements to compare with:

```json
{
  "cards": {"1111": "credit", "2222": "second"},
  "statements": [
    {"file": "credit-march.pdf", "kind": "card", "account": "credit", "merchant": "meijer|shipt"},
    {"file": "debit-march.pdf", "kind": "debit", "account": "debit", "merchant": "meijer|shipt"},
    {"file": "activity.csv", "kind": "activity_csv", "account": "second", "merchant": "meijer|shipt"}
  ]
}
```

`kind` is `card` (credit card PDF), `debit` (debit card PDF), `activity_csv` or `venmo_csv`. An optional `"food_field"` names the field in a Shipt product that marks it as food.

The report lists every order the store shows but the collector missed, every order that does not add up, payments with no charge, and charges with no order. It ends with the items and the category each was given. An item it is unsure about still counts.

## What Amazon leaves out

The Amazon part was written from older notes about Amazon's pages and has not had a real run yet, so expect to adjust it. Amazon does not name departments, so more of its items are unsure. A refund is spread over the whole order, because the page does not say which item it was for. Whole Foods store visits are not in the order list.

## When a store changes its pages

The order is reported as unreadable or not adding up, never guessed. Fix the reader for that store (`meijer_receipt.py`, `meijer_online.py`, `shipt.py`, `walmart.py` or `amazon.py`) and add a made-up example of the new shape to `tests/collectors`. Never copy a real order into a test.

## When Walmart blocks the collector

Walmart can show a check that keeps coming back, even when the person answers it. Then the collector's window does not work for Walmart. Don't disguise it. The order pages have to be read in the person's everyday browser, and saved in the same layout as `collect_walmart` writes; `check` then works on them unchanged.

## When an Amazon run stops partway

Start it again. Orders saved in the last day, or saved more than 60 days after they were placed, are not opened again. An order that does not open is named at the end and the rest is still collected; after three in a row the run stops.

## What Walmart leaves out

Store visits appear in a Walmart account only when Walmart linked them to it, so a store charge with no order is common. When an order page names two ways of paying without amounts, the order is reported instead of guessed. Walmart Cash is counted as a payment but never looked for on a statement.

The browser tests need a Chromium: `TEST_BROWSER=/path/to/chromium pytest tests/collectors`. They are skipped without one.

## Sorting suggestions

`suggestions.json`, next to `answers.json` in the private folder, can hold a category for an item that an assistant chose from its full name. It maps the item's key to a category. A suggestion beats the word rules, and a person's own answer in `answers.json` always beats a suggestion.
