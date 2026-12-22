import json
import time
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from monitoring import alerts, collector, reporter
from monitoring.models import Alert, InstanceMinute, RouteHour, ServerSample
from notifications.models import Notification
from orders.tests.test_console_pending_order_count import make_user

BASE = "/api/superadmin/monitoring/"
GB = 1024 ** 3


class FakeRedis:
    """The few Redis commands monitoring uses."""

    def __init__(self):
        self.data = {}

    def pipeline(self):
        return self

    def execute(self):
        pass

    def set(self, key, value, ex=None):
        self.data[key] = value

    def get(self, key):
        return self.data.get(key)

    def rpush(self, key, value):
        self.data.setdefault(key, []).append(value)

    def info(self, section):
        return {"used_memory": 1024}

    def lrange(self, key, first, last):
        return self.data.get(key, [])[first:last + 1]

    def ltrim(self, key, first, last):
        rows = self.data.get(key, [])
        self.data[key] = rows[first:] if last == -1 else rows[first:last + 1]


class MonitoringCase(TestCase):
    def setUp(self):
        cache.clear()
        self.redis = FakeRedis()
        for target in ("monitoring.reporter.redis_connection", "monitoring.collector.redis_connection"):
            patcher = mock.patch(target, return_value=self.redis)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.now = timezone.now().replace(second=30, microsecond=0)
        self.root = make_user(is_superuser=True, is_staff=True)

    def beat(self, instance, seconds_ago=5, **extra):
        self.redis.set(
            reporter.HEARTBEAT_KEY.format(instance),
            json.dumps({"at": self.now.timestamp() - seconds_ago, "startedAt": self.now.timestamp() - 3600, **extra}),
        )

    def sample(self, minutes_ago=0, **values):
        base = {
            "cpu_percent": 20, "memory_used": 2 * GB, "memory_total": 8 * GB, "disk_used": 10 * GB, "disk_total": 100 * GB,
            "db_connections": 10, "db_max_connections": 100, "queues": {"celery": 0, "heavy": 0}, "workers": ["celery", "heavy"],
        }
        at = self.now.replace(second=0) - timedelta(minutes=minutes_ago)
        return ServerSample.objects.create(at=at, **{**base, **values})

    def check(self, now=None):
        with self.captureOnCommitCallbacks(execute=True):
            return alerts.check_alerts(now or self.now)


class CountersTests(SimpleTestCase):
    def test_counts_errors_slow_requests_and_routes(self):
        c = reporter.Counters()
        c.add(method="GET", route="/a/", status=200, ms=100, now=7200)
        c.add(method="GET", route="/a/", status=503, ms=1500, now=7230)
        c.add(method="POST", route="/b/", status=404, ms=10, now=7290)
        got = c.take()
        self.assertEqual(sorted(got["minutes"]), [[7200, 2, 1, 1, 1600], [7260, 1, 0, 0, 10]])
        self.assertIn([7200, "GET", "/a/", 2, 1, 1600, 1500], got["routes"])
        self.assertIsNone(c.take())


class MiddlewareTests(SimpleTestCase):
    def build(self):
        from monitoring.middleware import request_metrics

        return request_metrics(lambda request: HttpResponse(status=request.answer))

    def test_not_used_outside_the_web_containers(self):
        from django.core.exceptions import MiddlewareNotUsed

        with self.assertRaises(MiddlewareNotUsed):
            self.build()

    @override_settings(MONITOR_INSTANCE="web")
    def test_keeps_the_pattern_not_the_address(self):
        reporter.counters.take()
        view = self.build()
        for path, route in (("/api/x/42/", "api/x/<int:id>/"), ("/nothing/personal-name", None), ("/api/core/ready/", "r")):
            request = RequestFactory().get(path)
            request.answer = 200
            if route:
                request.resolver_match = mock.Mock(route=route)
            view(request)
        routes = {r[2] for r in reporter.counters.take()["routes"]}
        self.assertEqual(routes, {"/api/x/<int:id>/", reporter.UNMATCHED})


class MiddlewareInAsgiTests(TestCase):
    async def test_counts_real_requests_the_way_daphne_serves_them(self):
        from django.test import AsyncClient

        reporter.counters.take()
        with override_settings(MONITOR_INSTANCE="web"):
            client = AsyncClient()
            await client.get("/api/superadmin/stats/")  # 401
            await client.get("/no/such/page/")
            await client.get("/api/core/ready/")
        got = reporter.counters.take()
        self.assertEqual({r[2] for r in got["routes"]}, {"/api/superadmin/stats/", reporter.UNMATCHED})
        self.assertEqual(sum(m[1] for m in got["minutes"]), 2)


class CollectTests(MonitoringCase):
    def test_both_instances_end_up_in_the_database_once(self):
        at = self.now.timestamp() // 60 * 60
        hour = at // 3600 * 3600
        for instance, n in (("web", 3), ("web2", 4), ("web", 2)):
            self.redis.rpush(reporter.COUNTS_KEY, json.dumps({
                "instance": instance, "minutes": [[at, n, 1, 0, n * 100]], "routes": [[hour, "GET", "/a/", n, 1, n * 100, n * 10]],
            }))
        self.assertEqual(collector.store_counts(), 3)
        self.assertEqual(collector.store_counts(), 0)
        self.assertEqual({m.instance: m.requests for m in InstanceMinute.objects.all()}, {"web": 5, "web2": 4})
        row = RouteHour.objects.get()
        self.assertEqual((row.requests, row.errors, row.total_ms, row.max_ms), (9, 3, 900, 40))
        # A later report for the same minute adds up.
        self.redis.rpush(reporter.COUNTS_KEY, json.dumps({
            "instance": "web", "minutes": [[at, 1, 0, 0, 5]], "routes": [[hour, "GET", "/a/", 1, 0, 5, 5]],
        }))
        collector.store_counts()
        self.assertEqual(InstanceMinute.objects.get(instance="web").requests, 6)
        self.assertEqual(RouteHour.objects.get().max_ms, 40)

    def test_reports_stay_in_redis_when_the_database_fails(self):
        self.redis.rpush(reporter.COUNTS_KEY, json.dumps({"instance": "web", "minutes": [[60, 1, 0, 0, 5]], "routes": []}))
        with mock.patch("monitoring.collector._add", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            collector.store_counts()
        self.assertEqual(len(self.redis.data[reporter.COUNTS_KEY]), 1)

    def test_one_unreadable_number_does_not_cost_the_others(self):
        with mock.patch("monitoring.collector.queue_lengths", side_effect=OSError), \
                mock.patch("monitoring.collector.live_queues", side_effect=OSError):
            collector.collect(self.now)
        s = ServerSample.objects.get()
        self.assertEqual((s.queues, s.workers), ({}, None))
        self.assertGreater(s.disk_total, 0)
        self.assertFalse(Alert.objects.exists())  # unknown is not "down"

    def test_reporter_sends_heartbeat_and_counts(self):
        reporter.counters.take()
        reporter.counters.add(method="GET", route="/a/", status=200, ms=5)
        reporter.Reporter("web2").report()
        self.assertLess(time.time() - reporter.heartbeat("web2")["at"], 5)
        self.assertEqual(collector.store_counts(), 1)
        self.assertEqual(InstanceMinute.objects.get().instance, "web2")

    def test_cleanup_keeps_what_the_page_shows(self):
        self.sample()
        self.sample(minutes_ago=9 * 24 * 60)
        self.assertEqual(collector.cleanup(self.now)["samples"], 1)


class AlertTests(MonitoringCase):
    def test_nothing_to_say_when_all_is_well(self):
        self.beat("web")
        self.beat("web2")
        for m in range(10):
            self.sample(m)
        self.assertEqual(self.check(), 0)
        self.assertFalse(Notification.objects.exists())

    def test_instance_down_is_told_once_and_when_it_is_over(self):
        self.beat("web")
        self.beat("web2", seconds_ago=alerts.INSTANCE_SILENT + 20)
        self.check()
        self.check()
        self.assertEqual(list(Notification.objects.values_list("type", flat=True)), ["server_instance_down"])
        self.assertEqual(Alert.objects.get().subject, "web2")
        self.beat("web2")
        self.check()
        self.assertEqual(Notification.objects.filter(type="server_instance_down_over").count(), 1)
        self.assertIsNotNone(Alert.objects.get().closed_at)
        # Straight back: the same problem, no second alarm.
        self.beat("web2", seconds_ago=alerts.INSTANCE_SILENT + 20)
        self.check()
        self.assertEqual(Notification.objects.filter(type="server_instance_down").count(), 1)
        self.assertIsNone(Alert.objects.get().closed_at)

    def test_replacing_an_instance_is_not_an_alarm(self):
        self.beat("web2", seconds_ago=90)
        self.assertEqual(self.check(), 0)

    def test_disk_at_once_cpu_only_when_it_lasts(self):
        self.sample(disk_used=90 * GB, cpu_percent=99)
        self.check()
        self.assertEqual([a.kind for a in Alert.objects.all()], ["disk_full"])
        for m in range(1, 10):
            self.sample(m, cpu_percent=95)
        self.check()
        self.assertTrue(Alert.objects.filter(kind="cpu_high", closed_at=None).exists())

    def test_stopped_worker_and_long_queue(self):
        for m in range(5):
            self.sample(m, workers=["celery"], queues={"celery": 0, "heavy": 250})
        self.check()
        self.assertEqual(
            set(Alert.objects.values_list("kind", "subject")), {("worker_down", "heavy"), ("queue_long", "heavy")},
        )

    def test_many_errors_but_not_a_single_one(self):
        at = self.now.replace(second=0)
        row = InstanceMinute.objects.create(at=at, instance="web", requests=5, errors=3)
        self.assertEqual(self.check(), 0)
        InstanceMinute.objects.filter(pk=row.pk).update(requests=100, errors=12)
        self.assertEqual(self.check(), 1)

    def test_web_notices_that_the_collector_stopped(self):
        alerts.watch_collector()  # never collected: a fresh install
        self.assertFalse(Alert.objects.exists())
        cache.set(collector.COLLECTED_KEY, time.time() - 400, None)
        with mock.patch("monitoring.alerts.close_old_connections"):
            alerts.watch_collector()
            alerts.watch_collector()
        self.assertEqual(Alert.objects.get().kind, "collector_down")
        self.check()  # the collector is back
        self.assertIsNotNone(Alert.objects.get().closed_at)

    def test_every_alert_has_a_text_in_every_language(self):
        from notifications import catalog

        for kind in ("instance_down", "worker_down", "collector_down", "disk_full", "memory_high", "cpu_high",
                     "db_connections_high", "queue_long", "errors_high"):
            for type_ in (f"server_{kind}", f"server_{kind}_over"):
                for language in catalog.LANGUAGES:
                    title, message = catalog.render(type_, {"subject": "web2", "percent": 91.5, "count": 7}, language)
                    self.assertTrue(title and message)
                    self.assertNotIn("{", message)


class ApiTests(MonitoringCase):
    def get(self, path="", user=None, **params):
        client = APIClient()
        client.force_authenticate(user or self.root)
        return client.get(BASE + path, params)

    def test_superusers_only(self):
        for path in ("", "history/", "routes/"):
            self.assertEqual(self.get(path, make_user()).status_code, 403)
            self.assertEqual(APIClient().get(BASE + path).status_code, 401)

    def test_empty_server_is_not_an_error(self):
        data = self.get().data
        self.assertIsNone(data["server"])
        self.assertEqual([i["status"] for i in data["instances"]], ["unknown", "unknown"])
        self.assertIsNone(self.get("history/").data["points"][0]["cpu"])
        self.assertEqual(self.get("routes/").data["results"], [])

    def test_status_now(self):
        self.beat("web", version="abc1234", memory=GB, cpuPercent=12.5, websockets=3)
        self.beat("web2", seconds_ago=600)
        self.sample()
        InstanceMinute.objects.create(at=self.now.replace(second=0), instance="web", requests=10, errors=1, total_ms=500)
        data = self.get().data
        web, web2 = data["instances"]
        self.assertEqual((web["status"], web["version"], web["avgMs10m"], web["errors10m"]), ("up", "abc1234", 50, 1))
        self.assertEqual(web2["status"], "down")
        self.assertEqual(data["queues"][0], {"name": "celery", "waiting": 0, "workerUp": True})

    def test_history_is_per_minute_and_covers_the_range(self):
        InstanceMinute.objects.create(at=self.now - timedelta(minutes=30), instance="web", requests=20, errors=2, total_ms=2000)
        for name, count in (("24h", 144), ("7d", 168)):
            points = self.get("history/", range=name).data["points"]
            self.assertEqual(len(points), count)
            hit = [p for p in points if p["avgMs"]]
            self.assertEqual((len(hit), hit[0]["avgMs"], hit[0]["errors"]), (1, 100, 2))
        self.assertAlmostEqual(hit[0]["requests"]["web"], 20 / 60, places=2)

    def test_routes_by_slow_busy_and_errors(self):
        hour = self.now.replace(minute=0, second=0)
        for route, n, errors, ms in (("/slow/", 2, 0, 4000), ("/busy/", 100, 1, 1000)):
            RouteHour.objects.create(hour=hour, method="GET", route=route, requests=n, errors=errors, total_ms=ms, max_ms=ms)
        first = lambda order: [r["route"] for r in self.get("routes/", order=order).data["results"]]  # noqa: E731
        self.assertEqual(first("slow"), ["/slow/", "/busy/"])
        self.assertEqual(first("busy"), ["/busy/", "/slow/"])
        self.assertEqual(first("errors"), ["/busy/"])
