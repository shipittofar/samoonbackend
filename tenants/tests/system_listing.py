"""Settings answers without the values the system works out for Discover."""
import copy

from tenants.settings_cleanup import SYSTEM_MARKETPLACE_KEYS


def typed_settings(settings: dict) -> dict:
    """What the owner stored: the answer without the system's listing values
    (tenants.services.discover_facts), which are on every answer."""
    out = copy.deepcopy(dict(settings))
    listing = {k: v for k, v in (out.pop("marketplace", None) or {}).items() if k not in SYSTEM_MARKETPLACE_KEYS}
    if listing:
        out["marketplace"] = listing
    return out
