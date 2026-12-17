"""Comparable menu text: names written slightly differently still match."""
from __future__ import annotations

import re
import unicodedata

NAME_MAX = 255
_SPACES = re.compile(r"\s+")
_KEY_DROP = re.compile(r"[\s‌‍ـ\-_.،,()]+")


def clean_text(value, limit: int) -> str:
    """Printable, single-spaced, Persian letters unified, length-limited."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = text.replace("ي", "ی").replace("ى", "ی").replace("ك", "ک").replace("ـ", "")
    text = "".join(ch for ch in text if ch in "‌‍" or unicodedata.category(ch)[0] != "C")
    text = _SPACES.sub(" ", text).replace(" ‌", " ").replace("‌ ", " ").strip()
    return text[:limit]


def name_key(value) -> str:
    """What two names have to share to be "the same" (case, spaces, ZWNJ ignored)."""
    return _KEY_DROP.sub("", clean_text(value, NAME_MAX).lower())
