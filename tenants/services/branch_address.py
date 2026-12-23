"""A branch's address in the viewer's language.

The owner writes the address once, in one language. For viewers of the other
script the street line is looked up from the map pin in the background
(reverse geocoding) and kept in ``Branch.address_lines``:

    {"source": "<what it was made from>", "fa": "ونک، خیابان ولیعصر"}

The owner's own text (``Branch.address``) is never changed.
"""
from __future__ import annotations

import hashlib
import logging
import time

from django.conf import settings
from django.db import transaction

from geo.address_format import format_branch_address, plain, script_for, script_of, street_line
from geo.services import city_name

logger = logging.getLogger(__name__)

_FIELDS = {"address", "latitude", "longitude", "city", "geo_city", "geo_city_id"}
# The public map server asks for at most one request a second.
LOOKUP_PAUSE_SECONDS = 1.1


def line_source(branch) -> str:
    """Changes whenever the address or the pin does, so an old line is not shown."""
    if branch.latitude is None or branch.longitude is None:
        return ""
    text = f"{(branch.address or '').strip()}|{float(branch.latitude):.6f}|{float(branch.longitude):.6f}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def needs_line(branch) -> bool:
    source = line_source(branch)
    return bool(source and script_of(branch.address) and (branch.address_lines or {}).get("source") != source)


def display_address(branch, language: str | None) -> str:
    """Street and city, written the way ``language`` writes them (model or DTO)."""
    city_id = getattr(branch, "geo_city_id", None)
    stored_city = getattr(branch, "city", "") or ""
    lines = getattr(branch, "address_lines", None) or {}
    current = lines and lines.get("source") == line_source(branch)
    key = "en" if script_for(language or "fa") == "latin" else "fa"
    return format_branch_address(
        address=getattr(branch, "address", "") or "",
        line=lines.get(key, "") if current else "",
        city=city_name(city_id, stored_city, language),
        # The city and province may be written in either language in the text.
        places=[stored_city, city_name(city_id, "", "en"), getattr(branch, "province", "") or ""],
        language=language,
    )


def queue_line(branch, update_fields=None) -> None:
    """After a branch save: look the other language's line up when it is out of date."""
    if update_fields is not None and not _FIELDS.intersection(update_fields):
        return
    if not getattr(settings, "BRANCH_ADDRESS_LOOKUPS", True) or not needs_line(branch):
        return
    branch_id = branch.pk

    def _send() -> None:
        from tenants.tasks import fill_branch_address_task

        try:
            fill_branch_address_task.delay(str(branch_id))
        except Exception as exc:  # broker down: the daily sweep does it
            logger.warning("Could not queue address lookup for branch %s: %s", branch_id, exc)

    transaction.on_commit(_send)


def fill_line(branch) -> bool:
    """Look the line up and store it. False when the map server gave no answer."""
    from addresses.domain.geocoder.reverse import reverse_geocode
    from tenants.models import Branch
    from tenants.selectors.tenant_dal import BranchDataAccessLayer

    language = "en" if script_of(branch.address) == "arabic" else "fa"
    found = reverse_geocode(float(branch.latitude), float(branch.longitude), language)
    if not found.get("country"):
        return False
    line = plain(street_line(found, language))
    # A pin in another city than the one chosen, or a place the map has no name
    # for in this language: the owner's own words are the better address.
    wrong_city = branch.geo_city_id and found.get("city_id") and found["city_id"] != branch.geo_city_id
    if wrong_city or script_of(line) != script_for(language):
        line = ""
    lines = {"source": line_source(branch), **({language: line} if line else {})}
    # Only if nobody changed the address meanwhile; no save(): nothing else is touched.
    Branch.objects.filter(
        pk=branch.pk, address=branch.address, latitude=branch.latitude, longitude=branch.longitude,
    ).update(address_lines=lines)
    BranchDataAccessLayer.invalidate_branch_cache(branch.tenant_id, branch.pk)
    return True


def fill_due_lines(limit: int = 200) -> int:
    """Every branch whose line is missing or out of date (daily, and by command)."""
    from tenants.models import Branch

    rows = Branch.objects.exclude(address="").filter(latitude__isnull=False, longitude__isnull=False).order_by("pk")
    tried = filled = 0
    for branch in rows.iterator(chunk_size=200):
        if not needs_line(branch):
            continue
        if tried >= limit:
            break
        if tried:
            time.sleep(LOOKUP_PAUSE_SECONDS)
        tried += 1
        filled += fill_line(branch)
    return filled
