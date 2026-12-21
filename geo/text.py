"""Name normalization shared by the loader, search and matching."""
from __future__ import annotations

import re
import unicodedata

# Words map servers put before a place name ("شهر بابل", "City of …").
_PREFIXES_FA = ("شهرستان ", "شهر ", "روستای ", "روستا ", "بخش ", "دهستان ", "استان ")
_PREFIXES_EN = ("city of ", "town of ", "shahrestan-e ", "shahr-e ")
_SUFFIXES_EN = (" city", " county", " province")

_ARABIC_FORMS = str.maketrans({"ي": "ی", "ى": "ی", "ك": "ک", "ة": "ه", "ۀ": "ه", "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا"})


def norm(text: str | None) -> str:
    """Lowercase, no accents, ZWNJ as space, Arabic letter forms as Persian, single spaces."""
    value = unicodedata.normalize("NFKD", text or "")
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.replace("‌", " ").replace("‏", "").replace("‎", "").translate(_ARABIC_FORMS)
    value = re.sub(r"[\-_'’`.,()]+", " ", value.lower())
    return " ".join(value.split())


def strip_place_words(text: str | None) -> str:
    """"شهر بابل" / "Babol City" → "بابل" / "Babol" (only when something is left)."""
    value = " ".join((text or "").replace("‌", " ").split())
    low = value.lower()
    for prefix in _PREFIXES_FA + _PREFIXES_EN:
        if low.startswith(prefix) and len(value) > len(prefix) + 1:
            return value[len(prefix):].strip()
    for suffix in _SUFFIXES_EN:
        if low.endswith(suffix) and len(value) > len(suffix) + 1:
            return value[: -len(suffix)].strip()
    return value


def keys_for(text: str | None) -> set[str]:
    """Every normalized form a typed name could match: as written and without place words."""
    out = {norm(text), norm(strip_place_words(text))}
    # Persian ezafe in transliterations: "Bandar-e Anzali" = "Bandar Anzali".
    out |= {f" {k} ".replace(" e ", " ").strip() for k in list(out)}
    out |= {k.replace(" ", "") for k in list(out)}
    return {k for k in out if k}
