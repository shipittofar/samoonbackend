"""The core of stock keeping.

Where things are (``StockSite`` > ``StorageLocation``) and how they are valued
(``ValuationPool``) are separate ideas. A pool covers one or more sites; one
item has one value in it, wherever it stands, so moving goods between locations
can never change what they are worth.

The truth is ``StockMove``: written once, never changed or deleted (PostgreSQL
refuses it too). ``StockBalance`` and ``StockCost`` are totals of the moves and
can be rebuilt from them (``services.verify``). A mistake is undone by a
reversing document.

Lots say which goods these are, when they expire and what they were made from.
They never decide the value: that is the pool's.
"""
import uuid

from django.conf import settings
from django.db import models
from django.db.models import F, Q

from core.models.append_only import AppendOnlyModel

USER = settings.AUTH_USER_MODEL


def quantity(**kwargs):
    return models.DecimalField(max_digits=20, decimal_places=6, **kwargs)


def money(**kwargs):
    return models.DecimalField(max_digits=20, decimal_places=4, **kwargs)


class UuidModel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True


# ── Value ────────────────────────────────────────────────────────────────────


class CostingMethod(models.TextChoices):
    MOVING_AVERAGE = "moving_average", "Moving average"


class PolicyStatus(models.TextChoices):
    PROPOSED = "proposed", "Proposed, not confirmed by an accountant"
    CONFIRMED = "confirmed", "Confirmed by an accountant"


class ValuationPool(UuidModel):
    """What is valued together: one legal entity, one currency. Its entity and
    currency are fixed after the first move (kept by the database)."""

    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="valuation_pools")
    legal_entity = models.ForeignKey("bizcore.LegalEntity", on_delete=models.PROTECT, related_name="valuation_pools")
    name = models.CharField(max_length=200)
    currency = models.CharField(max_length=10)
    method = models.CharField(max_length=20, choices=CostingMethod.choices, default=CostingMethod.MOVING_AVERAGE)
    policy_status = models.CharField(max_length=10, choices=PolicyStatus.choices, default=PolicyStatus.PROPOSED)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "stock_valuation_pool"
        constraints = [models.UniqueConstraint(fields=["tenant", "name"], name="stock_pool_name")]


# ── Place ────────────────────────────────────────────────────────────────────


class SiteKind(models.TextChoices):
    BRANCH = "branch", "A branch's stock"
    CENTRAL = "central", "Central store"


class StockSite(UuidModel):
    """A branch's own stock, or a central store of the business. A central store
    is not a branch: no menu, no orders, no till, no public page."""

    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="stock_sites")
    kind = models.CharField(max_length=10, choices=SiteKind.choices)
    branch = models.OneToOneField("tenants.Branch", null=True, blank=True, on_delete=models.PROTECT,
                                  related_name="stock_site")
    pool = models.ForeignKey(ValuationPool, on_delete=models.PROTECT, related_name="sites")
    name = models.CharField(max_length=200)
    time_zone = models.CharField(max_length=64, default="UTC")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "stock_site"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "name"], name="stock_site_name"),
            models.CheckConstraint(
                condition=Q(kind="branch", branch__isnull=False) | Q(kind="central", branch__isnull=True),
                name="stock_site_branch_or_central"),
        ]


class StockSiteAccess(models.Model):
    """Which staff roles reach a central store. "All branches" does not."""

    site = models.ForeignKey(StockSite, on_delete=models.CASCADE, related_name="access")
    assignment = models.ForeignKey("access.StaffAssignment", on_delete=models.CASCADE, related_name="stock_sites")
    granted_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "stock_site_access"
        constraints = [models.UniqueConstraint(fields=["site", "assignment"], name="stock_site_access_once")]


class LocationKind(models.TextChoices):
    STORE = "store", "Store room"
    FRIDGE = "fridge", "Fridge"
    FREEZER = "freezer", "Freezer"
    KITCHEN = "kitchen", "Kitchen"
    BAR = "bar", "Bar"
    DISPLAY = "display", "Display"
    QUARANTINE = "quarantine", "Quarantine"
    TRANSIT = "transit", "On the way"


class StorageLocation(UuidModel):
    site = models.ForeignKey(StockSite, on_delete=models.PROTECT, related_name="locations")
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="children")
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=12, choices=LocationKind.choices, default=LocationKind.STORE)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "stock_location"
        constraints = [models.UniqueConstraint(fields=["site", "name"], name="stock_location_name")]


# ── Goods ────────────────────────────────────────────────────────────────────


class BaseUnit(models.TextChoices):
    GRAM = "g", "Gram"
    MILLILITRE = "ml", "Millilitre"
    PIECE = "piece", "Piece"


class ItemKind(models.TextChoices):
    RAW = "raw", "Raw material"
    SEMI = "semi", "Semi-finished"
    READY = "ready", "Ready to sell"
    PACKAGING = "packaging", "Packaging"
    CONSUMABLE = "consumable", "Consumable"


class Tracking(models.TextChoices):
    NONE = "none", "Not by lot"
    EXPIRY = "expiry", "Expiry only"
    LOT = "lot", "Lot and expiry"


class StockItem(UuidModel):
    """What is kept in stock, for the whole business. Not a menu item. Categories,
    packs, barcodes and per-site settings come with section 1.2."""

    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="stock_items")
    code = models.CharField(max_length=60)
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=12, choices=ItemKind.choices, default=ItemKind.RAW)
    # Fixed after the first move (kept by the database).
    base_unit = models.CharField(max_length=6, choices=BaseUnit.choices)
    tracking = models.CharField(max_length=8, choices=Tracking.choices, default=Tracking.NONE)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "stock_item"
        constraints = [models.UniqueConstraint(fields=["tenant", "code"], name="stock_item_code")]


class LotStatus(models.TextChoices):
    GOOD = "good", "Good"
    QUARANTINE = "quarantine", "In quarantine"
    BLOCKED = "blocked", "Blocked"


class StockLot(UuidModel):
    """One batch of an item, known in the whole business so that a recall finds
    it in every branch. Carries no price."""

    item = models.ForeignKey(StockItem, on_delete=models.PROTECT, related_name="lots")
    lot_no = models.CharField(max_length=80)
    produced_at = models.DateTimeField(null=True, blank=True)
    # A moment, not a day: fresh cream lasts hours.
    expires_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=LotStatus.choices, default=LotStatus.GOOD)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "stock_lot"
        indexes = [models.Index(fields=["item", "expires_at"], name="stock_lot_expiry")]
        constraints = [
            models.UniqueConstraint(fields=["item", "lot_no", "expires_at"], name="stock_lot_once",
                                    condition=Q(expires_at__isnull=False)),
            models.UniqueConstraint(fields=["item", "lot_no"], name="stock_lot_once_no_expiry",
                                    condition=Q(expires_at__isnull=True)),
            models.CheckConstraint(
                condition=Q(produced_at__isnull=True) | Q(expires_at__isnull=True) | Q(expires_at__gt=F("produced_at")),
                name="stock_lot_dates"),
        ]


# ── Documents and moves ──────────────────────────────────────────────────────


class DocumentType(models.TextChoices):
    OPENING = "opening", "Opening stock"
    RECEIPT = "receipt", "Receipt"
    SUPPLIER_RETURN = "supplier_return", "Return to supplier"
    ISSUE = "issue", "Issue to a section"
    CONSUMPTION = "consumption", "Recorded consumption"
    WASTE = "waste", "Waste"
    INTERNAL_TRANSFER = "internal_transfer", "Transfer between locations"
    COUNT_ADJUST = "count_adjust", "Difference found by a count"
    COST_CORRECTION = "cost_correction", "Cost correction"
    REVERSAL = "reversal", "Reversal"


class DocumentStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    POSTED = "posted", "Posted"


class StockDocument(UuidModel):
    """Why stock moved. Posted once, with all of its moves, then fixed forever."""

    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="stock_documents")
    site = models.ForeignKey(StockSite, on_delete=models.PROTECT, related_name="documents")
    type = models.CharField(max_length=20, choices=DocumentType.choices)
    status = models.CharField(max_length=10, choices=DocumentStatus.choices, default=DocumentStatus.DRAFT)
    # Given when posted, so that numbers have no gaps.
    number = models.PositiveIntegerField(null=True, blank=True)
    occurred_at = models.DateTimeField()
    posted_at = models.DateTimeField(null=True, blank=True)
    reason = models.CharField(max_length=500, blank=True, default="")
    reverses = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversed_by")
    created_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    posted_by = models.ForeignKey(USER, null=True, on_delete=models.PROTECT, related_name="+")
    approved_by = models.ForeignKey(USER, null=True, on_delete=models.PROTECT, related_name="+")
    # Recorded at once under the owner's limits; someone still has to look at it.
    needs_review = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "stock_document"
        indexes = [
            models.Index(fields=["site", "-occurred_at"], name="stock_document_time"),
            # Drafts only exist while they are being posted; the database looks
            # them up whenever a total changes.
            models.Index(fields=["id"], condition=Q(status="draft"), name="stock_document_draft"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["site", "type", "number"], name="stock_document_number"),
            models.CheckConstraint(
                condition=~Q(status="posted")
                | Q(number__isnull=False, posted_at__isnull=False, posted_by__isnull=False),
                name="stock_document_posted_whole"),
            models.CheckConstraint(
                condition=Q(type="reversal", reverses__isnull=False)
                | (~Q(type="reversal") & Q(reverses__isnull=True)),
                name="stock_document_reversal"),
            models.CheckConstraint(
                condition=~Q(type__in=["waste", "count_adjust", "cost_correction", "reversal"]) | ~Q(reason=""),
                name="stock_document_reason"),
        ]


class ReviewOutcome(models.TextChoices):
    FINE = "fine", "Looked at, fine"
    PROBLEM = "problem", "Not right"  # put right by a reversal, never by a change


class StockReview(AppendOnlyModel):
    """Someone looked at a document that was recorded at once (``needs_review``).
    The document itself never changes, so the answer stands next to it: waiting
    means ``needs_review`` and no review."""

    document = models.OneToOneField(StockDocument, on_delete=models.PROTECT, related_name="review")
    outcome = models.CharField(max_length=10, choices=ReviewOutcome.choices)
    note = models.CharField(max_length=500, blank=True, default="")
    reviewed_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    # An owner working alone may review their own document; it is said openly.
    own_document = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "stock_review"
        constraints = [models.CheckConstraint(condition=Q(outcome="fine") | ~Q(note=""), name="stock_review_note")]


class MoveKind(models.TextChoices):
    OPENING = "opening", "Opening stock"
    RECEIPT = "receipt", "Received"
    SUPPLIER_RETURN = "supplier_return", "Returned to supplier"
    # Handed to a section that keeps no stock of its own. Not consumption.
    ISSUE = "issue", "Issued"
    # Someone recorded that it was really used.
    CONSUMPTION = "consumption", "Consumed"
    WASTE = "waste", "Wasted"
    TRANSFER = "transfer", "Moved"
    # A count found less or more. Says nothing about why: see StockDiscrepancy.
    COUNT_DIFFERENCE = "count_difference", "Difference found by a count"
    COST_CORRECTION = "cost_correction", "Cost corrected"


class CostState(models.TextChoices):
    KNOWN = "known", "Known"
    PROVISIONAL = "provisional", "Provisional"
    MISSING = "missing", "No price yet"


class StockMove(AppendOnlyModel):
    """One change of quantity and value: + in, - out."""

    id = models.BigAutoField(primary_key=True)
    document = models.ForeignKey(StockDocument, on_delete=models.PROTECT, related_name="moves")
    line = models.PositiveIntegerField()
    kind = models.CharField(max_length=20, choices=MoveKind.choices)
    site = models.ForeignKey(StockSite, on_delete=models.PROTECT, related_name="+")
    pool = models.ForeignKey(ValuationPool, on_delete=models.PROTECT, related_name="+")
    item = models.ForeignKey(StockItem, on_delete=models.PROTECT, related_name="moves")
    location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="+")
    lot = models.ForeignKey(StockLot, null=True, blank=True, on_delete=models.PROTECT, related_name="moves")
    qty = quantity()
    value = money()
    cost_state = models.CharField(max_length=12, choices=CostState.choices, default=CostState.KNOWN)
    reverses = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversed_by")
    occurred_at = models.DateTimeField()
    posted_at = models.DateTimeField()

    class Meta:
        db_table = "stock_move"
        ordering = ["id"]
        indexes = [
            models.Index(fields=["site", "item", "occurred_at"], name="stock_move_item_time"),
            models.Index(fields=["pool", "item", "id"], name="stock_move_pool"),
            models.Index(fields=["lot"], condition=Q(lot__isnull=False), name="stock_move_lot"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["document", "line"], name="stock_move_line"),
            models.CheckConstraint(
                condition=Q(kind="cost_correction", qty=0) & ~Q(value=0)
                | (~Q(kind="cost_correction") & (Q(qty__gt=0, value__gte=0) | Q(qty__lt=0, value__lte=0))),
                name="stock_move_signs"),
        ]


class StockLotLink(AppendOnlyModel):
    """This lot was made from, or opened from, that one. Traceability only: no
    quantity here is a price, and valuation never reads this table."""

    parent = models.ForeignKey(StockLot, on_delete=models.PROTECT, related_name="made_into")
    child = models.ForeignKey(StockLot, on_delete=models.PROTECT, related_name="made_from")
    document = models.ForeignKey(StockDocument, on_delete=models.PROTECT, related_name="lot_links")
    qty = quantity()

    class Meta:
        db_table = "stock_lot_link"
        constraints = [
            models.UniqueConstraint(fields=["parent", "child", "document"], name="stock_lot_link_once"),
            models.CheckConstraint(condition=Q(qty__gt=0) & ~Q(parent=F("child")), name="stock_lot_link_valid"),
        ]


# ── Totals (rebuilt from the moves) ──────────────────────────────────────────


class StockBalance(models.Model):
    """How much of an item (and lot) is at a location."""

    location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="balances")
    item = models.ForeignKey(StockItem, on_delete=models.PROTECT, related_name="balances")
    lot = models.ForeignKey(StockLot, null=True, blank=True, on_delete=models.PROTECT, related_name="balances")
    qty = quantity(default=0)

    class Meta:
        db_table = "stock_balance"
        constraints = [
            models.UniqueConstraint(fields=["location", "item", "lot"], condition=Q(lot__isnull=False),
                                    name="stock_balance_lot"),
            models.UniqueConstraint(fields=["location", "item"], condition=Q(lot__isnull=True),
                                    name="stock_balance_no_lot"),
        ]


class StockCost(models.Model):
    """How much of an item a pool holds and what all of it is worth. Its row is
    also the lock: whoever moves an item in a pool holds it."""

    pool = models.ForeignKey(ValuationPool, on_delete=models.PROTECT, related_name="costs")
    item = models.ForeignKey(StockItem, on_delete=models.PROTECT, related_name="costs")
    qty = quantity(default=0)
    value = money(default=0)

    class Meta:
        db_table = "stock_cost"
        constraints = [models.UniqueConstraint(fields=["pool", "item"], name="stock_cost_once")]


class StockCounter(models.Model):
    site = models.ForeignKey(StockSite, on_delete=models.CASCADE, related_name="+")
    type = models.CharField(max_length=20)
    last = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "stock_counter"
        constraints = [models.UniqueConstraint(fields=["site", "type"], name="stock_counter_once")]


# ── Differences nobody has explained yet ─────────────────────────────────────


class DiscrepancyStatus(models.TextChoices):
    OPEN = "open", "Cause unknown"
    EXPLAINED = "explained", "Fully explained"


class StockDiscrepancy(UuidModel):
    """What a count found that the records do not explain. Starts, and may stay,
    with an unknown cause. It is not consumption, waste or a confirmed shortage
    until a person says so, with a reason."""

    site = models.ForeignKey(StockSite, on_delete=models.PROTECT, related_name="discrepancies")
    move = models.OneToOneField(StockMove, on_delete=models.PROTECT, related_name="discrepancy")
    status = models.CharField(max_length=10, choices=DiscrepancyStatus.choices, default=DiscrepancyStatus.OPEN)
    # Same sign as the move: - less than expected, + more.
    qty = quantity()
    unexplained_qty = quantity()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "stock_discrepancy"
        indexes = [models.Index(fields=["site", "status"], name="stock_discrepancy_open")]


class Finding(models.TextChoices):
    CONSUMPTION = "consumption", "Used but not recorded"
    WASTE = "waste", "Thrown away but not recorded"
    SHORTAGE = "shortage", "Confirmed shortage"
    ENTRY_MISTAKE = "entry_mistake", "Mistake in a document or count"
    # Takes an earlier finding back; the quantity is unexplained again.
    WITHDRAWN = "withdrawn", "Earlier finding withdrawn"


class DiscrepancyFinding(AppendOnlyModel):
    """What a person found out about part of a difference."""

    discrepancy = models.ForeignKey(StockDiscrepancy, on_delete=models.PROTECT, related_name="findings")
    finding = models.CharField(max_length=20, choices=Finding.choices)
    qty = quantity()
    reason = models.CharField(max_length=500)
    withdraws = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="withdrawn_by")
    created_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "stock_discrepancy_finding"
        constraints = [
            models.CheckConstraint(condition=~Q(reason=""), name="stock_finding_reason"),
            models.CheckConstraint(
                condition=Q(finding="withdrawn", withdraws__isnull=False)
                | (~Q(finding="withdrawn") & Q(withdraws__isnull=True)), name="stock_finding_withdraws"),
        ]
