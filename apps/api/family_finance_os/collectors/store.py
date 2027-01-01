"""Where collected pages are kept: a private folder outside any repository."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from family_finance_os.runtime import find_repo_root, validate_data_root


class Folder:
    def __init__(self, data_root: Path):
        root = data_root.expanduser().resolve()
        # Real purchases must never land in a checkout, whichever folder this runs from.
        validate_data_root(root, repo_root=find_repo_root(root) or find_repo_root(Path(__file__).parent))
        self.root = root / "collectors"
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)

    def profile(self, store: str, person: str | None = None) -> Path:
        """Each person keeps their own sign-in. What they bought goes in the same place."""
        if person is not None and not re.fullmatch(r"[a-z0-9]{1,20}", person):
            raise ValueError("a person is up to 20 small letters or digits")
        return self._made(self.root / (f"browser-{store}-{person}" if person else f"browser-{store}"))

    def raw(self, source: str) -> Path:
        return self._made(self.root / "raw" / source)

    def list_path(self, source: str) -> Path:
        return self.raw(source) / "list.json"

    def save_list(self, source: str, rows: list[dict[str, Any]]) -> None:
        """Keep every row ever seen, so an order that leaves the store's list is not lost."""
        known = {row["id"]: row for row in self.read_list(source)}
        known.update({row["id"]: row for row in rows})
        self.write(self.list_path(source), json.dumps(list(known.values()), indent=1).encode())

    def read_list(self, source: str) -> list[dict[str, Any]]:
        path = self.list_path(source)
        return json.loads(path.read_text()) if path.exists() else []

    def page_path(self, source: str, order_id: str, suffix: str) -> Path:
        safe = order_id if re.fullmatch(r"[\w-]{1,40}", order_id) else hashlib.sha256(order_id.encode()).hexdigest()[:24]
        return self.raw(source) / f"{safe}{suffix}"

    def write(self, path: Path, content: bytes) -> None:
        temporary = path.with_name(path.name + ".new")
        temporary.write_bytes(content)
        temporary.replace(path)

    @staticmethod
    def _made(path: Path) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        return path
