"""What an item is made of: a short list of names in the menu's own language,
used to show, search and filter the menu. It is what the menu says, not an
allergy statement: an item without a list may contain anything."""
from __future__ import annotations

import json
import re
from collections import Counter

from menu.utils.text import clean_text, name_key

MAX_INGREDIENTS = 40
MAX_LENGTH = 60
_SEPARATORS = re.compile(r"[,\u060c\u061b;\n]+")


def clean_ingredients(value) -> list[str]:
    """A list, a JSON list in a string (multipart forms) or text separated by
    commas -> unique trimmed names, in order."""
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                value = json.loads(text)
            except ValueError:
                value = text
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    found: dict[str, str] = {}
    for entry in value:
        if not isinstance(entry, str):
            continue
        for part in _SEPARATORS.split(entry):
            name = clean_text(part, MAX_LENGTH).strip(" .:-\u2022")
            if name_key(name):
                found.setdefault(name_key(name), name)
    return list(found.values())[:MAX_INGREDIENTS]


def has_all(item, wanted: list[str]) -> bool:
    """Whether the item lists every one of these ingredients."""
    own = {name_key(name) for name in item.ingredients or []}
    return all(name_key(name) in own for name in wanted)


def matches(item, query: str) -> bool:
    """Whether one of the item's ingredients contains the searched text."""
    key = name_key(query)
    return bool(key) and any(key in name_key(name) for name in item.ingredients or [])


def count(lists) -> list[dict]:
    """[{name, count}] over many items' lists, the most used first."""
    names: dict[str, str] = {}
    totals: Counter = Counter()
    for ingredients in lists:
        for name in ingredients or []:
            names.setdefault(name_key(name), name)
            totals[name_key(name)] += 1
    return [{"name": names[key], "count": n} for key, n in sorted(totals.items(), key=lambda kv: (-kv[1], names[kv[0]]))]
