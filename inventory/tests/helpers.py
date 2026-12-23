import uuid
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from access.models import Role
from access.tests.helpers import create_canonical_assignment, make_branch, make_membership, make_tenant, make_user
from bizcore.models import ApprovalPolicy, BusinessModule, LegalEntity
from inventory.models import StockItem, StockSite, StorageLocation, ValuationPool
from inventory.services.ledger import Draft, Line, post

D = Decimal


class World:
    """One business: a branch with a store room and a kitchen, and some goods."""

    def __init__(self, status="active", **pool):
        self.owner, self.tenant = make_tenant()
        self.branch = make_branch(self.tenant)
        self.entity = LegalEntity.objects.create(tenant=self.tenant, name="Company", is_default=True)
        self.pool = self.make_pool("Branch")
        self.site = StockSite.objects.create(tenant=self.tenant, kind="branch", branch=self.branch, pool=self.pool, name="Branch")
        self.store = StorageLocation.objects.create(site=self.site, name="Store")
        self.kitchen = StorageLocation.objects.create(site=self.site, name="Kitchen", kind="kitchen")
        self.flour = self.item("flour")
        if status:
            BusinessModule.objects.create(tenant=self.tenant, module="inventory", status=status, changed_by=self.owner)

    def make_pool(self, name, entity=None):
        return ValuationPool.objects.create(tenant=self.tenant, legal_entity=entity or self.entity, name=name, currency="IRT")

    def item(self, code, **kw):
        return StockItem.objects.create(tenant=self.tenant, code=code, name=code, base_unit="g", **kw)

    def central(self, pool=None):
        site = StockSite.objects.create(tenant=self.tenant, kind="central", pool=pool or self.make_pool("Central"), name="Central")
        return site, StorageLocation.objects.create(site=site, name="Main")

    def staff(self, role, **kw):
        user = make_user()
        kw = kw or {"branch": self.branch}
        assignment = create_canonical_assignment(
            membership=make_membership(user=user, tenant=self.tenant), role=Role.objects.get(slug=role), **kw)
        return user, assignment

    def limit(self, action, mode, min_value=0, count=1):
        ApprovalPolicy.objects.create(tenant=self.tenant, action=action, mode=mode, min_value=min_value,
                                      required_count=count, updated_by=self.owner)

    def draft(self, type, *lines, site=None, reason="", ago=0, **kw):
        return Draft(tenant_id=self.tenant.pk, site_id=(site or self.site).pk, type=type, reason=reason,
                     occurred_at=timezone.now() - timedelta(days=ago), lines=tuple(lines), **kw)

    def line(self, qty, value, item=None, at=None, lot=None, **kw):
        return Line((item or self.flour).pk, (at or self.store).pk, D(str(qty)), D(str(value)), lot and lot.pk, **kw)

    def post(self, type, *lines, user=None, key=None, **kw):
        return post(user=user or self.owner, draft=self.draft(type, *lines, **kw), key=key or uuid.uuid4().hex)

    def receive(self, qty, value, **kw):
        return self.post("receipt", self.line(qty, value, **kw))
