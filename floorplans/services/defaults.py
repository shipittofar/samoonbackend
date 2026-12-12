"""Platform defaults for floor plans, set by a superuser.

``fixture_kinds``: the fixed things the editor's palette offers, in order.
A kind left out is no longer offered, but plans that already have it keep
it, can still edit it, and still show it.

``print``: the table QR cards' template: card size, whether the branch name
and the table's details are printed, and the line under the QR per
language (empty = the built-in wording).
"""
from __future__ import annotations

from django.db import transaction
from rest_framework.exceptions import ValidationError

from floorplans.models import FixtureKind

SETTINGS_KEY = "floorplans.defaults"
CARD_SIZES = ("small", "medium", "large")
LANGUAGES = ("fa", "en", "ar")
HINT_MAX = 120

BUILT_IN = {
    "fixture_kinds": list(FixtureKind.values),
    "print": {"size": "medium", "show_branch": True, "show_details": True, "hint": {lang: "" for lang in LANGUAGES}},
}


def _stored() -> dict:
    from platform_settings.models import PlatformSetting

    row = PlatformSetting.objects.filter(key=SETTINGS_KEY).first()
    return row.value if row and isinstance(row.value, dict) else {}


def current() -> dict:
    """What applies now: the stored values over the built-in ones.

    Read leniently: a kind removed from the code since it was saved is
    dropped, and a broken value falls back to the built-in one.
    """
    stored = _stored()
    kinds = stored.get("fixture_kinds")
    kinds = [k for k in FixtureKind.values if isinstance(kinds, list) and k in kinds] or list(BUILT_IN["fixture_kinds"])
    printed = stored.get("print") if isinstance(stored.get("print"), dict) else {}
    hint = printed.get("hint") if isinstance(printed.get("hint"), dict) else {}
    return {
        "fixture_kinds": kinds,
        "print": {
            "size": printed.get("size") if printed.get("size") in CARD_SIZES else BUILT_IN["print"]["size"],
            "show_branch": printed["show_branch"] if isinstance(printed.get("show_branch"), bool) else True,
            "show_details": printed["show_details"] if isinstance(printed.get("show_details"), bool) else True,
            "hint": {lang: hint[lang] if isinstance(hint.get(lang), str) else "" for lang in LANGUAGES},
        },
    }


def admin_view() -> dict:
    return {
        **current(),
        "built_in": BUILT_IN,
        "choices": {"fixture_kinds": list(FixtureKind.values), "card_sizes": list(CARD_SIZES), "languages": list(LANGUAGES)},
        "limits": {"hint": HINT_MAX},
    }


def _clean(data) -> dict:
    if not isinstance(data, dict):
        raise ValidationError({"detail": "Expected an object."})
    kinds = data.get("fixture_kinds")
    if not isinstance(kinds, list) or not all(isinstance(k, str) for k in kinds):
        raise ValidationError({"fixture_kinds": "A list of fixture kinds is required."})
    unknown = sorted(set(kinds) - set(FixtureKind.values))
    if unknown:
        raise ValidationError({"fixture_kinds": f"Unknown: {', '.join(unknown)}."})
    if not kinds:
        raise ValidationError({"fixture_kinds": "Keep at least one."})
    printed = data.get("print")
    if not isinstance(printed, dict):
        raise ValidationError({"print": "Expected an object."})
    if printed.get("size") not in CARD_SIZES:
        raise ValidationError({"print": {"size": f"One of: {', '.join(CARD_SIZES)}."}})
    flags = {}
    for flag in ("show_branch", "show_details"):
        if not isinstance(printed.get(flag), bool):
            raise ValidationError({"print": {flag: "True or false."}})
        flags[flag] = printed[flag]
    hint = printed.get("hint") or {}
    if not isinstance(hint, dict) or set(hint) - set(LANGUAGES):
        raise ValidationError({"print": {"hint": f"Languages: {', '.join(LANGUAGES)}."}})
    hints = {}
    for lang in LANGUAGES:
        text = hint.get(lang) or ""
        if not isinstance(text, str):
            raise ValidationError({"print": {"hint": {lang: "Text is required."}}})
        text = " ".join(text.split())
        if len(text) > HINT_MAX:
            raise ValidationError({"print": {"hint": {lang: f"At most {HINT_MAX} characters."}}})
        hints[lang] = text
    return {
        # Kept in the code's order, so the palette's order never depends on clicks.
        "fixture_kinds": [k for k in FixtureKind.values if k in kinds],
        "print": {"size": printed["size"], **flags, "hint": hints},
    }


def save(data, *, actor) -> dict:
    from platform_settings.models import PlatformSetting, PlatformSettingChange

    value = _clean(data)
    with transaction.atomic():
        row = PlatformSetting.objects.select_for_update().filter(key=SETTINGS_KEY).first()
        previous = row.value if row else None
        row = row or PlatformSetting(key=SETTINGS_KEY)
        row.value, row.updated_by = value, actor
        row.save()
        PlatformSettingChange.objects.create(key=SETTINGS_KEY, previous_value=previous, new_value=value, changed_by=actor)
    return admin_view()
