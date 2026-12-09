"""Menu text in other languages.

Items, categories, option groups, options and tags keep their own text in
``name`` / ``description`` (whatever language the owner wrote) and other
languages in ``translations``::

    {"en": {"name": "Kebab", "description": "..."}, "ar": {"name": "كباب"}}

The public menu asks for a language with ``?lang=en`` (MenuLanguageMiddleware
makes it the active language for that request) and the output serializers
swap in the translation when there is one. Console requests never send
``lang``, so editors always see and save the owner's own text.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

# Languages a menu can be translated to (the storefront's languages).
MENU_LANGUAGES: dict[str, str] = {"fa": "Persian", "en": "English", "ar": "Arabic"}
FIELDS = ("name", "description")
MAX_LENGTH = {"name": 255, "description": 2000}

_active: ContextVar[str] = ContextVar("menu_language", default="")


def language_code(value) -> str:
    """``"en-US"`` → ``"en"`` when it is a menu language, else ``""``."""
    code = str(value or "").strip().lower().replace("_", "-").split("-")[0]
    return code if code in MENU_LANGUAGES else ""


def active_language() -> str:
    return _active.get()


@contextmanager
def use_language(code: str):
    token = _active.set(language_code(code))
    try:
        yield
    finally:
        _active.reset(token)


def translated(obj, field: str, language: str | None = None) -> str:
    """The text of ``field`` in ``language`` (the active one by default),
    falling back to the object's own text."""
    own = getattr(obj, field, "") or ""
    language = active_language() if language is None else language
    if not language:
        return own
    entry = (getattr(obj, "translations", None) or {}).get(language) or {}
    value = entry.get(field) if isinstance(entry, dict) else None
    return value if isinstance(value, str) and value.strip() else own


def localize(data: dict, obj, fields=FIELDS) -> dict:
    """Swap the active language's text into a serialized dict (in place)."""
    if active_language():
        for field in fields:
            if field in data:
                data[field] = translated(obj, field)
    return data


def clean_entry(value) -> dict:
    """One language's ``{"name", "description"}``: strings trimmed, empty dropped."""
    if not isinstance(value, dict):
        return {}
    entry = {}
    for field in FIELDS:
        text = value.get(field)
        if isinstance(text, str) and text.strip():
            entry[field] = text.strip()[: MAX_LENGTH[field]]
    return entry


def clean_translations(value) -> dict:
    """A whole ``translations`` value: known languages only, empty ones dropped."""
    if not isinstance(value, dict):
        return {}
    out = {}
    for code, entry in value.items():
        code = language_code(code)
        entry = clean_entry(entry)
        if code and entry:
            out[code] = entry
    return out


def set_translation(obj, language: str, entry: dict) -> bool:
    """Replace one language on ``obj.translations``; empty removes it.
    Returns True when something changed (the caller saves)."""
    language = language_code(language)
    if not language:
        return False
    current = dict(getattr(obj, "translations", None) or {})
    entry = clean_entry(entry)
    if entry == (current.get(language) or {}):
        return False
    if entry:
        current[language] = entry
    else:
        current.pop(language, None)
    obj.translations = current
    return True


def add_missing(obj, translations: dict) -> bool:
    """Add languages ``obj`` has no translation for yet (never overwrite)."""
    current = dict(getattr(obj, "translations", None) or {})
    changed = False
    for code, entry in clean_translations(translations).items():
        if not current.get(code):
            current[code] = entry
            changed = True
    if changed:
        obj.translations = current
    return changed
