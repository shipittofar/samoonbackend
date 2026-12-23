"""Addresses written the way each language writes them.

* Persian (Iran's order, large to small): «تهران، ونک، خیابان ولیعصر، پلاک ۱۲، طبقه ۳، واحد ۴، کد پستی …»
* English (small to large): "12 Valiasr Street, Unit 4, Floor 3, Vanak, Tehran, 1969833111, Iran"
* Arabic: Arabic labels and commas, small to large.

What people typed (street, district) is never translated; a part in the other
script is wrapped in Unicode isolate marks so it cannot reorder the line.
"""
from __future__ import annotations

import re
from typing import Any

from geo.text import keys_for, strip_place_words

HOME_COUNTRY = "IR"

_LABELS = {
    "fa": {"number": "پلاک", "floor": "طبقه", "unit": "واحد", "postal": "کد پستی"},
    "ar": {"number": "مبنى", "floor": "الطابق", "unit": "شقة", "postal": "الرمز البريدي"},
    "en": {"number": "No.", "floor": "Floor", "unit": "Unit", "postal": ""},
}
_ARABIC_SCRIPT = re.compile(r"[\u0600-\u06ff]")
_ARABIC_LETTER = re.compile(r"[\u0621-\u064a\u066e-\u06d3]")
_LATIN_LETTER = re.compile(r"[A-Za-z\u00c0-\u024f]")
_TO_FA_DIGITS = str.maketrans("0123456789٠١٢٣٤٥٦٧٨٩", "۰۱۲۳۴۵۶۷۸۹" * 2)
_TO_EN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "0123456789" * 2)
_FSI, _PDI = "\u2068", "\u2069"
_COMMA = re.compile(r"\s*[,،]\s*")
_HOUSE_NUMBER = re.compile(r"^\d+(?:[-/]\d+)?[A-Za-z]?$")
_POSTAL = re.compile(r"^\d{5}(?:-?\d{4,5})?$|^\d{4}$")
# Administrative levels map servers list that nobody writes in an address.
_ADMIN_PART = re.compile(
    r"^(?:شهرستان|بخش|دهستان|استان|منطقه)\s|^شهر\s|^(?:district|region|zone)\s+\d+$|\b(?:county|district|province|rural district)$", re.IGNORECASE,
)


_DETAILS = (
    ("number", re.compile(r"(?:پلاک|مبنى)\s*([0-9۰-۹٠-٩]+)|\b(?:no\.?|number|plaque|pelak)\s*([0-9]+)\b", re.IGNORECASE)),
    ("floor", re.compile(r"(?:طبقه|الطابق)\s*([0-9۰-۹٠-٩]+)|\bfloor\s*([0-9]+)\b", re.IGNORECASE)),
    ("unit", re.compile(r"(?:واحد|شقة)\s*([0-9۰-۹٠-٩]+)|\b(?:unit|apt\.?|suite)\s*([0-9]+)\b", re.IGNORECASE)),
)


def language_of(language: str | None) -> str:
    lang = (language or "fa").split(",")[0].split("-")[0].strip().lower()
    return lang if lang in _LABELS else "en"


def script_of(text: str | None) -> str:
    """"arabic" (Persian too), "latin", or "" when the text has no letters."""
    arabic, latin = len(_ARABIC_LETTER.findall(text or "")), len(_LATIN_LETTER.findall(text or ""))
    if not arabic and not latin:
        return ""
    return "arabic" if arabic >= latin else "latin"


def script_for(language: str) -> str:
    return "latin" if language_of(language) == "en" else "arabic"


def _digits(text: str, lang: str) -> str:
    if lang == "fa":
        # "Unit 12B" typed in Latin keeps its digits.
        return text if _LATIN_LETTER.search(text) else text.translate(_TO_FA_DIGITS)
    return text.translate(_TO_EN_DIGITS) if lang == "en" and not _ARABIC_LETTER.search(text) else text


def join_parts(parts: list[str], language: str) -> str:
    """Comma-joined in the language's own comma; the other script isolated."""
    lang = language_of(language)
    own = script_for(lang)
    out: list[str] = []
    seen: list[set[str]] = []
    for part in parts:
        text = _digits(" ".join((part or "").split()), lang)
        if not text:
            continue
        keys = keys_for(text)
        if any(keys & s for s in seen):  # "Tehran, Tehran"
            continue
        seen.append(keys)
        script = script_of(text)
        out.append(f"{_FSI}{text}{_PDI}" if script and script != own else text)
    return (", " if lang == "en" else "، ").join(out)


def plain(text: str) -> str:
    """Without the isolate marks, for form fields and storage."""
    return text.replace(_FSI, "").replace(_PDI, "")


def _labelled(kind: str, value: str, lang: str) -> str:
    value = (value or "").strip()
    # "پلاک ۱۲" / "Unit 4" typed with its label is kept as typed.
    if not value or re.match(r"[^\W\d_]{2,}", value):
        return value
    label = _LABELS[lang][kind]
    return f"{label} {value}".strip()


def _country_name(country: str, lang: str) -> str:
    from tenants.countries import ALIASES, COUNTRIES, resolve_country_code

    code = resolve_country_code(country)
    if not code:
        return country
    if lang == "en":
        return COUNTRIES[code]
    # The first Arabic-script alias of a country is its Persian name.
    fa = next((n for n, c in ALIASES.items() if c == code and _ARABIC_LETTER.search(n)), "")
    if lang == "ar":
        arabic = [n for n, c in ALIASES.items() if c == code and re.search("[كية]|ال|إ|أ", n) and "ی" not in n and "ک" not in n]
        return arabic[0] if arabic else fa or COUNTRIES[code]
    return fa or COUNTRIES[code]


def format_postal_address(data: dict[str, Any], language: str | None = "fa") -> str:
    """One line from the parts of an address book entry or order address."""
    from tenants.countries import resolve_country_code

    lang = language_of(language)

    def get(key: str) -> str:
        return str(data.get(key) or "").strip()

    street, district, city, province = get("street"), get("district"), get("city"), get("province")
    # A number the street text already carries ("ولیعصر پلاک ۱۲") is not said twice.
    written = {kind for kind, pattern in _DETAILS if pattern.search(street)}
    number = "" if "number" in written else get("building_number")
    floor = "" if "floor" in written else _labelled("floor", get("floor"), lang)
    unit = "" if "unit" in written else _labelled("unit", get("unit"), lang)
    postal = get("postal_code")
    if not postal.strip("0- "):  # "00000" stands for "not given"
        postal = ""
    country = get("country")
    home = resolve_country_code(country) == HOME_COUNTRY
    country = _country_name(country, lang) if country else ""

    if lang == "en":
        if number and _HOUSE_NUMBER.match(number.translate(_TO_EN_DIGITS)) and script_of(street) != "arabic":
            street, number = f"{number} {street}", ""
        parts = [street, _labelled("number", number, lang), unit, floor, district, city, province, postal, country]
    else:
        number = _labelled("number", number, lang)
        postal = f"{_LABELS[lang]['postal']} {postal}" if postal else ""
        if lang == "fa":
            parts = ["" if home else country, province, city, district, street, number, floor, unit, postal]
        else:
            parts = [street, number, floor, unit, district, city, province, postal, country]
    return join_parts(parts, lang)


def street_segments(text: str | None, *, places: list[str], language: str | None = "fa") -> list[str]:
    """The parts of a one-line address without its city, province and country.

    A line copied from the map server ("۱۲, خیابان ولیعصر, ونک, منطقه ۳, شهر تهران,
    شهرستان تهران, استان تهران, 19698, ایران") also loses its administrative
    parts and post code and is put in the language's order. A line somebody
    wrote keeps its order.
    """
    from tenants.countries import resolve_country_code

    lang = language_of(language)
    segments = [s for s in _COMMA.split(" ".join((text or "").split())) if s]
    from_map = len(segments) >= 4 and bool(resolve_country_code(segments[-1]))
    known: set[str] = set()
    for place in places:
        known |= keys_for(place)

    def is_place(segment: str) -> bool:
        return bool(keys_for(segment) & known) or bool(from_map and keys_for(strip_place_words(segment)) & known)

    if len(segments) > 1 and resolve_country_code(segments[-1]):
        segments = segments[:-1]
    kept = [s for s in segments if not is_place(s)]
    if not from_map:
        return kept
    first = kept[0].translate(_TO_EN_DIGITS) if kept else ""
    number = kept.pop(0) if len(kept) > 1 and _HOUSE_NUMBER.match(first) else ""
    kept = [s for s in kept if not _ADMIN_PART.search(s) and not _POSTAL.match(s.translate(_TO_EN_DIGITS))]
    if lang == "fa":
        kept.reverse()
    if not number:
        return kept
    if lang == "en" and kept:
        return [f"{number} {kept[0]}", *kept[1:]]
    label = _labelled("number", number, lang)
    return [*kept, label] if lang == "fa" else [*kept[:1], label, *kept[1:]]


def street_line(result: dict[str, Any], language: str | None = "fa") -> str:
    """The street-level line of a reverse geocoding result (no city or country)."""
    lang = language_of(language)
    street, district, number = (str(result.get(k) or "") for k in ("street", "district", "building_number"))
    if street:
        return format_postal_address({"street": street, "district": district, "building_number": number}, lang)
    places = [str(result.get(k) or "") for k in ("city", "province")]
    return join_parts(street_segments(result.get("formatted_address"), places=places, language=lang) or [district], lang)


def numbered_details(text: str | None, language: str | None, *, already: str = "") -> list[str]:
    """House number, floor and unit written in ``text``, labelled in ``language``."""
    lang = language_of(language)
    out = []
    for kind, pattern in _DETAILS:
        match = pattern.search(text or "")
        if match and not pattern.search(already):
            out.append(_labelled(kind, next(g for g in match.groups() if g).translate(_TO_EN_DIGITS), lang))
    return out


def format_branch_address(*, address: str, line: str, city: str, places: list[str], language: str | None) -> str:
    """A business branch's address, city included.

    ``address`` is what the owner wrote; ``line`` is the same place's street
    line in ``language`` (from the map pin), used when the owner wrote it in
    the other script.
    """
    lang = language_of(language)
    script = script_of(address)
    if line and script and script != script_for(lang):
        parts = [*_COMMA.split(plain(line)), *numbered_details(address, lang, already=line)]
    else:
        parts = street_segments(address, places=[city, *places], language=lang)
    return join_parts([city, *parts] if lang == "fa" else [*parts, city], lang)
