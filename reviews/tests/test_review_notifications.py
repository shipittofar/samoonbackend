"""Notifications for reviews: the business hears about new reviews, the
customer hears when the business replies."""
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from access.tests.helpers import create_canonical_assignment, get_role, make_branch, make_membership, make_tenant, make_user
from notifications import catalog
from notifications.models import Notification, NotificationPreference


def types_for(user):
    return list(Notification.objects.filter(recipient=user).order_by("created_at").values_list("type", flat=True))


class ReviewNotificationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.owner, self.tenant = make_tenant(name="Cafe Sara")
        self.branch = make_branch(self.tenant, name="Valiasr")
        self.customer = make_user(first_name="Mina", last_name="Ahmadi")
        self.manager = make_user()
        membership = make_membership(user=self.manager, tenant=self.tenant)
        create_canonical_assignment(membership=membership, role=get_role("manager"), all_locations=True)
        self.cashier = make_user()  # no review permission
        membership = make_membership(user=self.cashier, tenant=self.tenant)
        create_canonical_assignment(membership=membership, role=get_role("cashier"), all_locations=True)
        self.base = f"/api/tenants/{self.tenant.id}/reviews/"

    def write(self, user, body):
        self.client.force_authenticate(user)
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(self.base, body, format="json")
        self.assertIn(res.status_code, (200, 201), res.content)
        return res.json()

    def test_new_review_tells_owner_and_staff_who_see_reviews(self):
        self.write(self.customer, {"rating": 5, "comment": "Lovely coffee", "branchId": str(self.branch.id)})
        self.assertEqual(types_for(self.owner), ["review_created"])
        self.assertEqual(types_for(self.manager), ["review_created"])
        self.assertEqual(types_for(self.cashier), [])  # cashiers do not see reviews
        self.assertEqual(types_for(self.customer), [])  # they wrote it
        n = Notification.objects.get(recipient=self.owner)
        self.assertEqual((n.priority, n.category, n.link_href), ("normal", "review", "/console/reviews"))
        self.assertEqual((n.data["place"], n.data["rating"], n.data["excerpt"]), ("Valiasr", 5, "Lovely coffee"))
        title, message = catalog.render(n.type, n.data, "en")
        self.assertEqual(title, "New review")
        self.assertIn("Mina Ahmadi gave Valiasr 5 stars: Lovely coffee", message)

    def test_low_rating_is_raised_and_long_text_is_cut(self):
        self.write(self.customer, {"rating": 1, "comment": "Cold food. " * 30})
        n = Notification.objects.get(recipient=self.owner)
        self.assertEqual((n.type, n.priority), ("review_low_rating", "high"))
        self.assertLessEqual(len(n.data["excerpt"]), 80)
        self.assertTrue(n.data["excerpt"].endswith("…"))
        self.assertEqual(n.data["place"], "Cafe Sara")  # no branch: the business

    def test_editing_a_review_does_not_notify_again(self):
        self.write(self.customer, {"rating": 3, "comment": "OK"})
        self.write(self.customer, {"rating": 4, "comment": "Better now"})
        self.assertEqual(types_for(self.owner), ["review_created"])

    def test_customer_hears_once_when_the_business_replies(self):
        review_id = self.write(self.customer, {"rating": 4, "comment": "Nice"})["id"]
        self.client.force_authenticate(self.owner)
        url = f"{self.base}{review_id}/reply/"
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url, {"text": "Thank you for coming!"}, format="json")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.patch(url, {"text": "Thank you, see you soon!"}, format="json")
        self.assertEqual(types_for(self.customer), ["review_replied"])
        n = Notification.objects.get(recipient=self.customer)
        self.assertIsNone(n.tenant_id)  # personal: the customer's own bell
        self.assertEqual(n.link_href, f"/{self.tenant.slug}")
        self.assertEqual(n.data["business"], "Cafe Sara")
        # Deleting and replying again is a new reply.
        with self.captureOnCommitCallbacks(execute=True):
            self.client.delete(url)
            self.client.post(url, {"text": "Hello again"}, format="json")
        self.assertEqual(types_for(self.customer), ["review_replied", "review_replied"])

    def test_people_can_turn_review_notifications_off(self):
        NotificationPreference.objects.create(user=self.owner, tenant=self.tenant, category="review", enabled=False)
        NotificationPreference.objects.create(user=self.manager, tenant=self.tenant, category="review", min_priority="high")
        self.write(self.customer, {"rating": 5, "comment": "Great"})
        self.write(make_user(), {"rating": 2, "comment": "Slow"})
        self.assertEqual(types_for(self.owner), [])
        self.assertEqual(types_for(self.manager), ["review_low_rating"])  # only the important one

    def test_catalogue_has_every_language_and_no_email(self):
        for name in ("review_created", "review_low_rating", "review_replied"):
            spec = catalog.TYPES[name]
            self.assertEqual(spec.category, "review")
            self.assertNotIn("email", spec.channels)
            for lang in catalog.LANGUAGES:
                self.assertTrue(spec.title[lang] and spec.message[lang], (name, lang))
        self.assertIn("review", catalog.CATEGORIES)
