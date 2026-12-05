"""Customer reviews and links to reviews on other sites."""
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from access.tests.helpers import create_canonical_assignment, get_role, make_branch, make_membership, make_tenant, make_user
from menu.models import MenuCategory, MenuItem
from orders.models import Order, OrderItem
from reviews.models import Review
from tenants.models import Tenant


class ReviewTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.owner, self.tenant = make_tenant()
        Tenant.objects.filter(pk=self.tenant.pk).update(settings={"marketplace": {"rating": 4.9, "reviewCount": 999}})
        self.branch = make_branch(self.tenant)
        self.category = MenuCategory.objects.create(branch=self.branch, name="Coffee")
        self.latte = MenuItem.all_objects.create(branch=self.branch, category=self.category, name="Latte", price=1)
        self.customer = make_user(first_name="Sara", last_name="Ahmadi")
        self.base = f"/api/tenants/{self.tenant.id}/reviews/"

    def write(self, user, body, status=None):
        self.client.force_authenticate(user)
        res = self.client.post(self.base, body, format="json")
        if status is not None:
            self.assertEqual(res.status_code, status, res.content)
        return res

    def finished_order(self, user, item=None):
        order = Order.objects.create(customer=user, branch=self.branch, status="completed", order_number=f"N{Order.objects.count()}")
        if item is not None:
            OrderItem.objects.create(order=order, menu_item=item, name=item.name, quantity=1, unit_price=1, total_price=1)
        return order

    def test_customer_writes_and_updates_one_review(self):
        first = self.write(self.customer, {"rating": 4, "comment": "Nice", "branchId": str(self.branch.id), "visitType": "dine_in"}, 201).json()
        self.assertEqual((first["customerName"], first["rating"], first["status"], first["verifiedVisit"]), ("Sara A.", 4, "published", False))
        again = self.write(self.customer, {"rating": 5, "comment": "Even better", "branchId": str(self.branch.id)}, 200).json()
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(Review.objects.count(), 1)

    def test_verified_visit_from_a_finished_order(self):
        self.finished_order(self.customer)
        review = self.write(self.customer, {"rating": 5, "comment": "Great"}, 201).json()
        self.assertTrue(review["verifiedVisit"])

    def test_anonymous_and_staff_cannot_write_and_input_is_checked(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.post(self.base, {"rating": 5}, format="json").status_code, 401)
        self.write(self.owner, {"rating": 5}, 403)
        staff = make_user()
        make_membership(user=staff, tenant=self.tenant)
        self.write(staff, {"rating": 5}, 403)
        self.write(self.customer, {"rating": 6}, 400)
        self.write(self.customer, {"rating": 3, "comment": "x" * 2001}, 400)
        self.write(self.customer, {"rating": 3, "visitDate": (timezone.localdate() + timedelta(days=2)).isoformat()}, 400)
        _, other = make_tenant()
        self.write(self.customer, {"rating": 3, "branchId": str(make_branch(other).id)}, 400)

    def test_list_breakdown_and_public_rating_replace_typed_numbers(self):
        # Before any review the typed 4.9 / 999 are not shown.
        public = self.client.get(f"/api/tenants/{self.tenant.id}/").json()
        self.assertNotIn("rating", public["settings"].get("marketplace", {}))
        for stars in (5, 4, 2):
            self.write(make_user(), {"rating": stars, "comment": "ok"}, 201)
        self.client.force_authenticate(None)
        data = self.client.get(self.base, {"sort": "highest"}).json()
        self.assertEqual([r["rating"] for r in data["reviews"]], [5, 4, 2])
        self.assertEqual((data["total"], data["breakdown"]["average"]), (3, 3.7))
        self.assertEqual([d["count"] for d in data["breakdown"]["distribution"]], [1, 1, 0, 1, 0])
        public = self.client.get(f"/api/tenants/{self.tenant.id}/").json()["settings"]["marketplace"]
        self.assertEqual((public["rating"], public["reviewCount"]), (3.7, 3))
        branch_rating = self.client.get(f"/api/tenants/{self.tenant.id}/branches/{self.branch.id}/reviews/rating/").json()
        self.assertEqual(branch_rating["total"], 0)

    def test_owner_replies_moderates_and_pins(self):
        review_id = self.write(self.customer, {"rating": 2, "comment": "Slow"}, 201).json()["id"]
        self.client.force_authenticate(self.owner)
        url = f"{self.base}{review_id}/"
        reply = self.client.post(f"{url}reply/", {"text": "Sorry, we are on it."}, format="json").json()
        self.assertEqual(reply["ownerReply"]["text"], "Sorry, we are on it.")
        self.assertEqual(reply["ownerReply"]["authorName"], self.tenant.name)  # the business speaks
        edited = self.client.patch(f"{url}reply/", {"text": "Fixed now."}, format="json").json()
        self.assertTrue(edited["ownerReply"]["updated_at"])
        self.assertNotIn("ownerReply", self.client.delete(f"{url}reply/").json())
        hidden = self.client.patch(f"{url}moderate/", {"status": "hidden", "pinned": True}, format="json").json()
        self.assertEqual((hidden["status"], hidden["pinned"]), ("hidden", True))
        # Hidden: gone for the public, still in the owner's queue.
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(self.base).json()["total"], 0)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get(self.base, {"status": "all"}).json()["total"], 1)
        self.assertEqual(self.client.patch(f"{url}moderate/", {"status": "deleted"}, format="json").status_code, 400)

    def test_review_permissions_follow_roles(self):
        review_id = self.write(self.customer, {"rating": 4}, 201).json()["id"]
        url = f"{self.base}{review_id}/reply/"
        for role, expected in (("support", 403), ("manager", 200)):
            staff = make_user()
            membership = make_membership(user=staff, tenant=self.tenant)
            create_canonical_assignment(membership=membership, role=get_role(role), all_locations=True)
            self.client.force_authenticate(staff)
            self.assertEqual(self.client.post(url, {"text": "Thanks"}, format="json").status_code, expected, role)
            self.assertEqual(self.client.get(f"{self.base}analytics/").status_code, 200, role)
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.post(url, {"text": "x"}, format="json").status_code, 403)
        self.assertEqual(self.client.get(f"{self.base}analytics/").status_code, 403)

    def test_helpful_once_per_person_and_not_for_yourself(self):
        review_id = self.write(self.customer, {"rating": 5}, 201).json()["id"]
        url = f"{self.base}{review_id}/helpful/"
        reader = make_user()
        self.client.force_authenticate(reader)
        self.assertEqual(self.client.post(url).json(), {"helpfulCount": 1})
        self.assertEqual(self.client.post(url).json(), {"helpfulCount": 1})
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.post(url).status_code, 400)

    def test_menu_item_reviews_update_the_item_rating(self):
        self.finished_order(self.customer, self.latte)
        self.client.force_authenticate(self.customer)
        res = self.client.post("/api/reviews/", {"menu_item_id": str(self.latte.id), "rating": 4, "comment": "Smooth"}, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.json()["user"]["first_name"], "Sara")
        self.write(make_user(), {"rating": 2, "menu_item_id": str(self.latte.id)}, 201)
        self.client.force_authenticate(None)
        listed = self.client.get(f"/api/menu/items/{self.latte.id}/reviews/").json()
        self.assertEqual((listed["count"], listed["average_rating"]), (2, 3.0))
        self.latte.refresh_from_db()
        self.assertEqual((str(self.latte.rating_average), self.latte.rating_count), ("3.00", 2))
        self.assertTrue(Review.objects.get(customer=self.customer).verified_visit)
        # Hiding a review takes it out of the item's rating.
        self.client.force_authenticate(self.owner)
        review = Review.objects.get(rating=2)
        self.client.patch(f"{self.base}{review.id}/moderate/", {"status": "spam"}, format="json")
        self.latte.refresh_from_db()
        self.assertEqual((str(self.latte.rating_average), self.latte.rating_count), ("4.00", 1))

    def test_analytics(self):
        for stars, text in ((5, "Great coffee and great staff"), (4, "Great coffee"), (2, "Slow staff")):
            self.write(make_user(), {"rating": stars, "comment": text}, 201)
        self.client.force_authenticate(self.owner)
        data = self.client.get(f"{self.base}analytics/").json()
        self.assertEqual((data["totalReviews"], data["averageRating"], data["reviewsThisMonth"]), (3, 3.7, 3))
        self.assertEqual(data["topKeywords"][0], {"word": "great", "count": 3})
        self.assertEqual(len(data["monthlyAverages"]), 6)
        self.assertEqual(data["replyRate"], 0)


class ExternalReviewLinkTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.owner, self.tenant = make_tenant()
        self.branch = make_branch(self.tenant)
        self.url = f"/api/tenants/{self.tenant.id}/reviews/external/"

    def test_owner_sets_links_and_everyone_reads_them(self):
        self.client.force_authenticate(self.owner)
        links = [
            {"platform": "google", "url": "https://maps.google.com/?cid=123", "rating": "4.6", "reviewCount": 230},
            {"platform": "balad", "url": "https://balad.ir/p/abc", "branchId": str(self.branch.id)},
            {"platform": "other", "label": "Chilivery", "url": "https://chilivery.com/x"},
        ]
        res = self.client.put(self.url, {"links": links}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual([l["label"] for l in res.json()], ["Google Maps", "Balad", "Chilivery"])
        self.client.force_authenticate(None)
        public = self.client.get(self.url).json()
        self.assertEqual((public[0]["rating"], public[0]["reviewCount"]), (4.6, 230))
        # Replacing the list removes what is left out.
        self.client.force_authenticate(self.owner)
        self.assertEqual(len(self.client.put(self.url, {"links": links[:1]}, format="json").json()), 1)

    def test_links_are_checked_and_only_managers_change_them(self):
        self.client.force_authenticate(self.owner)
        for bad in (
            [{"platform": "myspace", "url": "https://x.com"}],
            [{"platform": "google", "url": "javascript:alert(1)"}],
            [{"platform": "google", "url": "https://x.com", "rating": 7}],
            [{"platform": "other", "url": "https://x.com"}],
            [{"platform": "google", "url": "https://x.com"}] * 13,
        ):
            self.assertEqual(self.client.put(self.url, {"links": bad}, format="json").status_code, 400, bad)
        self.client.force_authenticate(make_user())
        self.assertEqual(self.client.put(self.url, {"links": []}, format="json").status_code, 403)
