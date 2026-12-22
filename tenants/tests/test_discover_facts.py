"""Discover values the system works out itself (tenants.services.discover_facts)."""
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from access.tests.helpers import make_branch, make_tenant, make_user
from analytics.models import BranchDayStats
from menu.models import MenuCategory, MenuItem
from reviews.models import Review
from tenants.services import discover_facts
from tenants.tasks import refresh_discover_facts
from tenants.tests.category_helpers import category, give, translation_language


class DiscoverFactsTests(TestCase):
    @property
    def tags(self):
        return [category("cafe", slug).names["fa"] for slug in ("specialty-coffee", "bakery-cafe")]

    def setUp(self):
        cache.clear()
        self.owner, self.tenant = make_tenant(business_types=["cafe"])
        self.branch = self.branch_of(self.tenant, name="A")
        give(self.tenant, "cafe", "specialty-coffee", "bakery-cafe")

    def branch_of(self, tenant, **kwargs):
        return make_branch(tenant, status="active", is_active=True, **kwargs)

    def menu(self, branch, price, category="Drinks", names=("A",), **kwargs):
        cat, _ = MenuCategory.objects.get_or_create(branch=branch, name=category)
        for name in names:
            MenuItem.all_objects.create(branch=branch, category=cat, name=name, price=price, **kwargs)

    def facts(self, tenant=None):
        discover_facts.refresh()
        return discover_facts.facts_of((tenant or self.tenant).id)

    def test_tags_come_from_all_branches_then_the_menu(self):
        own = self.branch_of(self.tenant, name="B")
        give(own, "cafe", "dessert-cafe", "bakery-cafe")
        self.menu(self.branch, 5, "Hot drinks", ("A", "B"))
        self.menu(self.branch, 5, "bakery CAFE")
        with translation_language("en"):
            tags = self.facts()["tags"]
        # Bakery is on both branches; the menu's own "bakery CAFE" is not repeated.
        self.assertEqual(tags[0], "Bakery Cafe")
        self.assertEqual(sorted(tags[1:3]), ["Dessert Cafe", "Specialty Coffee"])
        self.assertEqual(tags[3:], ["Hot drinks"])

    def test_tags_are_named_in_the_request_language(self):
        self.facts()
        for language, name in (("en", "Specialty Coffee"), ("fa", category("cafe", "specialty-coffee").names["fa"])):
            with translation_language(language):
                self.assertEqual(discover_facts.facts_of(self.tenant.id)["tags"][0], name)

    def test_hidden_branches_do_not_count(self):
        hidden = self.branch_of(self.tenant, marketplace_visible=False)
        give(hidden, "cafe", "study-cafe")
        self.assertNotIn(category("cafe", "study-cafe").names["fa"], self.facts()["tags"])

    def test_price_level_compares_businesses_of_the_same_type(self):
        self.menu(self.branch, 10)
        self.assertNotIn("priceLevel", self.facts())  # nobody to compare with
        others = []
        for price in (20, 30, 40):
            _, other = make_tenant(business_types=["cafe"])
            self.menu(self.branch_of(other), price)
            others.append(other)
        _, clinic = make_tenant(business_types=["clinic"])
        self.menu(self.branch_of(clinic), 1)
        discover_facts.refresh()
        levels = [discover_facts.facts_of(t.id).get("priceLevel") for t in (self.tenant, *others, clinic)]
        self.assertEqual(levels, [1, 2, 3, 4, None])

    def test_popular_adds_up_all_branches(self):
        second = self.branch_of(self.tenant)
        today = timezone.now().date()
        BranchDayStats.objects.create(branch=self.branch, day=today - timedelta(days=2), time_zone="UTC", revenue=0, orders=12)
        self.assertFalse(self.facts()["popular"])
        BranchDayStats.objects.create(branch=second, day=today - timedelta(days=3), time_zone="UTC", revenue=0, orders=10)
        self.assertTrue(self.facts()["popular"])
        BranchDayStats.objects.update(day=today - timedelta(days=45))
        self.assertFalse(self.facts()["popular"])

    def test_featured_needs_a_high_rating_from_enough_reviews(self):
        for n in range(9):
            Review.objects.create(tenant=self.tenant, customer=make_user(), rating=5)
        self.assertFalse(self.facts()["featured"])
        Review.objects.create(tenant=self.tenant, customer=make_user(), rating=4)
        self.assertTrue(self.facts()["featured"])

    def test_new_for_sixty_days(self):
        self.assertTrue(self.facts()["isNew"])
        type(self.tenant).objects.filter(pk=self.tenant.pk).update(created_at=timezone.now() - timedelta(days=61))
        self.assertFalse(self.facts()["isNew"])

    def test_typed_in_values_are_dropped_and_the_owner_sees_the_real_ones(self):
        client = APIClient()
        client.force_authenticate(self.owner)
        url = f"/api/tenants/{self.tenant.id}/settings/"
        res = client.patch(url, {"marketplace": {"tagline": "Hi", "featured": True, "popular": True, "tags": ["Fake"], "priceLevel": 4}}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        shown = res.json()["settings"]["marketplace"]
        self.assertEqual((shown["tagline"], shown["featured"], shown["popular"]), ("Hi", False, False))
        self.assertEqual(shown["tags"], self.tags)
        self.assertNotIn("priceLevel", shown)
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.settings["marketplace"], {"tagline": "Hi"})
        # The same values are public.
        row = APIClient().get("/api/public/discover/").json()["results"][0]["marketplace"]
        self.assertEqual((row["tags"], row["featured"], row["isNew"]), (self.tags, False, True))

    def test_a_business_without_an_entry_is_worked_out_at_once_and_hourly(self):
        self.assertEqual(discover_facts.facts_of(self.tenant.id)["tags"], self.tags)
        with self.assertNumQueries(0):
            discover_facts.facts_of(self.tenant.id)
        self.assertEqual(refresh_discover_facts()["businesses"], 1)
