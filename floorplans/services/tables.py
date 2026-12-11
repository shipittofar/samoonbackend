"""Floor plan tables outside the editor: their printed QR codes, what a guest
who scanned one sees, and which table an order is for."""
from __future__ import annotations

from django.db import transaction

from core.exceptions import BranchNotFoundException, FloorTableNotFoundException
from floorplans.models import Table
from tenants.models import BranchStatus
from tenants.models.qr_code import QrCode, QrEntityType
from tenants.selectors.tenant_availability import tenant_is_operationally_available
from tenants.services.public_url import qr_payload
from tenants.services.qr_bll import QrCodeBusinessLogicLayer


def _tables(branch):
    return Table.objects.filter(plan__branch=branch).select_related("floor", "area").order_by(
        "floor__sort_order", "floor__level", "sort_order", "code"
    )


def _row(table: Table, qr: QrCode, request) -> dict:
    return {
        "table_id": table.id,
        "code": table.code,
        "name": table.name,
        "kind": table.kind,
        "seats": table.seats,
        "floor_id": table.floor_id,
        "floor_name": table.floor.name,
        "area_name": table.area.name if table.area_id else "",
        "qr": qr_payload(qr.code, request),
    }


def table_qr_codes(branch, request=None) -> list[dict]:
    """Every table of the branch with its printed QR code; a table that has
    none yet gets one now (codes outlive edits: a table keeps its id)."""
    tables = list(_tables(branch))
    active = {
        qr.entity_id: qr
        for qr in QrCode.objects.filter(
            entity_type=QrEntityType.TABLE, entity_id__in=[t.id for t in tables], is_active=True
        )
    }
    rows = []
    for table in tables:
        qr = active.get(table.id) or QrCodeBusinessLogicLayer.ensure_for_table(table)
        rows.append(_row(table, qr, request))
    return rows


def regenerate_table_qr(branch, table_id, request=None) -> dict:
    """A new code for one table (e.g. its sticker was copied); the old one stops working."""
    table = _tables(branch).filter(id=table_id).first()
    if table is None:
        raise FloorTableNotFoundException()
    with transaction.atomic():
        qr = QrCodeBusinessLogicLayer.ensure_for_table(table)
        qr = QrCodeBusinessLogicLayer.replace_code(qr)
    return _row(table, qr, request)


def retire_table_codes(table_ids) -> None:
    """Removed tables: their printed codes stop resolving."""
    ids = list(table_ids)
    if ids:
        QrCode.objects.filter(entity_type=QrEntityType.TABLE, entity_id__in=ids, is_active=True).update(
            is_active=False
        )


def public_table(table_id) -> dict:
    """What a guest who scanned a table's code sees about it and its branch."""
    table = (
        Table.objects.select_related("floor", "area", "plan__branch__tenant").filter(id=table_id).first()
    )
    if table is None:
        raise FloorTableNotFoundException()
    branch = table.plan.branch
    if not branch.is_active or branch.status != BranchStatus.ACTIVE or not tenant_is_operationally_available(
        branch.tenant
    ):
        raise BranchNotFoundException()
    return {
        "id": table.id,
        "code": table.code,
        "name": table.name,
        "kind": table.kind,
        "seats": table.seats,
        "floor_name": table.floor.name,
        "area_name": table.area.name if table.area_id else "",
        "branch_id": branch.id,
        "branch_slug": branch.slug,
        "tenant_slug": branch.tenant.slug,
        "table_ordering_enabled": branch.table_ordering_enabled,
    }


def table_for_order(branch, *, table_id=None, table_number=None) -> tuple[Table | None, str, int | None]:
    """Which table an order is for: (table, its code, a number for screens
    that only show numbers). ``table_id`` must be one of the branch's tables;
    a bare number is linked to the table whose code is that number, if any."""
    if table_id:
        table = Table.objects.filter(id=table_id, plan__branch=branch).first()
        if table is None:
            raise FloorTableNotFoundException()
        number = int(table.code) if table.code.isdigit() else table_number
        return table, table.code, number
    if table_number:
        table = Table.objects.filter(plan__branch=branch, code__iexact=str(table_number)).first()
        return table, table.code if table else str(table_number), table_number
    return None, "", None
