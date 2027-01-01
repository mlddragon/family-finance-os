"""Put each item in a category: remembered answers, then rules, then unsure.

The store is never used to decide, only the item. An unsure item still counts;
it is marked, and nobody has to fix it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from family_finance_os.collectors.orders import Item

CATEGORIES = (
    "groceries",
    "household",
    "personal_care",
    "health",
    "pets",
    "baby",
    "clothing",
    "home",
    "electronics",
    "toys_games",
    "crafts",
    "fuel",
    "office",
    "party_gifts",
    "garden",
    "business",  # kept out of family spending; only a person or a suggestion puts an item here
    "other",
    "uncategorized",
)

# Whole words only, longest phrase first, so "hot dog buns" is never caught by "dog".
PHRASES: dict[str, str] = {
    "jewelry making": "crafts",
    "bracelet making": "crafts",
    "beads": "crafts",
    "charms": "crafts",
    "gift wrap": "party_gifts",
    "gift bag": "party_gifts",
    "gift bags": "party_gifts",
    "shoe charms": "clothing",
    "space heater": "home",
    "costume": "clothing",
    "costumes": "clothing",
    "shorts": "clothing",
    "pillow": "home",
    "pillows": "home",
    "lamp": "home",
    "led bulb": "household",
    "led bulbs": "household",
    "light bulbs": "household",
    "notebook": "office",
    "notebooks": "office",
    "shipping labels": "office",
    "bubble mailers": "office",
    "packing tape": "office",
    "fly swatter": "household",
    "fly swatters": "household",
    "poop bag": "pets",
    "poop bags": "pets",
    "pooper scooper": "pets",
    "hand soap": "personal_care",
    "hair tie": "personal_care",
    "hair ties": "personal_care",
    "vitamins": "health",
    "multivitamin": "health",
    "flower seeds": "garden",
    "vegetable seeds": "garden",
    "hot dog": "groceries",
    "hot dogs": "groceries",
    "dish soap": "household",
    "laundry": "household",
    "detergent": "household",
    "fabric softener": "household",
    "fabric softene": "household",
    "dryer sheets": "household",
    "paper towel": "household",
    "paper towels": "household",
    "toilet paper": "household",
    "bath tissue": "household",
    "trash bags": "household",
    "bleach": "household",
    "batteries": "household",
    "light bulb": "household",
    "sandwich bags": "household",
    "foil": "household",
    "shampoo": "personal_care",
    "conditioner": "personal_care",
    "deodorant": "personal_care",
    "toothpaste": "personal_care",
    "toothbrush": "personal_care",
    "body wash": "personal_care",
    "shave": "personal_care",
    "razor": "personal_care",
    "moisturizer": "personal_care",
    "lotion": "personal_care",
    "tampons": "personal_care",
    "allergy": "health",
    "ibuprofen": "health",
    "acetaminophen": "health",
    "vitamin": "health",
    "bandage": "health",
    "bandages": "health",
    "cough": "health",
    "dog food": "pets",
    "cat food": "pets",
    "cat litter": "pets",
    "dog treats": "pets",
    "diapers": "baby",
    "baby wipes": "baby",
    "socks": "clothing",
    "t-shirt": "clothing",
    "yarn": "crafts",
    "candle": "home",
    "toy": "toys_games",
    "toys": "toys_games",
    "toy set": "toys_games",
    "squishy": "toys_games",
    "fidget": "toys_games",
    "putty": "toys_games",
    "stuffed animal": "toys_games",
    "puzzle": "toys_games",
    "board game": "toys_games",
    "action figure": "toys_games",
    "dog toy": "pets",
    "dog toys": "pets",
    "cat toy": "pets",
    "cat toys": "pets",
    "dry cat": "pets",
    "wet cat": "pets",
    "dry dog": "pets",
    "wet dog": "pets",
    "dog treat": "pets",
    "cat treats": "pets",
    "stickers": "crafts",
    "loom": "crafts",
    "markers": "crafts",
    "crayons": "crafts",
    "crochet": "crafts",
    "floral": "home",
    "decor": "home",
    "table scatter": "home",
    "solar stake": "home",
    "tumbler": "home",
    "vase": "home",
    "picture frame": "home",
    "tp": "household",
    "napkins": "household",
    "erasers": "office",
    "pencils": "office",
    "insect repellent": "household",
    "sinus": "health",
    "cold & flu": "health",
    "antacid": "health",
    "beer": "groceries",
    "wine": "groceries",
}

# Looked at first. Some are sold in the food department, and some are named after another thing.
FIRST: dict[str, str] = {
    "keychain": "crafts",
    "keychains": "crafts",
    "apron": "home",
    "adhesive hooks": "home",
    "shower hook": "home",
    "shower hooks": "home",
    "birthday candle": "party_gifts",
    "birthday candles": "party_gifts",
    "coffee filter": "household",
    "coffee filters": "household",
}

DEPARTMENTS: dict[str, str] = {
    "PRODUCE": "groceries",
    "DAIRY": "groceries",
    "MEAT": "groceries",
    "SEAFOOD": "groceries",
    "BAKERY": "groceries",
    "DELI": "groceries",
    "FROZEN": "groceries",
    "PETS": "pets",
    "APPAREL": "clothing",
    "HEALTH": "health",
    "PERSONAL CARE": "personal_care",
    "HOUSEHOLD": "household",
    "HOME": "home",
    "ELECTRONICS": "electronics",
    "TOYS": "toys_games",
    "BABY": "baby",
    "CRAFTS": "crafts",
    "PARTY": "party_gifts",
    "FUEL": "fuel",
}


@dataclass(frozen=True)
class Sorted:
    category: str
    how: str  # remembered, suggested, phrase, food, department, unsure

    @property
    def unsure(self) -> bool:
        return self.how == "unsure"


def item_key(source: str, item: Item) -> str:
    if item.product_id:
        return f"{source}:id:{item.product_id}"
    return f"{source}:name:{' '.join(item.name.casefold().split())}"


class Memory:
    """Answers a person gave, kept in one private file. They always win.

    suggestions.json beside it holds what an assistant made of an item's full name.
    Those beat the word rules but never a person's answer.
    """

    def __init__(self, path: Path):
        self.path = path
        self.answers: dict[str, str] = json.loads(path.read_text()) if path.exists() else {}
        beside = path.with_name("suggestions.json")
        found = json.loads(beside.read_text()) if beside.exists() else {}
        self.suggested: dict[str, str] = {key: value for key, value in found.items() if value in CATEGORIES}

    def get(self, key: str) -> Optional[str]:
        return self.answers.get(key)

    def remember(self, key: str, category: str) -> None:
        if category not in CATEGORIES:
            raise ValueError(f"unknown category: {category}")
        self.answers[key] = category
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".new")
        temporary.write_text(json.dumps(self.answers, indent=1, sort_keys=True))
        temporary.replace(self.path)


def _phrase(phrases: dict[str, str], name: str) -> Optional[str]:
    for phrase in sorted(phrases, key=len, reverse=True):
        if re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", name, re.I):
            return phrases[phrase]
    return None


def sort_item(source: str, item: Item, memory: Memory) -> Sorted:
    if known := memory.get(item_key(source, item)):
        return Sorted(known, "remembered")
    if guess := memory.suggested.get(item_key(source, item)):
        return Sorted(guess, "suggested") if guess != "uncategorized" else Sorted(guess, "unsure")
    if category := _phrase(FIRST, item.name):
        return Sorted(category, "phrase")
    if item.food:
        return Sorted("groceries", "food")
    department = (item.department or "").upper()
    if department == "PETS":  # a dog's toy is not a child's toy
        return Sorted("pets", "department")
    if category := _phrase(PHRASES, item.name):
        return Sorted(category, "phrase")
    if department == "GROCERY" and item.taxable is False:  # soap and foil there are taxed, food is not
        return Sorted("groceries", "department")
    if category := DEPARTMENTS.get(department):
        return Sorted(category, "department")
    return Sorted("uncategorized", "unsure")
