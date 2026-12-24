"""Looking at documents that were recorded at once and reviewed later.

No screen or endpoint uses this yet; they come with the stock pages.
"""
from __future__ import annotations

from django.db import IntegrityError, transaction

from bizcore.errors import AlreadyReviewedException, ReasonRequiredException, SelfApprovalException
from bizcore.services import audit, modules
from bizcore.services.approvals import DECIDE
from bizcore.services.authorization import hold_people, is_owner
from inventory.errors import DocumentNotFoundException, InvalidStockLineException
from inventory.models import DocumentStatus, ReviewOutcome, StockDocument, StockReview
from inventory.services.access import authorize_site


def waiting(*, user, tenant_id, site_id):
    """Documents of this site nobody has looked at yet, oldest first."""
    site = authorize_site(user, tenant_id, site_id, DECIDE)
    return StockDocument.objects.filter(
        site=site, status=DocumentStatus.POSTED, needs_review=True, review__isnull=True).order_by("posted_at", "pk")


def review(*, user, tenant_id, document_id, outcome: str, note: str = "") -> StockReview:
    note = (note or "").strip()
    with transaction.atomic():
        document = StockDocument.objects.filter(
            pk=document_id, tenant_id=tenant_id, status=DocumentStatus.POSTED).first()
        if document is None:
            raise DocumentNotFoundException()
        hold_people(tenant_id, [user.pk])
        authorize_site(user, tenant_id, document.site_id, DECIDE, allow=modules.WRITE, hold=True)
        if outcome not in ReviewOutcome.values:
            raise InvalidStockLineException("Unknown answer.")
        own = document.posted_by_id == user.pk
        if own and not is_owner(user, tenant_id):
            raise SelfApprovalException()
        if outcome == ReviewOutcome.PROBLEM and not note:
            raise ReasonRequiredException()
        if not document.needs_review:
            raise AlreadyReviewedException()
        try:
            with transaction.atomic():
                made = StockReview.objects.create(
                    document=document, outcome=outcome, note=note, reviewed_by=user, own_document=own)
        except IntegrityError as exc:
            earlier = StockReview.objects.filter(document=document).first()
            if earlier is None:
                raise
            if (earlier.reviewed_by_id, earlier.outcome, earlier.note) == (user.pk, outcome, note):
                return earlier  # sent twice
            raise AlreadyReviewedException() from exc
        audit.record(tenant_id=tenant_id, site_id=document.site_id, action="inventory.review", obj=document, actor=user,
                     reason=note, after={"outcome": outcome})
        return made
