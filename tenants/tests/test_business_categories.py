"""Business types and their categories: lists, choosing, changing type, the
superuser panel, and what happened to the old cuisines."""
import importlib
from types import SimpleNamespace
from unittest import mock

from django.apps import apps
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from access.tests.helpers import make_branch, make_tenant, make_user
from tenants import categories as service
from tenants.models import (
    Branch,
    BranchCategory,
    BusinessCategory,
    BusinessRequest,
    BusinessTypeRecord,
    Tenant,
    TenantCategory,
)
from tenants.tests.category_helpers import category, give

PUBLIC = "/api/public/business-types/"
ADMIN = "/api/superadmin/business-types/"
ONE = "/api/superadmin/business-categories/"

# type: (section label, one of its categories)
EXPECTED = {
    "restaurant": ("Cuisine", "Italian"),
    "cafe": ("Cafe Type", "Specialty Coffee"),
    "bar": ("Bar Type", "Cocktail Bar"),
    "food_truck": ("Food Type", "Burger"),
    "food_court": ("Food Categories", "Fast Food"),
    "mobile_cafe": ("Mobile Cafe Type", "Mobile Coffee"),
    "gym": ("Fitness Type", "Yoga"),
    "beauty_salon": ("Beauty Services", "Manicure"),
    "clinic": ("Medical Specialty", "Dentistry"),
}


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.owner, self.tenant = make_tenant(business_types=["restaurant"])
        self.branch = make_branch(self.tenant, name="Main", status="active", is_active=True, is_default=True)
        self.client = APIClient(HTTP_ACCEPT_LANGUAGE="en")
        self.client.force_authenticate(self.owner)
        self.root = APIClient(HTTP_ACCEPT_LANGUAGE="en")
        self.root.force_authenticate(make_user(is_superuser=True, is_staff=True))

    def slugs(self, owner):
        return sorted(owner.category_links.values_list("category__slug", flat=True))

    def classify(self, **body):
        return self.client.patch(f"/api/tenants/{self.tenant.id}/classification/", body, format="json")


class CatalogTests(Base):
    def test_every_type_has_its_own_label_and_categories(self):
        rows = {row["slug"]: row for row in APIClient().get(PUBLIC, HTTP_ACCEPT_LANGUAGE="en").json()}
        self.assertEqual(set(rows), set(EXPECTED))
        for slug, (label, example) in EXPECTED.items():
            names = [c["name"] for c in rows[slug]["categories"]]
            self.assertEqual(rows[slug]["categoryLabel"], label)
            self.assertIn(example, names)
            self.assertEqual(len(names), len({n.casefold() for n in names}), slug)

    def test_every_name_is_in_all_languages(self):
        for record in BusinessTypeRecord.objects.all():
            self.assertEqual(service.missing_languages(record.names), [])
            self.assertEqual(service.missing_languages(record.category_labels), [])
        for row in BusinessCategory.objects.all():
            self.assertEqual(service.missing_languages(row.names), [], row.slug)

    def test_disabled_ones_only_when_asked(self):
        BusinessCategory.objects.filter(pk=category("gym", "yoga").pk).update(is_active=False)
        cache.clear()

        def gym(**params):
            rows = APIClient().get(PUBLIC, params).json()
            return [c["slug"] for row in rows if row["slug"] == "gym" for c in row["categories"]]

        self.assertNotIn("yoga", gym())
        self.assertIn("yoga", gym(include_inactive="1"))


class ChoosingTests(Base):
    def test_every_type_can_be_chosen_with_its_own_categories_only(self):
        for slug in EXPECTED:
            own = list(BusinessCategory.objects.filter(business_type__slug=slug).values_list("id", flat=True)[:2])
            other = BusinessCategory.objects.exclude(business_type__slug=slug).first()
            res = self.classify(business_types=[slug], category_ids=own)
            self.assertEqual(res.status_code, 200, res.content)
            self.assertEqual([c["id"] for c in res.json()["categories"]], own)
            self.assertEqual({c["label"] for c in res.json()["categories"]}, {EXPECTED[slug][0]})
            res = self.classify(category_ids=[*own, other.id])
            self.assertEqual(res.status_code, 400)
            self.assertIn("category_ids", res.json())
            self.assertEqual(set(service.link_ids(self.tenant)), set(own))

    def test_changing_the_type_drops_only_what_no_longer_fits(self):
        give(self.tenant, "restaurant", "italian", "persian")
        give(self.branch, "restaurant", "persian")
        self.tenant.business_types = ["restaurant", "cafe"]
        self.tenant.save()
        self.assertEqual(self.slugs(self.tenant), ["italian", "persian"])
        coffee = category("cafe", "specialty-coffee").id
        self.assertEqual(self.classify(category_ids=[*service.link_ids(self.tenant), coffee]).status_code, 200)

        res = self.classify(business_types=["cafe"])
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(self.slugs(self.tenant), ["specialty-coffee"])
        self.assertEqual(self.slugs(self.branch), [])

    def test_categories_of_the_old_type_are_refused_with_the_new_type(self):
        give(self.tenant, "restaurant", "italian")
        res = self.classify(business_types=["gym"], category_ids=[category("restaurant", "italian").id])
        self.assertEqual(res.status_code, 400)
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.business_types, ["restaurant"])
        self.assertEqual(self.slugs(self.tenant), ["italian"])

    def test_a_disabled_category_stays_but_cannot_be_newly_chosen(self):
        italian = category("restaurant", "italian")
        give(self.tenant, "restaurant", "italian")
        italian.is_active = False
        italian.save()
        persian = category("restaurant", "persian").id
        self.assertEqual(self.classify(category_ids=[italian.id, persian]).status_code, 200)
        self.assertEqual(self.classify(category_ids=[persian]).status_code, 200)
        self.assertEqual(self.classify(category_ids=[italian.id]).status_code, 400)

    def test_a_disabled_type_stays_but_cannot_be_newly_chosen(self):
        gym = BusinessTypeRecord.objects.get(slug="gym")
        gym.is_active = False
        gym.save()
        self.assertEqual(self.classify(business_types=["gym"]).status_code, 400)
        Tenant.objects.filter(pk=self.tenant.pk).update(business_types=["gym"])
        yoga = category("gym", "yoga").id
        self.assertEqual(self.classify(business_types=["gym"], category_ids=[yoga]).status_code, 200)

    def test_only_the_owner_or_a_superuser(self):
        url = f"/api/tenants/{self.tenant.id}/classification/"
        other = APIClient()
        self.assertEqual(other.patch(url, {}, format="json").status_code, 401)
        other.force_authenticate(make_user())
        self.assertEqual(other.patch(url, {"category_ids": []}, format="json").status_code, 403)
        self.assertEqual(self.root.patch(url, {"category_ids": []}, format="json").status_code, 200)

    def test_create_a_business_with_categories(self):
        italian = category("restaurant", "italian").id
        body = {"name": "New one", "business_types": ["restaurant"]}
        res = self.root.post("/api/tenants/create/", {**body, "category_ids": [category("bar", "pub").id]},
                               format="json")
        self.assertEqual(res.status_code, 400, res.content)
        self.assertFalse(Tenant.objects.filter(name="New one").exists())
        res = self.root.post("/api/tenants/create/", {**body, "category_ids": [italian, italian]}, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(self.slugs(Tenant.objects.get(name="New one")), ["italian"])
        # As form data, the way the business wizard sends it with a logo.
        res = self.root.post("/api/tenants/create/", {
            "name": "Form one", "business_types": '["restaurant"]', "category_ids": f"[{italian}]",
        }, format="multipart")
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(self.slugs(Tenant.objects.get(name="Form one")), ["italian"])

    def test_an_update_without_categories_keeps_them(self):
        give(self.tenant, "restaurant", "italian")
        body = {"name": self.tenant.name, "status": "active", "business_types": ["restaurant"]}
        res = self.client.put(f"/api/tenants/{self.tenant.id}/update/", body, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(self.slugs(self.tenant), ["italian"])


class BranchTests(Base):
    def edit(self, **body):
        return self.client.patch(f"/api/branches/{self.branch.id}/", body, format="json")

    def test_a_branch_follows_the_business_until_it_has_its_own(self):
        give(self.tenant, "restaurant", "italian")
        res = self.edit(phone="+15550001122")
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual(([c["name"] for c in body["categories"]], body["ownCategoryIds"]), (["Italian"], []))

        persian = category("restaurant", "persian").id
        body = self.edit(category_ids=[persian]).json()
        self.assertEqual(([c["name"] for c in body["categories"]], body["ownCategoryIds"]), (["Persian"], [persian]))
        self.assertEqual(self.edit(category_ids=[category("gym", "yoga").id]).status_code, 400)
        self.assertEqual([c["name"] for c in self.edit(category_ids=[]).json()["categories"]], ["Italian"])

    def test_a_change_of_the_business_reaches_cached_branches(self):
        give(self.tenant, "restaurant", "italian")
        url = "/api/public/discover/"

        def shown():
            return [c["slug"] for c in self.client.get(url).json()["results"][0]["branches"][0]["categories"]]

        self.assertEqual(shown(), ["italian"])
        with self.captureOnCommitCallbacks(execute=True):
            self.classify(category_ids=[category("restaurant", "persian").id])
        self.assertEqual(shown(), ["persian"])

    def test_amenities_do_not_depend_on_categories(self):
        Branch.objects.filter(pk=self.branch.pk).update(amenities=["wifi", "parking"])
        give(self.tenant, "restaurant", "italian")
        self.assertEqual(self.classify(business_types=["gym"], category_ids=[]).status_code, 200)
        self.branch.refresh_from_db()
        self.assertEqual(self.branch.amenities, ["wifi", "parking"])
        body = self.edit(amenities=["wifi"], category_ids=[category("gym", "yoga").id]).json()
        self.assertEqual((body["amenities"], [c["slug"] for c in body["categories"]]), (["wifi"], ["yoga"]))
        body = self.edit(amenities=[]).json()
        self.assertEqual((body["amenities"], [c["slug"] for c in body["categories"]]), ([], ["yoga"]))


class RequestTests(Base):
    def test_the_applicants_choice_reaches_the_business(self):
        applicant = make_user()
        client = APIClient(HTTP_ACCEPT_LANGUAGE="en")
        client.force_authenticate(applicant)
        body = {"name": "Dr. Good", "business_type": "clinic", "phone": "+15550001122", "address": "1 Main"}
        bad = client.post("/api/tenants/business-requests/",
                          {**body, "category_ids": [category("gym", "yoga").id]}, format="json")
        self.assertEqual(bad.status_code, 400)
        self.assertIn("category_ids", bad.json())
        dentist = category("clinic", "dentistry")
        res = client.post("/api/tenants/business-requests/", {**body, "category_ids": [dentist.id]}, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual([c["name"] for c in res.json()["categories"]], ["Dentistry"])
        # Turned off while waiting: the applicant still gets it.
        dentist.is_active = False
        dentist.save()
        item = BusinessRequest.objects.get(user=applicant)
        res = self.root.post(f"/api/superadmin/business-requests/{item.id}/approve/", {}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        item.refresh_from_db()
        self.assertEqual(self.slugs(item.tenant), ["dentistry"])


class SuperuserTests(Base):
    def rows(self, res):
        self.assertIn(res.status_code, (200, 201), res.content)
        return {row["slug"]: row for row in res.json()}

    def test_only_superusers(self):
        self.assertEqual(self.client.get(ADMIN).status_code, 403)
        self.assertEqual(self.client.post(ADMIN, {}, format="json").status_code, 403)
        self.assertEqual(self.client.delete(f"{ONE}{category('gym', 'yoga').id}/").status_code, 403)

    def test_a_new_type_works_everywhere_at_once(self):
        rows = self.rows(self.root.post(ADMIN, {
            "names": {"en": "Pet Shop", "fa": "پت‌شاپ"}, "category_labels": {"en": "Pet Services"}, "icon": "🐾",
        }, format="json"))
        shop = rows["pet_shop"]
        self.assertEqual((shop["built_in"], shop["missing"]), (False, ["ar", "fa"]))
        rows = self.rows(self.root.post(f"{ADMIN}{shop['id']}/categories/", {"names": {"en": "Grooming"}}, format="json"))
        grooming = rows["pet_shop"]["categories"][0]["id"]
        res = self.classify(business_types=["pet_shop"], category_ids=[grooming])
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["categories"][0]["label"], "Pet Services")

        # In use: cannot go. Unused: can.
        self.assertEqual(self.root.delete(f"{ADMIN}{shop['id']}/").json()["usage"], {"businesses": 1})
        self.classify(business_types=["cafe"])
        self.assertNotIn("pet_shop", self.rows(self.root.delete(f"{ADMIN}{shop['id']}/")))

    def test_built_in_types_can_only_be_turned_off(self):
        gym = BusinessTypeRecord.objects.get(slug="gym")
        self.assertEqual(self.root.delete(f"{ADMIN}{gym.id}/").status_code, 409)
        rows = self.rows(self.root.patch(f"{ADMIN}{gym.id}/", {
            "is_active": False, "category_labels": {"en": "Workouts"}}, format="json"))
        self.assertEqual((rows["gym"]["is_active"], rows["gym"]["category_labels"]), (False, {"en": "Workouts"}))
        self.assertEqual(self.root.patch(f"{ADMIN}{gym.id}/", {"slug": "fitness"}, format="json").status_code, 400)

    def test_no_duplicate_categories_in_a_type(self):
        gym = BusinessTypeRecord.objects.get(slug="gym")
        url = f"{ADMIN}{gym.id}/categories/"
        self.assertEqual(self.root.post(url, {"names": {"en": " yoga "}}, format="json").status_code, 400)
        self.assertEqual(self.root.post(url, {"names": {}}, format="json").status_code, 400)
        # Another type may have the same name.
        clinic = BusinessTypeRecord.objects.get(slug="clinic")
        self.assertEqual(
            self.root.post(f"{ADMIN}{clinic.id}/categories/", {"names": {"en": "Yoga"}}, format="json").status_code, 201)
        pilates = category("gym", "pilates")
        self.assertEqual(self.root.patch(f"{ONE}{pilates.id}/", {"names": {"en": "Yoga"}}, format="json").status_code, 400)
        rows = self.rows(self.root.patch(f"{ONE}{pilates.id}/", {"names": {"en": "Reformer"}}, format="json"))
        self.assertIn("Reformer", [c["names"].get("en") for c in rows["gym"]["categories"]])

    def test_new_order(self):
        gym = BusinessTypeRecord.objects.get(slug="gym")
        ids = list(gym.categories.values_list("id", flat=True))
        rows = self.rows(self.root.post(f"{ADMIN}{gym.id}/categories/reorder/", {"ids": ids[::-1]}, format="json"))
        self.assertEqual([c["id"] for c in rows["gym"]["categories"]], ids[::-1])
        rows = self.rows(self.root.post(f"{ADMIN}reorder/", {"ids": [gym.id]}, format="json"))
        self.assertEqual(list(rows)[:2], ["gym", "restaurant"])
        self.assertEqual(self.root.post(f"{ADMIN}reorder/", {}, format="json").status_code, 400)

    def test_deleting_a_used_category_needs_a_replacement(self):
        italian, persian = give(self.tenant, "restaurant", "italian", "persian")
        give(self.branch, "restaurant", "italian")
        res = self.root.delete(f"{ONE}{italian}/")
        self.assertEqual((res.status_code, res.json()["code"]), (409, "in_use"))
        self.assertEqual(res.json()["usage"], {"businesses": 1, "branches": 1, "requests": 0})
        yoga = category("gym", "yoga").id
        for bad in (yoga, italian, "x"):
            self.assertEqual(self.root.delete(f"{ONE}{italian}/?replace_with={bad}").status_code, 400)
        self.assertEqual(self.root.delete(f"{ONE}{italian}/?replace_with={persian}").status_code, 200)
        self.assertEqual((self.slugs(self.tenant), self.slugs(self.branch)), (["persian"], ["persian"]))
        self.assertEqual(self.root.delete(f"{ONE}{yoga}/").status_code, 200)

    def test_ai_fills_missing_languages(self):
        gym = BusinessTypeRecord.objects.get(slug="gym")
        row = BusinessCategory.objects.create(business_type=gym, slug="climbing", names={"en": "Climbing"})
        answer = SimpleNamespace(result=SimpleNamespace(data={"entries": [
            {"key": "0", "fa": "سنگ‌نوردی", "en": "Wall", "ar": "تسلق"},
        ]}))
        with mock.patch("ai.router.run", return_value=answer) as run, \
                mock.patch("tenants.amenities._country", return_value="IR"):
            res = self.root.post(f"{ADMIN}translate/", {"ids": [gym.id]}, format="json")
        self.assertEqual((res.status_code, res.json()["translated"], run.call_count), (200, 1, 1))
        row.refresh_from_db()
        self.assertEqual(row.names, {"fa": "سنگ‌نوردی", "en": "Climbing", "ar": "تسلق"})


class OldCuisinesTests(Base):
    """Migration 0036 on businesses that had cuisines."""

    def migrate(self):
        importlib.import_module("tenants.migrations.0036_seed_business_categories").forwards(apps, None)
        cache.clear()

    def test_cuisines_become_categories_and_nothing_is_lost(self):
        second = make_branch(self.tenant, name="Second")
        plain = make_branch(self.tenant, name="Plain")
        Branch.objects.filter(pk=self.branch.pk).update(cuisines=["Italian", "Coffee", "Grandma's stew"])
        Branch.objects.filter(pk=second.pk).update(cuisines=["ایتالیایی"], amenities=["wifi"])
        before = list(Branch.objects.order_by("id").values("id", "cuisines", "amenities", "slug"))
        count = BusinessCategory.objects.count()
        self.migrate()

        self.assertEqual(list(Branch.objects.order_by("id").values("id", "cuisines", "amenities", "slug")), before)
        self.assertEqual(self.slugs(self.tenant), ["coffee", "grandmas-stew", "italian"])
        self.assertEqual(self.slugs(self.branch), [])   # same as the business
        self.assertEqual(self.slugs(second), ["italian"])
        self.assertEqual(self.slugs(plain), [])
        # Only the two texts without a match were added, turned off.
        self.assertEqual(BusinessCategory.objects.count(), count + 2)
        self.assertFalse(category("restaurant", "coffee").is_active)
        self.assertEqual(service.missing_languages(category("restaurant", "coffee").names), [])
        # The owner can save the page as it is.
        self.assertEqual(self.classify(category_ids=service.link_ids(self.tenant)).status_code, 200)

        links = TenantCategory.objects.count(), BranchCategory.objects.count()
        self.migrate()  # again: no change
        self.assertEqual((TenantCategory.objects.count(), BranchCategory.objects.count()), links)
        self.assertEqual(BusinessCategory.objects.count(), count + 2)

    def test_cuisines_stay_within_the_type_of_the_business(self):
        _, cafe = make_tenant(business_types=["cafe"])
        branch = make_branch(cafe)
        Branch.objects.filter(pk=branch.pk).update(cuisines=["Italian", "Specialty Coffee"])
        _, untyped = make_tenant(business_types=[])
        other = make_branch(untyped)
        Branch.objects.filter(pk=other.pk).update(cuisines=["Italian"])
        self.migrate()
        types = set(cafe.category_links.values_list("category__business_type__slug", flat=True))
        self.assertEqual(types, {"cafe"})
        self.assertEqual(self.slugs(cafe), ["italian", "specialty-coffee"])
        # Saving a business without a type does not drop what it had.
        untyped.save()
        self.assertEqual(self.slugs(untyped), ["italian"])
