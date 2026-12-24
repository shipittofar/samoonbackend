"""Finding out, step by step, why a count and the records differed."""
from __future__ import annotations

from decimal import Decimal

from django.db import transaction

from bizcore.errors import ReasonRequiredException
from bizcore.services import modules
from inventory.errors import DiscrepancyException
from inventory.models import DiscrepancyFinding, DiscrepancyStatus, Finding, StockDiscrepancy, StockMove
from inventory.services.access import authorize_site
from inventory.services.ledger import QTY, _exact


def _change(user, tenant_id, site_id, discrepancy_id, reason):
    authorize_site(user, tenant_id, site_id, "inventory.adjust", allow=modules.WRITE, hold=True)
    if not (reason or "").strip():
        raise ReasonRequiredException()
    row = StockDiscrepancy.objects.select_for_update().filter(pk=discrepancy_id, site_id=site_id).first()
    if row is None:
        raise DiscrepancyException("Difference not found.")
    if StockMove.objects.filter(reverses_id=row.move_id).exists():
        raise DiscrepancyException("The count this came from was undone.")
    return row


def _save(row, unexplained: Decimal):
    row.unexplained_qty = unexplained
    row.status = DiscrepancyStatus.OPEN if unexplained else DiscrepancyStatus.EXPLAINED
    row.save(update_fields=["unexplained_qty", "status"])


def explain(*, user, tenant_id, site_id, discrepancy_id, finding: str, qty: Decimal, reason: str) -> DiscrepancyFinding:
    """``qty`` has the sign of the difference. What is left stays unexplained.
    Changes no stock: the count already did."""
    with transaction.atomic():
        row = _change(user, tenant_id, site_id, discrepancy_id, reason)
        qty = _exact(qty, QTY)
        left = row.unexplained_qty - qty
        # Goods that turned up are not consumption, waste or a shortage.
        fits = finding == Finding.ENTRY_MISTAKE or (
            row.qty < 0 and finding in (Finding.CONSUMPTION, Finding.WASTE, Finding.SHORTAGE))
        if not fits or qty * row.qty <= 0 or left * row.qty < 0:
            raise DiscrepancyException()
        made = DiscrepancyFinding.objects.create(
            discrepancy=row, finding=finding, qty=qty, reason=reason.strip(), created_by=user)
        _save(row, left)
        return made


def withdraw(*, user, tenant_id, site_id, discrepancy_id, finding_id, reason: str) -> DiscrepancyFinding:
    """An earlier finding was wrong. It stays in the history."""
    with transaction.atomic():
        row = _change(user, tenant_id, site_id, discrepancy_id, reason)
        old = row.findings.filter(pk=finding_id, withdrawn_by__isnull=True).exclude(finding=Finding.WITHDRAWN).first()
        if old is None:
            raise DiscrepancyException()
        made = DiscrepancyFinding.objects.create(
            discrepancy=row, finding=Finding.WITHDRAWN, qty=old.qty, reason=reason.strip(), withdraws=old, created_by=user)
        _save(row, row.unexplained_qty + old.qty)
        return made
