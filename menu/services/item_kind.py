"""What a menu item is for service businesses (salon, clinic) and its typed
attributes. Mirrors the frontend vertical registry (src/verticals/registry.ts):
unknown keys are kept only when they are simple values, so a newer frontend
field is not lost, but nothing large or nested is stored."""
from __future__ import annotations

ITEM_KINDS = ("product", "service", "package")
BOOKABLE_KINDS = ("service", "package")

DEFAULT_DURATION_MINUTES = 30
DURATION_RANGE = (5, 1440)
MAX_KEYS = 20
MAX_TEXT = 1000


def clean_attributes(value) -> dict:
    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise ValueError("Attributes must be an object.")
    if len(value) > MAX_KEYS:
        raise ValueError("Too many attributes.")
    out: dict = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key or len(key) > 50:
            raise ValueError("Invalid attribute name.")
        if raw is None or raw == "":
            continue
        if key == "duration_minutes":
            try:
                minutes = int(raw)
            except (TypeError, ValueError):
                raise ValueError("duration_minutes must be a whole number.") from None
            if not DURATION_RANGE[0] <= minutes <= DURATION_RANGE[1]:
                raise ValueError(f"duration_minutes must be {DURATION_RANGE[0]}–{DURATION_RANGE[1]}.")
            out[key] = minutes
        elif isinstance(raw, bool) or isinstance(raw, (int, float)):
            out[key] = raw
        elif isinstance(raw, str):
            if len(raw) > MAX_TEXT:
                raise ValueError(f"{key} is too long.")
            out[key] = raw
        else:
            raise ValueError(f"{key} must be a simple value.")
    return out


def duration_of(item) -> int:
    """Minutes an appointment for this item takes."""
    try:
        minutes = int((item.attributes or {}).get("duration_minutes") or 0)
    except (TypeError, ValueError):
        minutes = 0
    return minutes if DURATION_RANGE[0] <= minutes <= DURATION_RANGE[1] else DEFAULT_DURATION_MINUTES


def is_bookable(item) -> bool:
    return item.item_kind in BOOKABLE_KINDS
