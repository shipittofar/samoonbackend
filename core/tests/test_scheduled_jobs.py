"""Scheduled jobs: the overlap lock, the top-up expiry job and the beat setup."""
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings

from core.utils.task_lock import PREFIX, single_run

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "jobs"}}


@override_settings(CACHES=LOCMEM)
class SingleRunTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_second_run_skips_while_first_is_busy(self):
        with single_run("job") as first:
            self.assertTrue(first)
            with single_run("job") as second:
                self.assertFalse(second)
        with single_run("job") as again:  # released after the first run
            self.assertTrue(again)

    def test_lock_is_released_when_the_job_fails(self):
        with self.assertRaises(RuntimeError):
            with single_run("job"):
                raise RuntimeError("boom")
        self.assertIsNone(cache.get(PREFIX + "job"))

    def test_does_not_release_a_lock_taken_by_someone_else(self):
        with single_run("job", ttl=60):
            cache.set(PREFIX + "job", "other-run", 60)  # ours expired, another run took it
        self.assertEqual(cache.get(PREFIX + "job"), "other-run")

    def test_runs_without_a_lock_when_the_cache_is_down(self):
        with mock.patch("core.utils.task_lock.cache") as broken:
            broken.add.side_effect = ConnectionError("redis down")
            with single_run("job") as mine:
                self.assertTrue(mine)
        with mock.patch("core.utils.task_lock.cache") as silent:  # django-redis IGNORE_EXCEPTIONS
            silent.add.return_value = None
            silent.get.return_value = None
            with single_run("job") as mine:
                self.assertTrue(mine)


@override_settings(CACHES=LOCMEM)
class ScheduledTaskTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_expire_topups_task_runs_and_skips_when_locked(self):
        from wallet.tasks import expire_stale_topups

        with mock.patch("wallet.topups.expire_stale", return_value=3) as expire:
            self.assertEqual(expire_stale_topups(), {"expired": 3})
            with single_run("wallet-expire-topups"):
                self.assertEqual(expire_stale_topups(), {"skipped": True})
        self.assertEqual(expire.call_count, 1)

    def test_settlement_task_skips_when_locked(self):
        from settlement.tasks import run_settlement

        with mock.patch("settlement.services.run_scheduled", return_value={"released": 0}) as run:
            with single_run("settlement-run"):
                self.assertEqual(run_settlement(), {"skipped": True})
            self.assertEqual(run_settlement(), {"released": 0})
        self.assertEqual(run.call_count, 1)


class BeatScheduleTests(TestCase):
    def test_every_scheduled_task_exists(self):
        from SmartRestaurant.celery import app

        app.loader.import_default_modules()
        for name, entry in settings.CELERY_BEAT_SCHEDULE.items():
            self.assertIn(entry["task"], app.tasks, name)
        self.assertEqual(settings.CELERY_BEAT_SCHEDULE["wallet-expire-topups"]["schedule"], 300.0)

    def test_results_are_not_kept(self):
        self.assertTrue(settings.CELERY_TASK_IGNORE_RESULT)
