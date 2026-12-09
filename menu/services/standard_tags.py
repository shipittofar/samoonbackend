"""Common menu tags the AI may suggest even when the branch has no such tag yet.

A suggested standard tag is created for the branch only when a person applies
the scan with it. A branch tag whose name matches a standard tag (in any
language) is used instead of creating a new one.
"""
from __future__ import annotations

STANDARD_TAGS: dict[str, dict] = {
    "vegetarian": {"icon": "🥦", "names": {"fa": "گیاهی", "en": "Vegetarian", "ar": "نباتي"},
                   "hint": "no meat, poultry or fish"},
    "vegan": {"icon": "🌱", "names": {"fa": "وگان", "en": "Vegan", "ar": "نباتي صرف"},
              "hint": "no animal products at all"},
    "spicy": {"icon": "🌶️", "names": {"fa": "تند", "en": "Spicy", "ar": "حار"},
              "hint": "marked spicy or hot"},
    "gluten_free": {"icon": "🌾", "names": {"fa": "بدون گلوتن", "en": "Gluten-free", "ar": "خالٍ من الغلوتين"},
                    "hint": "marked gluten-free"},
    "dairy_free": {"icon": "🥛", "names": {"fa": "بدون لبنیات", "en": "Dairy-free", "ar": "خالٍ من الألبان"},
                   "hint": "marked dairy-free"},
    "contains_nuts": {"icon": "🥜", "names": {"fa": "دارای مغزها", "en": "Contains nuts", "ar": "يحتوي على مكسرات"},
                      "hint": "contains nuts"},
    "chef_special": {"icon": "👨‍🍳", "names": {"fa": "پیشنهاد سرآشپز", "en": "Chef's special", "ar": "طبق الشيف"},
                     "hint": "marked as chef's special or recommended"},
    "bestseller": {"icon": "⭐", "names": {"fa": "پرفروش", "en": "Bestseller", "ar": "الأكثر مبيعًا"},
                   "hint": "marked as popular or bestseller on the menu"},
}


def standard_name(code: str, language: str) -> str:
    names = STANDARD_TAGS[code]["names"]
    return names.get(language) or names["en"]


def match_branch_tag(code: str, branch_tags) -> object | None:
    """The branch's own tag for a standard tag, matched by name in any language."""
    from menu.services.menu_import.reading import name_key

    keys = {name_key(n) for n in STANDARD_TAGS[code]["names"].values()}
    for tag in branch_tags:
        names = [tag.name] + [((tag.translations or {}).get(lang) or {}).get("name", "") for lang in ("fa", "en", "ar")]
        if any(name_key(n) in keys for n in names if n):
            return tag
    return None


def create_branch_tag(code: str, branch):
    """Create the standard tag for ``branch`` in its language, with the others
    as translations."""
    from menu.i18n import MENU_LANGUAGES
    from menu.models import Tag

    spec = STANDARD_TAGS[code]
    base = branch.language if getattr(branch, "language", "") in MENU_LANGUAGES else "fa"
    translations = {lang: {"name": name} for lang, name in spec["names"].items() if lang != base}
    return Tag.objects.create(
        branch=branch, name=spec["names"].get(base) or spec["names"]["en"], icon=spec["icon"],
        translations=translations,
    )
