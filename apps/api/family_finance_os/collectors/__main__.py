"""python -m family_finance_os.collectors collect|check --since YYYY-MM-DD --until YYYY-MM-DD"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

from family_finance_os.collectors.browser import STORES, CollectError, open_browser
from family_finance_os.collectors.report import as_text, build_report
from family_finance_os.collectors.store import Folder


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m family_finance_os.collectors", description=__doc__)
    parser.add_argument("action", choices=("collect", "check"))
    parser.add_argument("--store", choices=sorted(STORES), action="append", help="collect only this store")
    parser.add_argument("--person", help="whose sign-in to use, when a store has more than one account")
    parser.add_argument("--since", type=date.fromisoformat, required=True)
    parser.add_argument("--until", type=date.fromisoformat, required=True)
    parser.add_argument("--accounts", type=Path, help="JSON file naming the cards and statements to match")
    options = parser.parse_args(arguments)
    if "DATA_ROOT" not in os.environ:
        parser.error("set DATA_ROOT to a private folder outside any repository")
    folder = Folder(Path(os.environ["DATA_ROOT"]))

    if options.action == "collect":
        failed = False
        for store in options.store or sorted(STORES):
            say = lambda text, store=store: print(f"{store}: {text}", flush=True)  # noqa: E731
            try:
                with open_browser(folder, store, options.person) as page:
                    STORES[store](page, folder, options.since, options.until, say)
            except CollectError as error:
                say(f"STOPPED. {error}")
                failed = True
        return int(failed)

    accounts = json.loads(options.accounts.read_text()) if options.accounts else {}
    base = options.accounts.parent if options.accounts else Path()
    report = build_report(folder, options.since, options.until, accounts, base)
    target = folder.root / f"report-{options.since}-to-{options.until}.md"
    text = as_text(report, options.since, options.until)
    folder.write(target, text.encode())
    print(text.split("\n## Items")[0])
    print(f"Full report: {target}")
    return int(bool(report.problems))


if __name__ == "__main__":
    sys.exit(main())
