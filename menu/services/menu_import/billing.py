"""Who pays for a menu scan, and when.

Per branch:
- ``free_images`` photos free for the life of the branch, used up only by
  scans that were applied to the menu (a discarded or failed scan gives its
  free photos back);
- at most ``daily_failures`` failed or discarded scans a day; after that a new
  scan is paid up front (``prepaid``) and refunded only when the platform is
  to blame (no provider, outage);
- other photos cost ``price_per_image`` (in the tenant's currency), taken
  from the business's service credit when the scan is applied.

Settings live in PlatformSetting "menu_scan" (superusers edit them).
"""
from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.db.models import Q, Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from menu.models.menu_import import OPEN_STATUSES, PLATFORM_FAILURE_CODES, MenuImport, MenuImportStatus

SETTINGS_KEY = "menu_scan"
DEFAULTS = {
    "enabled": True,
    "free_images": 2,
    "daily_failures": 5,
    "max_open": 3,
    "max_pages": 10,
    "price_per_image": {},          # {"IRT": "50000", "AED": "5"}
    "owners_see_history": False,    # owners see their own scan history
    "history_overrides": {},        # {"<tenant id>": true | false}
    # Whole-menu AI translation (menu.services.menu_translation).
    "translate_free_runs": 1,       # free runs per branch and language, for life
    "translate_price": {},          # price of a paid run, {"IRT": "100000"}
}


def get_settings() -> dict:
    from platform_settings.models import PlatformSetting

    row = PlatformSetting.objects.filter(key=SETTINGS_KEY).first()
    value = row.value if row and isinstance(row.value, dict) else {}
    return {**DEFAULTS, **{k: v for k, v in value.items() if k in DEFAULTS}}


def save_settings(data: dict, *, actor) -> dict:
    from platform_settings.models import PlatformSetting

    current = get_settings()
    errors = {}
    for name in ("enabled", "owners_see_history"):
        if name in data:
            current[name] = bool(data[name])
    for name, low, high in (("free_images", 0, 1000), ("daily_failures", 0, 100), ("max_open", 1, 50),
                            ("max_pages", 1, 30), ("translate_free_runs", 0, 100)):
        if name in data:
            try:
                value = int(data[name])
            except (TypeError, ValueError):
                errors[name] = "Whole number."
                continue
            if not low <= value <= high:
                errors[name] = f"Between {low} and {high}."
                continue
            current[name] = value
    for key in ("price_per_image", "translate_price"):
        if key not in data:
            continue
        prices = {}
        for code, raw in (data[key] or {}).items():
            if raw in (None, ""):
                continue
            try:
                value = Decimal(str(raw))
            except InvalidOperation:
                errors[key] = f"{code}: not a number."
                continue
            if value < 0:
                errors[key] = f"{code}: cannot be negative."
                continue
            prices[str(code).upper()[:10]] = format(value.normalize(), "f")
        current[key] = prices
    if "history_overrides" in data:
        current["history_overrides"] = {
            str(k): bool(v) for k, v in (data["history_overrides"] or {}).items() if v is not None
        }
    if errors:
        raise ValidationError(errors)
    PlatformSetting.objects.update_or_create(key=SETTINGS_KEY, defaults={"value": current})
    return current


def owners_see_history(tenant_id) -> bool:
    s = get_settings()
    override = (s.get("history_overrides") or {}).get(str(tenant_id))
    return bool(s["owners_see_history"] if override is None else override)


def _price(key: str, currency: str) -> Decimal | None:
    raw = (get_settings().get(key) or {}).get((currency or "").upper())
    try:
        return Decimal(str(raw)) if raw not in (None, "") else None
    except InvalidOperation:
        return None


def price_per_image(currency: str) -> Decimal | None:
    return _price("price_per_image", currency)


def translate_price(currency: str) -> Decimal | None:
    return _price("translate_price", currency)


def branch_currency(branch) -> str:
    """The currency the branch prices its menu in; scans are charged in it too."""
    return (getattr(branch, "currency", "") or "IRT").upper()


# ── Allowances ───────────────────────────────────────────────────────────────

def _day_start(branch) -> datetime:
    zone_name = getattr(branch, "time_zone", "") or getattr(branch.tenant, "time_zone", "") or "UTC"
    try:
        zone = ZoneInfo(zone_name)
    except Exception:  # noqa: BLE001 — an unknown zone falls back to UTC
        zone = ZoneInfo("UTC")
    today = timezone.now().astimezone(zone).date()
    return datetime.combine(today, time.min, tzinfo=zone)


def failures_today(branch) -> int:
    return (
        MenuImport.objects.filter(branch=branch, closed_at__gte=_day_start(branch))
        .filter(Q(status=MenuImportStatus.DISCARDED)
                | Q(status=MenuImportStatus.FAILED) & ~Q(error_code__in=PLATFORM_FAILURE_CODES))
        .count()
    )


def free_left(branch, *, exclude=None) -> int:
    """Free photos still available: lifetime allowance minus photos used by
    applied scans and photos reserved by scans still open."""
    used = (
        MenuImport.objects.filter(branch=branch)
        .filter(Q(status=MenuImportStatus.APPLIED) | Q(status__in=OPEN_STATUSES))
        .exclude(pk=getattr(exclude, "pk", None))
        .aggregate(n=Sum("free_pages_used"))["n"]
        or 0
    )
    return max(0, int(get_settings()["free_images"]) - used)


def quote(branch, pages: int) -> dict:
    """What a new scan of ``pages`` photos would cost this branch now."""
    from wallet import services as wallet

    s = get_settings()
    currency = branch_currency(branch)
    price = price_per_image(currency)
    prepaid = failures_today(branch) >= int(s["daily_failures"])
    free = 0 if prepaid else min(free_left(branch), pages)
    paid = pages - free
    amount = (price or Decimal(0)) * paid
    return {
        "pages": pages,
        "free_pages": free,
        "paid_pages": paid,
        "prepaid": prepaid,
        "price_per_image": None if price is None else format(price.normalize(), "f"),
        "amount": format(amount.normalize(), "f"),
        "currency": currency,
        "credit": format(wallet.credit_balance(branch.tenant, currency).normalize(), "f"),
        "can_pay": paid == 0 or price is not None,
    }


def status(branch) -> dict:
    """Numbers the scan screen shows before anything is uploaded."""
    from wallet import services as wallet

    s = get_settings()
    currency = branch_currency(branch)
    price = price_per_image(currency)
    failures = failures_today(branch)
    return {
        "enabled": bool(s["enabled"]),
        "free_left": free_left(branch),
        "free_images": int(s["free_images"]),
        "failures_today": failures,
        "daily_failures": int(s["daily_failures"]),
        "prepaid_now": failures >= int(s["daily_failures"]),
        "open": MenuImport.objects.filter(branch=branch, status__in=OPEN_STATUSES).count(),
        "max_open": int(s["max_open"]),
        "max_pages": int(s["max_pages"]),
        "price_per_image": None if price is None else format(price.normalize(), "f"),
        "currency": currency,
        "credit": format(wallet.credit_balance(branch.tenant, currency).normalize(), "f"),
    }


class CreditTooLow(ValidationError):
    status_code = 402
    default_code = "credit_too_low"


def charge(menu_import: MenuImport, *, actor) -> None:
    """Take the photos that are not free from the service credit (once)."""
    from wallet import services as wallet

    if not menu_import.paid_pages or menu_import.charge_tx_id:
        return
    price = menu_import.price_per_page
    if price is None:
        raise ValidationError({"detail": "Paid scans are not available yet.", "code": "no_price"})
    amount = price * menu_import.paid_pages
    if amount <= 0:
        return
    try:
        tx = wallet.charge_service(
            tenant=menu_import.tenant, currency=menu_import.currency, amount=amount,
            idempotency_key=f"menu_scan:{menu_import.id}",
            description=f"Menu scan, {menu_import.paid_pages} photo(s)", actor=actor,
            metadata={"menuImportId": str(menu_import.id), "branchId": str(menu_import.branch_id),
                      "pages": menu_import.paid_pages},
        )
    except wallet.InsufficientFunds as exc:
        raise CreditTooLow({
            "detail": "Not enough service credit. Top up, or move money from your income.",
            "code": "credit_too_low",
            "amount": format(amount.normalize(), "f"),
            "currency": menu_import.currency,
        }) from exc
    menu_import.charge_tx = tx


def refund(menu_import: MenuImport, *, reason: str) -> None:
    from wallet import services as wallet

    if menu_import.charge_tx_id and not menu_import.refund_tx_id:
        menu_import.refund_tx = wallet.refund_service(menu_import.charge_tx, reason=reason)
