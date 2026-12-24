"""The only code that writes stock moves and the totals made from them.

``post`` writes one document with all of its moves, or nothing: permission and
module, then the locks (always in the same order, so two people can never block
each other), the approval, the checks, the moves, the totals and the number, in
one database transaction. The same request key again returns the same document.

It does not decide prices. The caller says what each line is worth and this
module makes sure the sums hold; the moving average that works those values out
is section 1.3 of the design, as are receiving goods, FEFO and negative stock.
Until then nothing outside the tests calls it.
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.models import F
from django.utils import timezone

from bizcore.db import hold as hold_rows
from bizcore.errors import ReasonRequiredException
from bizcore.models import ApprovalMode
from bizcore.services import approvals, audit, events, modules
from bizcore.services.authorization import hold_people, is_owner
from bizcore.services.idempotency import fingerprint, once
from inventory.errors import (
    AlreadyReversedException, DocumentNotFoundException, InvalidStockLineException, NotReversibleException,
    StockBusyException, StockInsufficientException, StockValueException, TransferPolicyMissingException,
)
from inventory.models import (
    CostState, DiscrepancyFinding, DocumentStatus, DocumentType as T, MoveKind as K, StockBalance, StockCost, StockCounter,
    StockDiscrepancy, StockDocument, StockItem, StockLot, StockMove, StockSite, StorageLocation, Tracking,
)
from inventory.services.access import authorize_site

ZERO = Decimal("0")
QTY, VALUE = Decimal("0.000001"), Decimal("0.0001")
LIMIT = Decimal(10) ** 14
BACKDATE = timedelta(days=3)

# document type: (kind of its moves, direction or None for both, permission)
RULES = {
    T.OPENING: (K.OPENING, 1, "inventory.manage"),
    T.RECEIPT: (K.RECEIPT, 1, "inventory.receive"),
    T.SUPPLIER_RETURN: (K.SUPPLIER_RETURN, -1, "inventory.receive"),
    T.ISSUE: (K.ISSUE, -1, "inventory.issue"),
    T.CONSUMPTION: (K.CONSUMPTION, -1, "inventory.consume"),
    T.WASTE: (K.WASTE, -1, "inventory.waste"),
    T.INTERNAL_TRANSFER: (K.TRANSFER, None, "inventory.transfer"),
    T.COUNT_ADJUST: (K.COUNT_DIFFERENCE, None, "inventory.adjust"),
    T.COST_CORRECTION: (K.COST_CORRECTION, None, "inventory.correct_cost"),
}
# What the owner's limits apply to. Everything else is recorded without asking.
APPROVAL = {
    T.OPENING: "inventory.opening",
    T.WASTE: "inventory.waste",
    T.COUNT_ADJUST: "inventory.count_adjust",
    T.COST_CORRECTION: "inventory.cost_correction",
    T.REVERSAL: "inventory.reversal",
}
NEEDS_REASON = {T.WASTE, T.COUNT_ADJUST, T.COST_CORRECTION, T.REVERSAL}


@dataclass(frozen=True)
class Line:
    item_id: uuid.UUID
    location_id: uuid.UUID
    qty: Decimal
    value: Decimal
    lot_id: uuid.UUID | None = None
    cost_state: str = CostState.KNOWN


@dataclass(frozen=True)
class Draft:
    tenant_id: uuid.UUID
    site_id: uuid.UUID
    type: str
    occurred_at: datetime
    lines: tuple[Line, ...]
    reason: str = ""
    # Chosen before posting, so that an approval can be about this document.
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    reverses_id: uuid.UUID | None = None

    def content(self) -> list:
        """What was typed in; also what a request key stands for."""
        return [str(self.tenant_id), str(self.site_id), str(self.type), self.occurred_at.isoformat(), self.reason,
                str(self.reverses_id or ""),
                [[str(x.item_id), str(x.location_id), str(x.lot_id or ""), str(_exact(x.qty, QTY)),
                  str(_exact(x.value, VALUE)), str(x.cost_state)] for x in self.lines]]

    @property
    def size(self) -> Decimal | None:
        """The value the owner's limits are compared with; None = a price is missing."""
        if any(x.cost_state == CostState.MISSING for x in self.lines):
            return None
        return sum((abs(_exact(x.value, VALUE)) for x in self.lines), ZERO)


def _exact(number, step: Decimal) -> Decimal:
    """Exact decimals only: no floats, and nothing silently rounded away."""
    if not isinstance(number, Decimal) or not number.is_finite() or abs(number) >= LIMIT:
        raise InvalidStockLineException("Quantities and values are decimal numbers of a sensible size.")
    fixed = number.quantize(step)
    if fixed != number:
        raise InvalidStockLineException("Too many digits after the decimal point.")
    return fixed + ZERO  # -0 becomes 0


def approval_hash(draft: Draft) -> str:
    """What an approval is for: the document, and everything its numbers mean
    something by. "5" of an item in grams is not "5" of it in pieces, so if the
    unit, the name, the lot's date, the pool or its currency changes afterwards,
    the approval no longer fits."""
    site = StockSite.objects.select_related("pool").get(pk=draft.site_id, tenant_id=draft.tenant_id)
    items = {x.pk: x for x in StockItem.objects.filter(
        tenant_id=draft.tenant_id, pk__in={x.item_id for x in draft.lines})}
    places = {x.pk: x for x in StorageLocation.objects.filter(
        site__tenant_id=draft.tenant_id, pk__in={x.location_id for x in draft.lines})}
    lots = {x.pk: x for x in StockLot.objects.filter(
        item__tenant_id=draft.tenant_id, pk__in={x.lot_id for x in draft.lines if x.lot_id})}
    facts = []
    for x in draft.lines:
        item, place, lot = items.get(x.item_id), places.get(x.location_id), lots.get(x.lot_id)
        if item is None or place is None or (x.lot_id and lot is None):
            raise InvalidStockLineException("Unknown item, location or lot.")
        facts.append([item.code, item.name, item.kind, item.base_unit, item.tracking, str(place.site_id), place.name,
                      place.kind, [lot.lot_no, lot.expires_at, lot.status] if lot else None])
    pool = site.pool
    return fingerprint([draft.content(), [site.kind, site.branch_id, pool.pk, pool.legal_entity_id, pool.currency,
                                          pool.method], facts])


# ── Asking and posting ───────────────────────────────────────────────────────


def ask_approval(*, user, draft: Draft):
    site, permission = _authorize(user, draft)
    action = APPROVAL.get(draft.type)
    if action is None:
        raise InvalidStockLineException("This kind of document needs no approval.")
    rule = approvals.rule_for(tenant_id=draft.tenant_id, site_id=site.pk, action=action, value=draft.size)
    return approvals.ask(
        user=user, tenant_id=draft.tenant_id, site_id=site.pk, action=action, object_id=draft.id,
        content_hash=approval_hash(draft), value=draft.size, reason=draft.reason or "-",
        required_count=rule.required_count)


def post(*, user, draft: Draft, key: str) -> StockDocument:
    try:
        with transaction.atomic():
            if connection.vendor == "postgresql":
                with connection.cursor() as cursor:
                    cursor.execute("set local lock_timeout = '5s'")
            hold_people(draft.tenant_id, [user.pk])
            # Before the key is looked up: a repeat shows the document only to
            # someone who may still work with it.
            _authorize_all(user, draft)
            return once(
                tenant_id=draft.tenant_id, actor=user, action="stock.post", key=key, payload=draft.content(),
                run=lambda: _post(user, draft), load=lambda pk: StockDocument.objects.get(pk=pk))
    except OperationalError as exc:
        # Waited too long for a lock, or the database broke a tie: nothing was written.
        if getattr(exc.__cause__, "sqlstate", "") in ("55P03", "40P01"):
            raise StockBusyException() from exc
        raise


def reversal_of(document: StockDocument, *, reason: str) -> Draft:
    """The document that undoes this one: the same moves, the other way round, at
    the values they had then."""
    if document.status != DocumentStatus.POSTED or document.type == T.REVERSAL:
        raise NotReversibleException()
    return Draft(
        tenant_id=document.tenant_id, site_id=document.site_id, type=T.REVERSAL, occurred_at=timezone.now(),
        reason=reason, reverses_id=document.pk,
        lines=tuple(Line(m.item_id, m.location_id, -m.qty, -m.value, m.lot_id, m.cost_state)
                    for m in document.moves.order_by("line")))


# ── Inside ───────────────────────────────────────────────────────────────────


def _authorize(user, draft: Draft, *, allow=modules.WRITE, hold=False):
    if draft.type == T.REVERSAL:
        original = StockDocument.objects.filter(
            pk=draft.reverses_id, tenant_id=draft.tenant_id, site_id=draft.site_id).first()
        if original is None:
            raise DocumentNotFoundException()
        if original.type not in RULES or original.status != DocumentStatus.POSTED:
            raise NotReversibleException()
        permission = RULES[original.type][2]
    elif draft.type in RULES and draft.reverses_id is None:
        permission = RULES[draft.type][2]
    else:
        raise InvalidStockLineException("Unknown kind of document.")
    site = authorize_site(user, draft.tenant_id, draft.site_id, permission, allow=allow, hold=hold)
    return site, permission


def _authorize_all(user, draft: Draft) -> None:
    """At every site the document touches. A paused module still answers a repeat."""
    _, permission = _authorize(user, draft, allow=modules.READ)
    for other in _sites(draft) - {draft.site_id}:
        authorize_site(user, draft.tenant_id, other, permission, allow=modules.READ)


def _sites(draft: Draft) -> set:
    return set(StorageLocation.objects.filter(
        pk__in={x.location_id for x in draft.lines}, site__tenant_id=draft.tenant_id).values_list("site_id", flat=True))


def _hold_facts(draft: Draft) -> StockSite:
    """What the document relies on stays as it is until it is posted: the unit of
    an item, the pool of a site, the currency of a pool. Read only after the lock."""
    def mine(model, ids, **scope):
        hold_rows(model._meta.db_table, model.objects.filter(pk__in=ids, **scope).values_list("pk", flat=True))

    tenant = draft.tenant_id
    sites = _sites(draft) | {draft.site_id}
    mine(StockSite, sites, tenant_id=tenant)
    hold_rows("stock_valuation_pool", set(StockSite.objects.filter(pk__in=sites).values_list("pool_id", flat=True)))
    mine(StockItem, {x.item_id for x in draft.lines}, tenant_id=tenant)
    mine(StorageLocation, {x.location_id for x in draft.lines}, site__tenant_id=tenant)
    mine(StockLot, {x.lot_id for x in draft.lines if x.lot_id}, item__tenant_id=tenant)
    return StockSite.objects.select_related("tenant__owner", "pool").get(pk=draft.site_id)


def _post(user, draft: Draft) -> StockDocument:
    _, permission = _authorize(user, draft, hold=True)
    site = _hold_facts(draft)
    reason, now = draft.reason.strip(), timezone.now()
    if draft.type in NEEDS_REASON and not reason:
        raise ReasonRequiredException()
    if draft.occurred_at > now + timedelta(minutes=5):
        raise InvalidStockLineException("This is in the future.")
    if draft.occurred_at < now - BACKDATE:
        authorize_site(user, draft.tenant_id, site.pk, "inventory.backdate", allow=modules.WRITE)
    if StockDocument.objects.filter(pk=draft.id).exists():
        raise InvalidStockLineException("A document with this id exists already.")

    lines, locations = _checked_lines(user, draft, site, permission)
    costs = _lock_costs(site.pool_id, {x.item_id for x in lines})
    if draft.type == T.REVERSAL:
        originals = _checked_reversal(draft, lines)
    approved_by, needs_review = _approval(user, draft, site)

    document = StockDocument.objects.create(
        id=draft.id, tenant_id=draft.tenant_id, site=site, type=draft.type, occurred_at=draft.occurred_at,
        reason=reason, reverses_id=draft.reverses_id, created_by=user, approved_by=approved_by,
        needs_review=needs_review)
    moves = []
    for i, x in enumerate(lines, 1):
        original = originals[i - 1] if draft.type == T.REVERSAL else None
        moves.append(StockMove.objects.create(
            document=document, line=i, kind=original.kind if original else RULES[draft.type][0],
            site_id=locations[x.location_id].site_id, pool_id=site.pool_id, item_id=x.item_id,
            location_id=x.location_id, lot_id=x.lot_id, qty=x.qty, value=x.value, cost_state=x.cost_state,
            reverses=original, occurred_at=draft.occurred_at, posted_at=now))
    _apply(moves, costs)
    if draft.type == T.COUNT_ADJUST:
        for move in moves:  # why is not known; nobody is blamed
            StockDiscrepancy.objects.create(site_id=move.site_id, move=move, qty=move.qty, unexplained_qty=move.qty)

    # Last lock taken: the number. Rolled back with everything else, so no gaps.
    StockCounter.objects.bulk_create([StockCounter(site=site, type=draft.type)], ignore_conflicts=True)
    StockCounter.objects.filter(site=site, type=draft.type).update(last=F("last") + 1)
    document.number = StockCounter.objects.get(site=site, type=draft.type).last
    document.status, document.posted_at, document.posted_by = DocumentStatus.POSTED, now, user
    document.save(update_fields=["number", "status", "posted_at", "posted_by"])
    if draft.type in APPROVAL:
        audit.record(tenant_id=draft.tenant_id, site_id=site.pk, action=APPROVAL[draft.type], obj=document, actor=user,
                     approved_by=approved_by, reason=reason, after={"number": document.number, "needs_review": needs_review})
    events.emit(tenant_id=draft.tenant_id, type="stock.posted", key=str(document.pk),
                payload={"document_id": str(document.pk), "site_id": str(site.pk), "type": str(draft.type)})
    return document


def _checked_lines(user, draft: Draft, site: StockSite, permission: str):
    if not 1 <= len(draft.lines) <= 500:
        raise InvalidStockLineException("A document has 1 to 500 lines.")
    # Everything is looked up inside this business; anything else does not exist.
    items = StockItem.objects.in_bulk([x.item_id for x in draft.lines])
    lots = StockLot.objects.in_bulk([x.lot_id for x in draft.lines if x.lot_id])
    locations = {p.pk: p for p in StorageLocation.objects.select_related("site").filter(
        pk__in=[x.location_id for x in draft.lines], site__tenant_id=draft.tenant_id)}
    reversal = draft.type == T.REVERSAL
    kind, direction, _ = (None, None, None) if reversal else RULES[draft.type]
    lines, net = [], defaultdict(lambda: [ZERO, ZERO])
    for x in draft.lines:
        item, place = items.get(x.item_id), locations.get(x.location_id)
        lot = lots.get(x.lot_id) if x.lot_id else None
        if item is None or item.tenant_id != draft.tenant_id or place is None:
            raise InvalidStockLineException("Unknown item or location.")
        if x.cost_state not in CostState.values:
            raise InvalidStockLineException("Unknown state of the price.")
        qty, value = _exact(x.qty, QTY), _exact(x.value, VALUE)
        cost_only = reversal and qty == 0 or kind == K.COST_CORRECTION
        if cost_only:
            ok = qty == 0 and value != 0
        else:
            ok = qty != 0 and qty * value >= 0 and (direction is None or qty * direction > 0)
        if x.cost_state == CostState.MISSING and value != 0:
            ok = False
        if not ok:
            raise InvalidStockLineException()
        if not cost_only and (item.tracking == Tracking.NONE) != (lot is None) or (lot and lot.item_id != item.pk):
            raise InvalidStockLineException("The lot does not fit this item.")
        if not reversal and qty > 0 and not (item.is_active and place.is_active and place.site.is_active):
            raise InvalidStockLineException("This item or location is no longer in use.")
        if place.site.pool_id != site.pool_id:
            raise TransferPolicyMissingException()
        if place.site_id != site.pk and draft.type not in (T.INTERNAL_TRANSFER, T.REVERSAL):
            raise InvalidStockLineException("The location belongs to another site.")
        total = net[(item.pk, x.lot_id)]
        total[0] += qty
        total[1] += value
        lines.append(Line(item.pk, place.pk, qty, value, x.lot_id, x.cost_state))
    if draft.type == T.INTERNAL_TRANSFER and any(q or v for q, v in net.values()):
        # What leaves one place arrives in the other, at the same value.
        raise InvalidStockLineException("A transfer must add up to nothing.")
    for other in {p.site_id for p in locations.values()} - {site.pk}:
        authorize_site(user, draft.tenant_id, other, permission, allow=modules.WRITE)
    return lines, locations


def _checked_reversal(draft: Draft, lines: list[Line]) -> list[StockMove]:
    if StockDocument.objects.filter(reverses_id=draft.reverses_id).exists():
        raise AlreadyReversedException()
    originals = list(StockMove.objects.filter(document_id=draft.reverses_id).order_by("line"))
    undone = [(m.item_id, m.location_id, m.lot_id, -m.qty, -m.value) for m in originals]
    if undone != [(x.item_id, x.location_id, x.lot_id, x.qty, x.value) for x in lines]:
        raise InvalidStockLineException("A reversal undoes the whole document exactly.")
    # Locked, so that nobody starts explaining the difference while it is undone.
    found = list(StockDiscrepancy.objects.select_for_update().filter(move__in=originals).order_by("pk"))
    if DiscrepancyFinding.objects.filter(discrepancy__in=found).exists():
        raise NotReversibleException()  # people have already worked with this difference
    return originals


def _approval(user, draft: Draft, site: StockSite):
    """(who approved it, whether someone still has to look at it)"""
    action = APPROVAL.get(draft.type)
    if action is None:
        return None, False
    rule = approvals.rule_for(tenant_id=draft.tenant_id, site_id=site.pk, action=action, value=draft.size)
    if rule.mode == ApprovalMode.NONE:
        return None, False
    if rule.mode == ApprovalMode.REVIEW:
        return None, True
    if rule.required_count == 1 and is_owner(user, draft.tenant_id):
        return user, False  # the owner decides alone; the record shows the same name twice
    return approvals.use(
        tenant_id=draft.tenant_id, site_id=site.pk, action=action, object_id=draft.id,
        content_hash=approval_hash(draft), required_count=rule.required_count), False


def _lock_costs(pool_id, item_ids) -> dict:
    """One row per item, locked in a fixed order. Holding it means nobody else is
    moving that item anywhere in the pool."""
    wanted = sorted(item_ids)
    StockCost.objects.bulk_create([StockCost(pool_id=pool_id, item_id=i) for i in wanted], ignore_conflicts=True)
    return {c.item_id: c for c in
            StockCost.objects.select_for_update().filter(pool_id=pool_id, item_id__in=wanted).order_by("item_id")}


def _apply(moves: list[StockMove], costs: dict) -> None:
    here = defaultdict(lambda: ZERO)
    for m in moves:
        costs[m.item_id].qty += m.qty
        costs[m.item_id].value += m.value
        if m.qty:
            here[(m.location_id, m.item_id, m.lot_id)] += m.qty
    for (location_id, item_id, lot_id), change in here.items():
        balance, _ = StockBalance.objects.get_or_create(location_id=location_id, item_id=item_id, lot_id=lot_id)
        if balance.qty + change < 0:
            raise StockInsufficientException(item_id, location_id, balance.qty)
        balance.qty += change
        balance.save(update_fields=["qty"])
    for cost in costs.values():
        if cost.value < 0 or (cost.qty == 0 and cost.value != 0):
            raise StockValueException()
        cost.save(update_fields=["qty", "value"])
