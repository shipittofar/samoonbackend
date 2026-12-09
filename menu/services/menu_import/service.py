"""Menu scan lifecycle: create → read (Celery) → edit → apply | discard."""
from __future__ import annotations

import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException, NotFound, ValidationError

from menu.models import Extra, ExtraGroup, ExtraGroupSelectionType, MenuCategory, MenuItem, MenuItemExtra, MenuItemExtraGroup
from menu.models.menu_import import OPEN_STATUSES, PLATFORM_FAILURE_CODES, MenuImport, MenuImportStatus
from menu.services.menu_import import billing, reading

logger = logging.getLogger(__name__)

# Photos still being processed: the read job waits this many times, 5 s apart.
WAIT_FOR_PHOTOS = 36
MAX_DRAFT_ITEMS = 800


class Conflict(APIException):
    status_code = 409
    default_detail = "Someone else changed this draft. Reload it and try again."
    default_code = "conflict"


class Unavailable(APIException):
    status_code = 503
    default_detail = "Menu scanning is not available right now."
    default_code = "unavailable"


# ── Create ───────────────────────────────────────────────────────────────────

def create(*, branch, user, asset_ids: list) -> MenuImport:
    from ai.router import providers_for
    from tenants.models import Branch
    from uploads.models import UploadAsset
    from uploads.state import UploadAssetStatus
    from wallet import services as wallet

    s = billing.get_settings()
    if not s["enabled"]:
        raise Unavailable()
    if not providers_for(branch.country_code):
        raise Unavailable({
            "detail": "Menu scanning is not available in this branch's country yet." if branch.country_code
            else "Set the branch's country first.",
            "code": "no_provider" if branch.country_code else "no_country",
        })
    ids = list(dict.fromkeys(str(a) for a in asset_ids or []))
    if not ids:
        raise ValidationError({"pages": "Add at least one photo."})
    if len(ids) > int(s["max_pages"]):
        raise ValidationError({"pages": f"At most {s['max_pages']} photos in one scan."})

    with transaction.atomic():
        # One create at a time per branch, so the open-draft limit holds.
        Branch.objects.select_for_update().filter(pk=branch.pk).first()
        if MenuImport.objects.filter(branch=branch, status__in=OPEN_STATUSES).count() >= int(s["max_open"]):
            raise ValidationError({
                "detail": f"Finish or discard your open scans first (at most {s['max_open']}).",
                "code": "too_many_open",
            })
        assets = {
            str(a.id): a for a in UploadAsset.objects.select_for_update().filter(
                id__in=ids, purpose="menu_scan", tenant_id=branch.tenant_id, entity_id=str(branch.id),
                status__in=(UploadAssetStatus.UPLOADED, UploadAssetStatus.PROCESSING, UploadAssetStatus.READY),
            )
        }
        if len(assets) != len(ids):
            raise ValidationError({"pages": "Some photos are missing or were not uploaded for this branch."})
        if _pages_used(branch, ids):
            raise ValidationError({"pages": "These photos were already used in another scan."})

        q = billing.quote(branch, len(ids))
        if not q["can_pay"]:
            raise ValidationError({"detail": "Your free scans are used up and paid scans are not available yet.",
                                   "code": "no_price"})
        price = billing.price_per_image(q["currency"])
        menu_import = MenuImport.objects.create(
            tenant=branch.tenant, branch=branch, created_by=user, pages=ids, pages_count=len(ids),
            prepaid=q["prepaid"], free_pages_used=q["free_pages"], paid_pages=q["paid_pages"],
            price_per_page=price if q["paid_pages"] else None, currency=q["currency"],
        )
        if q["prepaid"]:
            billing.charge(menu_import, actor=user)
            menu_import.save(update_fields=["charge_tx", "updated_at"])
        elif q["paid_pages"] and wallet.credit_balance(branch.tenant, q["currency"]) < price * q["paid_pages"]:
            raise billing.CreditTooLow({
                "detail": "Not enough service credit for the photos beyond your free ones.",
                "code": "credit_too_low", "amount": q["amount"], "currency": q["currency"],
            })
        # Keep the photos from expiring before the read job attaches them.
        UploadAsset.objects.filter(id__in=ids).update(expires_at=timezone.now() + timedelta(days=2))
        transaction.on_commit(lambda: _enqueue(menu_import.id))
    return menu_import


def _pages_used(branch, ids: list) -> bool:
    wanted = set(ids)
    for pages in MenuImport.objects.filter(branch=branch).values_list("pages", flat=True):
        if wanted & set(pages or []):
            return True
    return False


def _enqueue(import_id) -> None:
    from menu.tasks import read_menu_import

    read_menu_import.delay(str(import_id))


# ── Read (Celery) ────────────────────────────────────────────────────────────

class PhotosNotReady(Exception):
    pass


def read(import_id, *, last_try: bool = False) -> str:
    """Run the AI on a queued scan. Returns the new status.

    Raises PhotosNotReady while uploads are still being processed (the task
    retries)."""
    from ai import router
    from ai.engines import ImageInput
    from uploads.models import UploadAsset
    from uploads.object_store import open_object
    from uploads.state import UploadAssetStatus

    with transaction.atomic():
        menu_import = MenuImport.objects.select_for_update().filter(pk=import_id).first()
        if menu_import is None or menu_import.status != MenuImportStatus.QUEUED:
            return getattr(menu_import, "status", "missing")
        assets = {str(a.id): a for a in UploadAsset.objects.select_for_update().filter(id__in=menu_import.pages)}
        ordered = [assets.get(str(i)) for i in menu_import.pages]
        if any(a is None or a.status in (UploadAssetStatus.FAILED, UploadAssetStatus.EXPIRED,
                                         UploadAssetStatus.DETACHED) for a in ordered):
            _fail(menu_import, "bad_photo", "A photo could not be opened. Take it again.")
            return menu_import.status
        if any(a.status not in (UploadAssetStatus.READY, UploadAssetStatus.ATTACHED) for a in ordered):
            if last_try:
                _fail(menu_import, "internal_error", "The photos took too long to process.")
                return menu_import.status
            raise PhotosNotReady()
        for asset in ordered:  # kept for good, as the scan's record
            if asset.status == UploadAssetStatus.READY:
                asset.status = UploadAssetStatus.ATTACHED
                asset.attached_to_type = "menu.MenuImport"
                asset.attached_to_id = str(menu_import.id)
                asset.save(update_fields=["status", "attached_to_type", "attached_to_id", "updated_at"])
        menu_import.status = MenuImportStatus.READING
        menu_import.read_started_at = timezone.now()
        menu_import.save(update_fields=["status", "read_started_at", "updated_at"])

    branch = menu_import.branch
    try:
        images = []
        for asset in ordered:
            key = (asset.variant_keys or {}).get("optimized")
            media_type = "image/webp" if key else asset.mime_type
            with open_object(key or asset.storage_key) as fh:
                images.append(ImageInput(data=fh.read(), media_type=media_type))
        options = reading.tag_options(branch)
        routed = router.run(
            country_code=branch.country_code, images=images,
            instructions=reading.instructions_for(options), schema=reading.schema_for(options),
        )
    except router.NoProviderAnswered as exc:
        code = exc.code if not exc.provider_side else ("no_provider" if exc.code == "no_provider" else "provider_unavailable")
        with transaction.atomic():
            menu_import = MenuImport.objects.select_for_update().get(pk=import_id)
            menu_import.attempts = exc.attempts
            _fail(menu_import, code, exc.message)
        return MenuImportStatus.FAILED
    except Exception as exc:  # noqa: BLE001 — never leave a scan stuck in "reading"
        logger.exception("Menu scan %s failed", import_id)
        with transaction.atomic():
            menu_import = MenuImport.objects.select_for_update().get(pk=import_id)
            _fail(menu_import, "internal_error", str(exc)[:300])
        return MenuImportStatus.FAILED

    data = routed.result.data
    with transaction.atomic():
        menu_import = MenuImport.objects.select_for_update().get(pk=import_id)
        if menu_import.status != MenuImportStatus.READING:
            return menu_import.status
        menu_import.provider = routed.provider
        menu_import.provider_name = routed.provider.name
        menu_import.model = routed.result.model
        menu_import.usage = routed.result.usage
        menu_import.attempts = routed.attempts
        menu_import.raw_result = data
        menu_import.read_finished_at = timezone.now()
        if data.get("is_menu") is False:
            _fail(menu_import, "not_a_menu", "These photos do not look like a menu.")
            return menu_import.status
        draft = reading.build_draft(branch=branch, result=data, currency=menu_import.currency,
                                    pages_count=menu_import.pages_count)
        if not draft["items"]:
            _fail(menu_import, "nothing_found", "No items could be read from these photos.")
            return menu_import.status
        menu_import.draft = draft
        menu_import.draft_version = 1
        menu_import.summary = reading.summary(draft)
        menu_import.status = MenuImportStatus.READY
        menu_import.save()
        _notify(menu_import, "menu_scan_ready")
    return MenuImportStatus.READY


def _fail(menu_import: MenuImport, code: str, message: str) -> None:
    """Caller holds the row lock."""
    menu_import.status = MenuImportStatus.FAILED
    menu_import.error_code = code[:40]
    menu_import.error_message = message[:1000]
    menu_import.closed_at = timezone.now()
    menu_import.read_finished_at = menu_import.read_finished_at or timezone.now()
    if code in PLATFORM_FAILURE_CODES:
        billing.refund(menu_import, reason="Menu scan failed on the platform side")
    menu_import.save()
    _notify(menu_import, "menu_scan_failed")


def _notify(menu_import: MenuImport, type_: str) -> None:
    if not menu_import.created_by_id:
        return
    try:
        from notifications.services import notify

        notify(
            recipients=[menu_import.created_by],
            type_=type_,
            tenant=menu_import.tenant,
            branch=menu_import.branch,
            data={"branch": menu_import.branch.name, "count": (menu_import.summary or {}).get("items", 0),
                  "menu_import_id": str(menu_import.id)},
            link_id=menu_import.id,
            link_href=f"/console/menu/scan/{menu_import.id}",
        )
    except Exception:  # noqa: BLE001 — a notification never breaks the scan
        logger.exception("Menu scan notification failed for %s", menu_import.id)


# ── Edit / retry / discard ───────────────────────────────────────────────────

def _locked(branch, import_id) -> MenuImport:
    menu_import = MenuImport.objects.select_for_update().filter(pk=import_id, branch=branch).first()
    if menu_import is None:
        raise NotFound()
    return menu_import


def _check_version(menu_import: MenuImport, version) -> None:
    try:
        version = int(version)
    except (TypeError, ValueError):
        raise ValidationError({"version": "Send the draft version you edited."})
    if version != menu_import.draft_version:
        raise Conflict()


@transaction.atomic
def update_draft(*, branch, import_id, draft: dict, version) -> MenuImport:
    menu_import = _locked(branch, import_id)
    if menu_import.status != MenuImportStatus.READY:
        raise ValidationError({"detail": "Only a draft that is ready can be edited."})
    _check_version(menu_import, version)
    if not isinstance(draft, dict):
        raise ValidationError({"draft": "Not a draft."})
    categories = [c for c in draft.get("categories") or [] if isinstance(c, dict) and c.get("key")]
    items = [i for i in draft.get("items") or [] if isinstance(i, dict) and i.get("key")]
    if len(items) > MAX_DRAFT_ITEMS or len(categories) > MAX_DRAFT_ITEMS:
        raise ValidationError({"draft": f"At most {MAX_DRAFT_ITEMS} items."})
    keys = [str(i["key"])[:20] for i in items] + [str(c["key"])[:20] for c in categories]
    if len(keys) != len(set(keys)):
        raise ValidationError({"draft": "Every item and category needs its own key."})
    current = menu_import.draft or {}
    new = {
        "currency": current.get("currency") or menu_import.currency,
        "notices": current.get("notices") or [],
        "notes": current.get("notes") or [],
        "categories": [{"key": str(c["key"])[:20], "name": c.get("name"), "description": c.get("description"),
                        "translations": c.get("translations") or {}}
                       for c in categories],
        "items": [{
            "key": str(i["key"])[:20],
            "include": i.get("include", True),
            "category": str(i.get("category") or "")[:20],
            "name": i.get("name"),
            "description": i.get("description"),
            "price": _price_text(i.get("price")),
            "price_text": i.get("price_text") or "",
            "sizes": [{"name": s.get("name"), "price": _price_text(s.get("price")), "price_text": s.get("price_text") or ""}
                      for s in (i.get("sizes") or [])[:12] if isinstance(s, dict)],
            "page": i.get("page") if isinstance(i.get("page"), int) else 1,
            "unclear": bool(i.get("unclear")),
            "translations": i.get("translations") or {},
            "tags": i.get("tags") or [],
            "action": i.get("action"),
            "action_by_user": bool(i.get("action_by_user")),
        } for i in items],
        "missing": [{"id": str(m.get("id")), "hide": bool(m.get("hide"))}
                    for m in (draft.get("missing") or [])[:MAX_DRAFT_ITEMS] if isinstance(m, dict)],
    }
    menu_import.draft = reading.refresh(branch=branch, draft=new)
    menu_import.draft_version += 1
    menu_import.summary = reading.summary(menu_import.draft)
    menu_import.save(update_fields=["draft", "draft_version", "summary", "updated_at"])
    return menu_import


def _price_text(value) -> str | None:
    """A price typed by a person: "120000", "120,000", "۱۲۰٬۰۰۰" → "120000"."""
    if value in (None, ""):
        return None
    parsed, _ = reading.parse_price(str(value))
    return None if parsed is None else format(parsed.normalize(), "f")


@transaction.atomic
def retry(*, branch, import_id) -> MenuImport:
    """Read again a scan that failed on the platform side (no new charge)."""
    menu_import = _locked(branch, import_id)
    if menu_import.status != MenuImportStatus.FAILED or menu_import.error_code not in PLATFORM_FAILURE_CODES:
        raise ValidationError({"detail": "Only a scan that failed on our side can be read again."})
    if menu_import.refund_tx_id or menu_import.prepaid and not menu_import.charge_tx_id:
        raise ValidationError({"detail": "This scan was refunded; start a new one."})
    open_count = MenuImport.objects.filter(branch=branch, status__in=OPEN_STATUSES).count()
    if open_count >= int(billing.get_settings()["max_open"]):
        raise ValidationError({"detail": "Finish or discard your open scans first.", "code": "too_many_open"})
    menu_import.status = MenuImportStatus.QUEUED
    menu_import.error_code = ""
    menu_import.error_message = ""
    menu_import.closed_at = None
    menu_import.read_started_at = None
    menu_import.read_finished_at = None
    menu_import.save()
    transaction.on_commit(lambda: _enqueue(menu_import.id))
    return menu_import


@transaction.atomic
def discard(*, branch, import_id, user) -> MenuImport:
    menu_import = _locked(branch, import_id)
    if menu_import.status == MenuImportStatus.DISCARDED:
        return menu_import
    if menu_import.status != MenuImportStatus.READY:
        raise ValidationError({"detail": "Only a draft that is ready can be discarded."})
    menu_import.status = MenuImportStatus.DISCARDED
    menu_import.closed_at = timezone.now()
    menu_import.save(update_fields=["status", "closed_at", "updated_at"])
    return menu_import


# ── Apply ────────────────────────────────────────────────────────────────────

def size_group_label(language: str) -> str:
    return {"fa": "سایز", "ar": "الحجم"}.get((language or "")[:2], "Size")


@transaction.atomic
def apply(*, branch, import_id, user, version, visible: bool = False) -> MenuImport:
    """Write the reviewed draft into the branch menu, all or nothing.

    New items are hidden (is_active=False) unless ``visible``. Existing items
    get their price updated, plus printed translations and suggested tags
    they do not have yet (never overwritten or removed). Sizes become one
    required single-choice "Size" group per set of size names; the item's
    price is its smallest size and the other sizes carry the difference.
    Standard tags are created for the branch only when an item uses them;
    menu items marked "hide" in ``missing`` are hidden."""
    from menu.selectors.extra_group_dal import MenuItemExtraGroupDataAccessLayer
    from menu.selectors.item_dal import ItemDataAccessLayer
    from menu.i18n import MENU_LANGUAGES, add_missing
    from menu.models import Tag
    from menu.services.branch_menu_csv import _Writer
    from menu.services.standard_tags import STANDARD_TAGS, create_branch_tag, match_branch_tag

    menu_import = _locked(branch, import_id)
    if menu_import.status == MenuImportStatus.APPLIED:
        return menu_import
    if menu_import.status != MenuImportStatus.READY:
        raise ValidationError({"detail": "Only a draft that is ready can be added to the menu."})
    _check_version(menu_import, version)
    draft = reading.refresh(branch=branch, draft=menu_import.draft)
    problems = reading.blocking_problems(draft)
    if problems:
        raise ValidationError({"detail": "Fix the highlighted items first.", "code": "draft_incomplete",
                               "problems": problems})

    if not menu_import.prepaid:
        billing.charge(menu_import, actor=user)

    writer = _Writer(branch.id)
    categories = {c["key"]: c for c in draft["categories"]}
    category_rows: dict[str, MenuCategory] = {}
    language = getattr(branch, "language", "")
    size_groups: dict[tuple, tuple[ExtraGroup, list[Extra]]] = {}
    group_names = {tuple(reading.name_key(s["name"]) for s in i["sizes"]) for i in draft["items"]
                   if i.get("include") and i.get("action") == "create" and len(i.get("sizes") or []) >= 2}
    counts = {"created": 0, "updated": 0, "skipped": 0, "new_categories": 0, "size_groups": 0,
              "hidden": 0, "new_tags": 0}
    branch_tags = list(Tag.objects.filter(branch=branch))
    tag_rows: dict[str, Tag] = {}

    def tag_for(key: str) -> Tag | None:
        if key in tag_rows:
            return tag_rows[key]
        row = None
        if key.startswith("t") and key[1:].isdigit():
            row = next((t for t in branch_tags if t.pk == int(key[1:])), None)
        elif key in STANDARD_TAGS:
            row = match_branch_tag(key, branch_tags)
            if row is None:
                row = create_branch_tag(key, branch)
                branch_tags.append(row)
                counts["new_tags"] += 1
        tag_rows[key] = row
        return row

    def add_tags(row: MenuItem, keys: list) -> None:
        tags = [t for t in (tag_for(k) for k in keys or []) if t is not None]
        if tags:
            row.tags.add(*tags)

    def category_for(key: str) -> MenuCategory:
        if key in category_rows:
            return category_rows[key]
        entry = categories[key]
        row = None
        if entry.get("match"):
            row = MenuCategory.objects.filter(pk=entry["match"]["id"], branch=branch).first()
        if row is None:
            row = writer.new_category(entry["name"], entry.get("description") or "")
            MenuCategory.objects.filter(pk=row.pk).update(source_import_id=menu_import.id)
            counts["new_categories"] += 1
        if entry.get("translations") and add_missing(row, entry["translations"]):
            MenuCategory.objects.filter(pk=row.pk).update(translations=row.translations)
        category_rows[key] = row
        return row

    def size_group(sizes: list[dict]) -> tuple[ExtraGroup, list[Extra]]:
        key = tuple(reading.name_key(s["name"]) for s in sizes)
        if key not in size_groups:
            label = size_group_label(language)
            name = label if len(group_names) <= 1 else f"{label}: {' / '.join(s['name'] for s in sizes)}"[:255]
            translations = {}
            if len(group_names) <= 1:  # the plain "Size" label, in the other menu languages
                translations = {code: {"name": size_group_label(code)} for code in MENU_LANGUAGES
                                if size_group_label(code) != name}
            group = ExtraGroup.objects.create(
                branch_id=branch.id, name=name, selection_type=ExtraGroupSelectionType.SINGLE,
                required=True, min_selection=1, max_selection=1, translations=translations,
            )
            extras = [Extra.objects.create(branch_id=branch.id, group=group, name=s["name"], price=0, order=n)
                      for n, s in enumerate(sizes)]
            size_groups[key] = (group, extras)
            counts["size_groups"] += 1
        return size_groups[key]

    for item in draft["items"]:
        if not item.get("include") or item.get("action") == "skip":
            counts["skipped"] += 1
            continue
        base = reading.base_price(item)
        if item["action"] == "update_price":
            row = MenuItem.objects.filter(pk=item["match"]["id"], branch=branch).first()
            if row is None:
                raise ValidationError({"detail": f"“{item['name']}” is no longer on the menu.", "code": "draft_stale"})
            fields = []
            if row.price != base:
                row.price = base
                fields.append("price")
            if add_missing(row, item.get("translations") or {}):
                fields.append("translations")
            if fields:
                row.save(update_fields=[*fields, "updated_at"])
                writer.touched_items.add((row.category_id, row.id))
            add_tags(row, item.get("tags"))
            counts["updated"] += 1
            continue
        category = category_for(item["category"])
        row = ItemDataAccessLayer.create_item(
            branch_id=branch.id, category_id=category.id, name=item["name"], price=base,
            description=item.get("description") or "", is_active=bool(visible), available=True,
        )
        MenuItem.objects.filter(pk=row.pk).update(
            source_import_id=menu_import.id, translations=item.get("translations") or {},
        )
        add_tags(row, item.get("tags"))
        writer.touched_items.add((row.category_id, row.id))
        sizes = item.get("sizes") or []
        if len(sizes) >= 2:
            group, extras = size_group(sizes)
            MenuItemExtraGroup.objects.create(item=row, extra_group=group)
            MenuItemExtraGroupDataAccessLayer.sync_item_extras_from_groups(row.id, branch.id)
            for extra, size in zip(extras, sizes):
                delta = reading._price_value(size["price"]) - base
                MenuItemExtra.objects.filter(item=row, extra=extra).update(price_override=delta)
        counts["created"] += 1

    hide = [m["id"] for m in draft.get("missing") or [] if m.get("hide")]
    if hide:
        for row in MenuItem.objects.filter(pk__in=hide, branch=branch, is_active=True):
            row.is_active = False
            row.save(update_fields=["is_active", "updated_at"])
            writer.touched_items.add((row.category_id, row.id))
            counts["hidden"] += 1

    writer.refresh_caches()
    menu_import.draft = draft
    menu_import.summary = reading.summary(draft)
    menu_import.apply_result = {**counts, "visible": bool(visible)}
    menu_import.status = MenuImportStatus.APPLIED
    menu_import.applied_by = user
    menu_import.closed_at = timezone.now()
    menu_import.save()
    return menu_import


# ── Shapes for the API ───────────────────────────────────────────────────────

def _money(value):
    return None if value is None else format(value.normalize(), "f")


def page_links(menu_import: MenuImport) -> list[dict]:
    from uploads.models import UploadAsset
    from uploads.object_store import presigned_get_url

    assets = {str(a.id): a for a in UploadAsset.objects.filter(id__in=menu_import.pages)}
    out = []
    for number, asset_id in enumerate(menu_import.pages, start=1):
        asset = assets.get(str(asset_id))
        key = asset and ((asset.variant_keys or {}).get("optimized") or asset.storage_key)
        out.append({"page": number, "id": str(asset_id), "url": presigned_get_url(key) if key else None})
    return out


def serialize(menu_import: MenuImport, *, detail: bool = False, platform: bool = False) -> dict:
    data = {
        "id": str(menu_import.id),
        "branchId": str(menu_import.branch_id),
        "status": menu_import.status,
        "pagesCount": menu_import.pages_count,
        "summary": menu_import.summary or {},
        "errorCode": menu_import.error_code,
        "errorMessage": menu_import.error_message if menu_import.error_code not in PLATFORM_FAILURE_CODES or platform
        else "",
        "draftVersion": menu_import.draft_version,
        "prepaid": menu_import.prepaid,
        "freePages": menu_import.free_pages_used,
        "paidPages": menu_import.paid_pages,
        "pricePerPage": _money(menu_import.price_per_page),
        "currency": menu_import.currency,
        "charged": bool(menu_import.charge_tx_id) and not menu_import.refund_tx_id,
        "refunded": bool(menu_import.refund_tx_id),
        "applyResult": menu_import.apply_result or {},
        "canRetry": menu_import.status == MenuImportStatus.FAILED and menu_import.error_code in PLATFORM_FAILURE_CODES
        and not menu_import.refund_tx_id,
        "createdBy": _person(menu_import.created_by),
        "appliedBy": _person(menu_import.applied_by),
        "createdAt": menu_import.created_at.isoformat() if menu_import.created_at else None,
        "closedAt": menu_import.closed_at.isoformat() if menu_import.closed_at else None,
    }
    if detail:
        data["draft"] = menu_import.draft or {}
        data["pages"] = page_links(menu_import)
    if platform:
        data.update({
            "tenant": {"id": str(menu_import.tenant_id), "name": menu_import.tenant.name},
            "branch": {"id": str(menu_import.branch_id), "name": menu_import.branch.name,
                       "countryCode": menu_import.branch.country_code},
            "provider": menu_import.provider_name,
            "model": menu_import.model,
            "usage": menu_import.usage or {},
            "attempts": menu_import.attempts or [],
            "readSeconds": round((menu_import.read_finished_at - menu_import.read_started_at).total_seconds(), 1)
            if menu_import.read_started_at and menu_import.read_finished_at else None,
        })
        if detail:
            data["rawResult"] = menu_import.raw_result or {}
    return data


def _person(user) -> dict | None:
    if user is None:
        return None
    name = (user.get_full_name() if hasattr(user, "get_full_name") else "") or getattr(user, "phone_number", "") or ""
    return {"id": str(user.pk), "name": name}


def recover_stuck(*, minutes: int = 30) -> int:
    since = timezone.now() - timedelta(minutes=minutes)
    count = 0
    for import_id in MenuImport.objects.filter(
        status__in=(MenuImportStatus.READING, MenuImportStatus.QUEUED), updated_at__lt=since
    ).values_list("id", flat=True):
        with transaction.atomic():
            row = MenuImport.objects.select_for_update().filter(pk=import_id).first()
            if row is None or row.status not in (MenuImportStatus.READING, MenuImportStatus.QUEUED) \
                    or row.updated_at >= since:
                continue
            _fail(row, "internal_error", "Reading stopped unexpectedly.")
            count += 1
    return count
