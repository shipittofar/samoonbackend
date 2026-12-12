"""Reviews: writing, ratings, replies, moderation, analytics, external links."""
from __future__ import annotations

import re
from collections import Counter
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Avg, Count, F, Q
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from menu.models import MenuItem
from orders.models import Order
from reservations.models import Reservation
from reviews.models import (
    ExternalPlatform,
    ExternalReviewLink,
    Review,
    ReviewHelpfulVote,
    ReviewPhoto,
    ReviewStatus,
    VisitType,
)
from tenants.models import Branch, Tenant

FINISHED_ORDER = ("served", "delivered", "completed")
FINISHED_RESERVATION = ("seated", "completed")
MAX_COMMENT = 2000
MAX_EXTERNAL_LINKS = 12
PHOTO_PURPOSE = "review_photo"


# ── who may do what ─────────────────────────────────────────────────────────

def is_member(user, tenant_id) -> bool:
    """Owner or staff of the business — they cannot review it."""
    from access.authorization.tenant_access import TenantOwnerChecker
    from access.models import StaffMembership

    if TenantOwnerChecker().is_owner(user=user, tenant_id=tenant_id):
        return True
    return StaffMembership.objects.filter(user_id=user.id, tenant_id=tenant_id).exists()


def can(user, tenant_id, slug: str) -> bool:
    if not user or not user.is_authenticated:
        return False
    from access.authorization.tenant_access import TenantOwnerChecker
    from access.selectors.permission_dal import permission_selector

    # Owners (and platform superusers, who have owner-level access) may do everything.
    if TenantOwnerChecker().is_owner(user=user, tenant_id=tenant_id):
        return True
    return permission_selector.user_has_permissions(user_id=user.id, tenant_id=tenant_id, permission_slugs=[slug])


def require(user, tenant_id, slug: str) -> None:
    if not can(user, tenant_id, slug):
        raise PermissionDenied(f"You do not have the required permission(s): '{slug}'.")


# ── shapes the frontend expects ─────────────────────────────────────────────

def _name(user) -> str:
    first = (getattr(user, "first_name", "") or "").strip()
    last = (getattr(user, "last_name", "") or "").strip()
    if first:
        return f"{first} {last[:1]}.".strip() if last else first
    return "Customer"


def _storage_url(key: str | None) -> str | None:
    if not key:
        return None
    from django.core.files.storage import default_storage

    try:
        return default_storage.url(key)
    except Exception:  # noqa: BLE001 — a missing picture never breaks the list
        return None


def photo_dict(photo: ReviewPhoto) -> dict | None:
    asset = photo.asset
    if asset is None:
        return None
    variants = asset.variant_keys or {}
    return {
        "id": str(photo.id),
        "url": _storage_url(asset.public_key),
        "thumbnailUrl": _storage_url(variants.get("thumbnail") or asset.public_key),
        "hidden": photo.hidden,
    }


def review_dict(review: Review, *, manage: bool = False) -> dict:
    """``manage``: also the photos the business hid (for the console)."""
    out = {
        "id": str(review.id),
        "tenantId": str(review.tenant_id),
        "branchId": str(review.branch_id) if review.branch_id else None,
        "menuItemId": str(review.menu_item_id) if review.menu_item_id else None,
        "customerId": str(review.customer_id),
        "customerName": _name(review.customer),
        "rating": review.rating,
        "title": review.title,
        "comment": review.comment,
        "images": [],
        "photos": [],
        "visitDate": review.visit_date.isoformat() if review.visit_date else None,
        "visitType": review.visit_type or None,
        "created_at": review.created_at.isoformat(),
        "updated_at": review.updated_at.isoformat(),
        "helpfulCount": review.helpful_count,
        "verifiedVisit": review.verified_visit,
        "status": review.status,
        "language": review.language or None,
        "pinned": review.pinned,
    }
    for photo in review.photos.all():
        row = photo_dict(photo)
        if row and row["url"] and (manage or not photo.hidden):
            out["photos"].append(row)
            if not photo.hidden:
                out["images"].append(row["url"])
    if review.reply_text:
        out["ownerReply"] = {
            "id": f"reply-{review.id}",
            "text": review.reply_text,
            # Replies speak for the business, not the staff member who wrote them.
            "authorName": review.tenant.name,
            "created_at": review.replied_at.isoformat() if review.replied_at else review.updated_at.isoformat(),
            "updated_at": review.reply_updated_at.isoformat() if review.reply_updated_at else None,
        }
    return out


def item_review_dict(review: Review) -> dict:
    """The older menu-item review shape (``Review`` in the frontend types)."""
    user = review.customer
    return {
        "id": str(review.id),
        "user": {"id": str(user.id), "first_name": user.first_name or "", "last_name": (user.last_name or "")[:1]},
        "menu_item_id": str(review.menu_item_id) if review.menu_item_id else None,
        "order_id": str(review.order_id) if review.order_id else None,
        "rating": review.rating,
        "comment": review.comment,
        "created_at": review.created_at.isoformat(),
    }


def breakdown(qs) -> dict:
    """Average, total and the 5…1 star distribution of published reviews."""
    published = qs.filter(status=ReviewStatus.PUBLISHED)
    counts = {row["rating"]: row["n"] for row in published.values("rating").annotate(n=Count("id"))}
    total = sum(counts.values())
    average = published.aggregate(a=Avg("rating"))["a"] or 0
    recent = published.filter(created_at__gte=timezone.now() - timedelta(days=90)).aggregate(a=Avg("rating"))["a"]
    return {
        "average": round(float(average), 1),
        "total": total,
        "distribution": [
            {"star": star, "count": counts.get(star, 0), "percentage": round(counts.get(star, 0) * 100 / total) if total else 0}
            for star in (5, 4, 3, 2, 1)
        ],
        "recentAverage": round(float(recent), 1) if recent is not None else None,
    }


def rating_of(*, tenant_id, branch_id=None) -> tuple[float, int]:
    """Average (one decimal) and number of published reviews; cached."""
    from reviews import rating_cache

    summary = rating_cache.breakdown(tenant_id, branch_id)
    return (summary["average"], summary["total"])


def refresh_item_rating(item_id) -> None:
    if not item_id:
        return
    row = Review.objects.filter(menu_item_id=item_id, status=ReviewStatus.PUBLISHED).aggregate(a=Avg("rating"), n=Count("id"))
    MenuItem.all_objects.filter(pk=item_id).update(
        rating_average=Decimal(str(round(float(row["a"] or 0), 2))), rating_count=row["n"]
    )


# ── listing ─────────────────────────────────────────────────────────────────

SORTS = {
    "newest": ("-pinned", "-created_at"),
    "highest": ("-pinned", "-rating", "-created_at"),
    "lowest": ("-pinned", "rating", "-created_at"),
    "most_helpful": ("-pinned", "-helpful_count", "-created_at"),
}


def list_reviews(*, tenant_id, user, params) -> dict:
    """Published reviews for everyone; ?status=all (or one status) for those
    who may manage reviews (moderation queue)."""
    tenant_qs = Review.objects.filter(tenant_id=tenant_id)
    qs = tenant_qs.select_related("customer", "tenant").prefetch_related("photos__asset")
    wanted = params.get("status", "")
    manage = can(user, tenant_id, "reviews.view")
    if wanted and manage:
        if wanted != "all":
            qs = qs.filter(status=wanted)
    else:
        qs = qs.filter(status=ReviewStatus.PUBLISHED)
    if params.get("branch_id"):
        qs = qs.filter(branch_id=params["branch_id"])
    if params.get("item_id"):
        qs = qs.filter(menu_item_id=params["item_id"])
    if params.get("verified") in ("true", "1"):
        qs = qs.filter(verified_visit=True)
    if params.get("with_photos") in ("true", "1"):
        qs = qs.filter(photos__hidden=False, photos__asset__isnull=False).distinct()
    if params.get("language"):
        qs = qs.filter(language=params["language"])
    if params.get("rating"):
        try:
            qs = qs.filter(rating=int(params["rating"]))
        except ValueError:
            raise ValidationError({"rating": "Use 1 to 5."})
    qs = qs.order_by(*SORTS.get(params.get("sort", "newest"), SORTS["newest"]))
    try:
        size = max(1, min(int(params.get("page_size", 50)), 200))
        offset = max(0, int(params.get("offset", 0)))
    except ValueError:
        raise ValidationError({"page_size": "Use whole numbers."})
    total = qs.count()
    from reviews import rating_cache

    return {
        "reviews": [review_dict(r, manage=manage) for r in qs[offset:offset + size]],
        "total": total,
        "breakdown": rating_cache.breakdown(tenant_id, params.get("branch_id") or None),
    }


def item_reviews(item_id) -> dict:
    item = MenuItem.all_objects.filter(pk=item_id).first()
    if item is None:
        raise NotFound("Menu item not found.")
    qs = Review.objects.filter(menu_item_id=item_id, status=ReviewStatus.PUBLISHED).select_related("customer")
    row = qs.aggregate(a=Avg("rating"), n=Count("id"))
    return {
        "results": [item_review_dict(r) for r in qs[:100]],
        "count": row["n"],
        "average_rating": round(float(row["a"] or 0), 1),
    }


# ── writing ─────────────────────────────────────────────────────────────────

def _verified(*, user, tenant_id, branch_id, item_id) -> tuple[bool, Order | None]:
    orders = Order.objects.filter(customer_id=user.id, branch__tenant_id=tenant_id, status__in=FINISHED_ORDER)
    if branch_id:
        orders = orders.filter(branch_id=branch_id)
    if item_id:
        orders = orders.filter(items__menu_item_id=item_id)
    order = orders.order_by("-created_at").first()
    if order is not None:
        return True, order
    if item_id:
        return False, None
    visits = Reservation.objects.filter(customer_id=user.id, branch__tenant_id=tenant_id, status__in=FINISHED_RESERVATION)
    if branch_id:
        visits = visits.filter(branch_id=branch_id)
    return visits.exists(), None


def _clean(data: dict) -> dict:
    try:
        rating = int(data.get("rating"))
    except (TypeError, ValueError):
        raise ValidationError({"rating": "Give 1 to 5 stars."})
    if not 1 <= rating <= 5:
        raise ValidationError({"rating": "Give 1 to 5 stars."})
    comment = str(data.get("comment") or "").strip()
    if len(comment) > MAX_COMMENT:
        raise ValidationError({"comment": f"At most {MAX_COMMENT} characters."})
    title = str(data.get("title") or "").strip()[:120]
    visit_type = data.get("visitType") or data.get("visit_type") or ""
    if visit_type and visit_type not in VisitType.values:
        raise ValidationError({"visitType": "Use dine_in, takeaway or delivery."})
    visit_date = data.get("visitDate") or data.get("visit_date") or None
    if visit_date:
        from datetime import date

        try:
            visit_date = date.fromisoformat(str(visit_date)[:10])
        except ValueError:
            raise ValidationError({"visitDate": "Use a date like 2026-12-04."})
        # Today on the platform's clock (Tehran), not the server's UTC day.
        from core.utils.timezones import business_zone

        if visit_date > timezone.localdate(timezone=business_zone()):
            raise ValidationError({"visitDate": "The visit cannot be in the future."})
    language = str(data.get("language") or "")[:8]
    return {"rating": rating, "comment": comment, "title": title, "visit_type": visit_type,
            "visit_date": visit_date, "language": language}


@transaction.atomic
def write_review(*, user, tenant_id, data: dict) -> tuple[Review, bool]:
    """Create the customer's review, or update theirs for the same place.
    Returns (review, created)."""
    tenant = Tenant.objects.filter(pk=tenant_id).first()
    if tenant is None:
        raise NotFound("Business not found.")
    if is_member(user, tenant_id):
        raise PermissionDenied("You cannot review a business you work for.")
    branch_id = data.get("branchId") or data.get("branch_id") or None
    if branch_id and not Branch.objects.filter(pk=branch_id, tenant_id=tenant_id).exists():
        raise ValidationError({"branchId": "This branch is not part of the business."})
    item_id = data.get("menu_item_id") or data.get("menuItemId") or None
    if item_id:
        item = MenuItem.all_objects.filter(pk=item_id, branch__tenant_id=tenant_id).first()
        if item is None:
            raise ValidationError({"menu_item_id": "This item is not part of the business."})
        branch_id = branch_id or item.branch_id
    clean = _clean(data)
    verified, order = _verified(user=user, tenant_id=tenant_id, branch_id=branch_id, item_id=item_id)
    review = Review.objects.filter(customer=user, tenant_id=tenant_id, branch_id=branch_id, menu_item_id=item_id).first()
    created = review is None
    if created:
        review = Review(customer=user, tenant_id=tenant_id, branch_id=branch_id, menu_item_id=item_id)
    for key, value in clean.items():
        setattr(review, key, value)
    review.verified_visit = verified
    review.order = order or review.order
    review.save()
    photo_ids = data.get("photoAssetIds", data.get("photo_asset_ids"))
    if photo_ids is not None or created:
        set_photos(review=review, user=user, asset_ids=photo_ids or [])
    refresh_item_rating(item_id)
    if created:  # editing a review does not notify again
        from notifications import events

        events.review_created(review)
    return review, created


def set_photos(*, review: Review, user, asset_ids) -> None:
    """Make the review's photos exactly ``asset_ids`` (the customer's own
    review_photo uploads, in this order, at most the photos-per-review limit in the console's upload settings)."""
    from uploads.services.attach import _mark, detach_asset, get_ready_asset
    from uploads.state import UploadAssetStatus

    if not isinstance(asset_ids, (list, tuple)):
        raise ValidationError({"photoAssetIds": "Send a list of uploaded photos."})
    ids = list(dict.fromkeys(str(i) for i in asset_ids))
    from platform_settings.services.storage_settings import review_max_photos

    max_photos = review_max_photos()
    if len(ids) > max_photos:
        raise ValidationError({"photoAssetIds": f"At most {max_photos} photos."})
    current = {str(p.asset_id): p for p in review.photos.select_related("asset") if p.asset_id}
    for order, asset_id in enumerate(ids):
        if asset_id in current:
            photo = current.pop(asset_id)
            if photo.sort_order != order:
                ReviewPhoto.objects.filter(pk=photo.pk).update(sort_order=order)
            continue
        asset = get_ready_asset(asset_id=asset_id, user=user, purpose=PHOTO_PURPOSE)
        photo = ReviewPhoto.objects.create(review=review, asset=asset, sort_order=order)
        _mark(asset, UploadAssetStatus.ATTACHED, attached_to_type="reviews.ReviewPhoto", attached_to_id=str(photo.id))
    for photo in current.values():  # left out: removed
        detach_asset(photo.asset)
        photo.delete()


def hide_photo(*, user, tenant_id, review_id, photo_id, hidden: bool) -> Review:
    require(user, tenant_id, "reviews.manage")
    review = _review(tenant_id, review_id)
    updated = ReviewPhoto.objects.filter(pk=photo_id, review=review).update(hidden=bool(hidden))
    if not updated:
        raise NotFound("Photo not found.")
    return review


def _review(tenant_id, review_id) -> Review:
    review = Review.objects.select_related("customer", "tenant").filter(pk=review_id, tenant_id=tenant_id).first()
    if review is None:
        raise NotFound("Review not found.")
    return review


def reply(*, user, tenant_id, review_id, text: str | None) -> Review:
    """Set, change (text) or remove (None) the business's public reply."""
    require(user, tenant_id, "reviews.manage")
    review = _review(tenant_id, review_id)
    now = timezone.now()
    if text is None:
        review.reply_text, review.reply_by, review.replied_at, review.reply_updated_at = "", None, None, None
    else:
        text = text.strip()
        if not text:
            raise ValidationError({"text": "Write a reply."})
        if len(text) > MAX_COMMENT:
            raise ValidationError({"text": f"At most {MAX_COMMENT} characters."})
        first_reply = not review.reply_text
        if first_reply:
            review.replied_at = now
        else:
            review.reply_updated_at = now
        review.reply_text, review.reply_by = text, user
    review.save()
    if text is not None and first_reply:  # the customer hears once, not on every edit
        from notifications import events

        events.review_replied(review)
    return review


def moderate(*, user, tenant_id, review_id, status: str | None = None, pinned: bool | None = None) -> Review:
    require(user, tenant_id, "reviews.manage")
    review = _review(tenant_id, review_id)
    if status is not None:
        if status not in ReviewStatus.values:
            raise ValidationError({"status": "Use published, hidden or spam."})
        review.status = status
    if pinned is not None:
        review.pinned = bool(pinned)
    review.save()
    refresh_item_rating(review.menu_item_id)
    return review


@transaction.atomic
def mark_helpful(*, user, tenant_id, review_id) -> int:
    review = _review(tenant_id, review_id)
    if review.status != ReviewStatus.PUBLISHED:
        raise NotFound("Review not found.")
    if review.customer_id == user.id:
        raise ValidationError({"detail": "You cannot mark your own review as helpful."})
    _, created = ReviewHelpfulVote.objects.get_or_create(review=review, user=user)
    if created:
        Review.objects.filter(pk=review.pk).update(helpful_count=F("helpful_count") + 1)
    review.refresh_from_db(fields=["helpful_count"])
    return review.helpful_count


# ── analytics ───────────────────────────────────────────────────────────────

STOP_WORDS = set("""
the and was for with this that very but are you not have had our its too all
و در به از که این با را برای بود هم یک خیلی ولی اما هست است نه می من ما تا
""".split())
WORD = re.compile(r"[\w؀-ۿ]{3,}")


def analytics(*, user, tenant_id) -> dict:
    require(user, tenant_id, "reviews.view")
    qs = Review.objects.filter(tenant_id=tenant_id, status=ReviewStatus.PUBLISHED)
    now = timezone.now()
    last = qs.filter(created_at__gte=now - timedelta(days=30)).aggregate(a=Avg("rating"))["a"]
    before = qs.filter(created_at__gte=now - timedelta(days=60), created_at__lt=now - timedelta(days=30)).aggregate(a=Avg("rating"))["a"]
    delta = round(float(last) - float(before), 1) if last is not None and before is not None else 0.0
    replied = qs.exclude(reply_text="")
    hours = [
        (r.replied_at - r.created_at).total_seconds() / 3600
        for r in replied.exclude(replied_at=None).only("created_at", "replied_at")[:500]
    ]
    words = Counter(
        w for c in qs.exclude(comment="").values_list("comment", flat=True)[:1000]
        for w in WORD.findall(c.lower()) if w not in STOP_WORDS
    )
    months = []
    for back in range(5, -1, -1):
        start = (now.replace(day=1) - timedelta(days=back * 31)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = (start + timedelta(days=32)).replace(day=1)
        row = qs.filter(created_at__gte=start, created_at__lt=end).aggregate(a=Avg("rating"), n=Count("id"))
        months.append({"month": start.strftime("%Y-%m"), "average": round(float(row["a"] or 0), 1), "count": row["n"]})
    from reviews import rating_cache

    summary = rating_cache.breakdown(tenant_id)
    total = summary["total"]
    return {
        "averageRating": summary["average"],
        "totalReviews": total,
        "reviewsThisMonth": qs.filter(created_at__gte=now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)).count(),
        "trend": "up" if delta > 0.05 else "down" if delta < -0.05 else "stable",
        "trendDelta": delta,
        "replyRate": round(replied.count() * 100 / total) if total else 0,
        "avgReplyTimeHours": round(sum(hours) / len(hours), 1) if hours else 0,
        "breakdown": summary["distribution"],
        "topKeywords": [{"word": w, "count": n} for w, n in words.most_common(8)],
        "monthlyAverages": months,
        "pending": Review.objects.filter(tenant_id=tenant_id).filter(~Q(status=ReviewStatus.PUBLISHED)).count(),
    }


# ── links to reviews on other sites ─────────────────────────────────────────

def link_dict(link: ExternalReviewLink) -> dict:
    return {
        "id": str(link.id),
        "branchId": str(link.branch_id) if link.branch_id else None,
        "platform": link.platform,
        "label": link.label or ExternalPlatform(link.platform).label,
        "url": link.url,
        "rating": float(link.rating) if link.rating is not None else None,
        "reviewCount": link.review_count,
        "updated_at": link.updated_at.isoformat(),
    }


def external_links(*, tenant_id, branch_id=None) -> list[dict]:
    qs = ExternalReviewLink.objects.filter(tenant_id=tenant_id)
    if branch_id:
        qs = qs.filter(Q(branch_id=branch_id) | Q(branch_id=None))
    return [link_dict(link) for link in qs]


@transaction.atomic
def replace_external_links(*, user, tenant_id, links) -> list[dict]:
    """The owner's whole list of external review links (replaces the old one)."""
    require(user, tenant_id, "reviews.manage")
    if not isinstance(links, list):
        raise ValidationError({"links": "Send a list."})
    if len(links) > MAX_EXTERNAL_LINKS:
        raise ValidationError({"links": f"At most {MAX_EXTERNAL_LINKS} links."})
    from decimal import InvalidOperation

    from django.core.validators import URLValidator
    from django.core.exceptions import ValidationError as DjangoValidationError

    rows = []
    for index, link in enumerate(links, start=1):
        if not isinstance(link, dict):
            raise ValidationError({"links": f"Link {index} must be an object."})
        platform = link.get("platform")
        if platform not in ExternalPlatform.values:
            raise ValidationError({"links": f"Link {index}: unknown platform."})
        url = str(link.get("url") or "").strip()
        try:
            URLValidator(schemes=["https", "http"])(url)
        except DjangoValidationError:
            raise ValidationError({"links": f"Link {index}: the address is not a valid web link."})
        label = str(link.get("label") or "").strip()[:60]
        if platform == ExternalPlatform.OTHER and not label:
            raise ValidationError({"links": f"Link {index}: give the site's name."})
        rating = link.get("rating")
        if rating in ("", None):
            rating = None
        else:
            try:
                rating = Decimal(str(rating)).quantize(Decimal("0.1"))
            except InvalidOperation:
                raise ValidationError({"links": f"Link {index}: rating must be a number."})
            if not Decimal("0") <= rating <= Decimal("5"):
                raise ValidationError({"links": f"Link {index}: rating must be between 0 and 5."})
        count = link.get("reviewCount", link.get("review_count"))
        if count in ("", None):
            count = None
        else:
            try:
                count = int(count)
            except (TypeError, ValueError):
                raise ValidationError({"links": f"Link {index}: review count must be a whole number."})
            if count < 0:
                raise ValidationError({"links": f"Link {index}: review count cannot be negative."})
        branch_id = link.get("branchId") or None
        if branch_id and not Branch.objects.filter(pk=branch_id, tenant_id=tenant_id).exists():
            raise ValidationError({"links": f"Link {index}: the branch is not part of the business."})
        rows.append(ExternalReviewLink(
            tenant_id=tenant_id, branch_id=branch_id, platform=platform, label=label, url=url,
            rating=rating, review_count=count, sort_order=index, updated_by=user,
        ))
    ExternalReviewLink.objects.filter(tenant_id=tenant_id).delete()
    ExternalReviewLink.objects.bulk_create(rows)
    return external_links(tenant_id=tenant_id)


def with_real_rating(marketplace: dict | None, tenant_id) -> dict:
    """Public marketplace data with the rating customers actually gave here.

    Replaces any hand-typed ``rating`` / ``reviewCount``: with no published
    review yet there is no rating (reviewCount 0)."""
    out = dict(marketplace or {})
    average, count = rating_of(tenant_id=tenant_id)
    if count:
        out["rating"] = average
    else:
        out.pop("rating", None)
    out["reviewCount"] = count
    return out
