"""Rating breakdowns are kept in the cache until a review changes."""
from django.core.cache import cache
from django.test import TestCase

from access.tests.helpers import make_branch, make_tenant, make_user
from reviews import rating_cache
from reviews.models import Review, ReviewStatus


class RatingCacheTests(TestCase):
    def setUp(self):
        cache.clear()
        _, self.tenant = make_tenant()
        self.branch = make_branch(self.tenant)
        self.review = Review.objects.create(tenant=self.tenant, branch=self.branch, customer=make_user(), rating=4)

    def test_second_read_needs_no_query(self):
        self.assertEqual(rating_cache.breakdown(self.tenant.id)["total"], 1)
        rating_cache.breakdown(self.tenant.id, self.branch.id)
        with self.assertNumQueries(0):
            self.assertEqual(rating_cache.breakdown(self.tenant.id)["average"], 4.0)
            self.assertEqual(rating_cache.breakdown(self.tenant.id, self.branch.id)["total"], 1)

    def test_new_moderated_and_deleted_reviews_drop_the_cache(self):
        rating_cache.breakdown(self.tenant.id)
        rating_cache.breakdown(self.tenant.id, self.branch.id)
        with self.captureOnCommitCallbacks(execute=True):
            Review.objects.create(tenant=self.tenant, branch=self.branch, customer=make_user(), rating=2)
        self.assertEqual(rating_cache.breakdown(self.tenant.id)["average"], 3.0)
        self.assertEqual(rating_cache.breakdown(self.tenant.id, self.branch.id)["total"], 2)

        self.review.status = ReviewStatus.HIDDEN
        self.review.save()
        self.assertEqual(rating_cache.breakdown(self.tenant.id)["average"], 2.0)

        Review.objects.filter(rating=2).delete()
        self.assertEqual(rating_cache.breakdown(self.tenant.id)["total"], 0)

    def test_other_businesses_keep_their_cache(self):
        _, other = make_tenant()
        Review.objects.create(tenant=other, customer=make_user(), rating=5)
        rating_cache.breakdown(other.id)
        Review.objects.create(tenant=self.tenant, customer=make_user(), rating=1)
        with self.assertNumQueries(0):
            rating_cache.breakdown(other.id)
