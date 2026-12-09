"""Day-route alerts: the route copy, time to go, order ready on the route and
running late — the product owner's four rules of 2026-12-09."""
from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from appointments.models import Appointment, AppointmentStatus, Provider
from day_route.models import DayRoute, DayRouteBooking, DayRouteStop
from day_route.services import send_route_alerts
from day_route.tasks import send_route_alerts as send_task
from notifications import events
from notifications.models import Notification, NotificationPreference
from orders.models import OrderStatus
from orders.tests.test_console_websocket import (
    make_branch,
    make_order,
    make_reservation,
    make_tenant_with_owner,
    make_user,
)
from reservations.models import ReservationStatus

TZ = "Asia/Tehran"
ZONE = ZoneInfo(TZ)
URL = "/api/day-route/"


def api(user=None):
    c = APIClient()
    if user is not None:
        c.force_authenticate(user)
    return c


def today():
    return timezone.now().astimezone(ZONE).date()


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant, name="Café Rose")
        self.customer = make_user()
        self.me = api(self.customer)
        # A fixed "now" for the minute task: 10:00 in Tehran today.
        self.day = today()
        self.ten = datetime.combine(self.day, time(10, 0), tzinfo=ZONE)

    def route(self, *, lead=10, planned_from=None, user=None):
        return DayRoute.objects.create(
            user=user or self.customer, day=self.day, tz=TZ, lead_minutes=lead,
            planned_from=planned_from or self.ten - timedelta(hours=1),
            expires_at=datetime.combine(self.day + timedelta(days=1), time(0), tzinfo=ZONE),
        )

    def stop(self, route, position, *, leave, arrive=None, travel=15, task="t1", place="Café Rose"):
        return DayRouteStop.objects.create(
            route=route, position=position, task_id=task, place=place, branch=self.branch,
            leave_at=leave, arrive_at=arrive or leave + timedelta(minutes=travel), travel_min=travel,
        )

    def alerts(self, type_=None):
        qs = Notification.objects.filter(recipient=self.customer)
        return qs.filter(type=type_) if type_ else qs

    def run_at(self, now):
        with self.captureOnCommitCallbacks(execute=True):
            return send_route_alerts(now)


class RouteCopyTests(Base):
    def body(self, **extra):
        mine = make_order(self.branch, customer=self.customer)
        theirs = make_order(self.branch, customer=make_user())
        body = {
            "day": self.day.isoformat(), "tz": TZ, "lead_minutes": 15,
            "stops": [
                {"task_id": "a-1", "place": "Café Rose", "branch_id": str(self.branch.id),
                 "arrive_min": 615, "leave_min": 600, "travel_min": 15,
                 "bookings": [{"kind": "order", "id": str(mine.id)}, {"kind": "order", "id": str(theirs.id)}]},
                {"task_id": "b_2", "place": "Bakery", "arrive_min": 700, "leave_min": 680, "travel_min": 20},
            ],
        }
        body.update(extra)
        return body, mine

    def test_saved_with_times_in_the_customers_zone_and_only_own_bookings(self):
        body, mine = self.body()
        res = self.me.put(URL, body, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.data["lead_minutes"], res.data["stops"]), (15, 2))
        route = DayRoute.objects.get(user=self.customer)
        first, second = route.stops.all()
        self.assertEqual(first.leave_at, datetime.combine(self.day, time(10, 0), tzinfo=ZONE))
        self.assertEqual(first.arrive_at, datetime.combine(self.day, time(10, 15), tzinfo=ZONE))
        self.assertEqual((first.branch_id, second.branch_id, second.position), (self.branch.id, None, 1))
        self.assertEqual(list(first.bookings.values_list("object_id", flat=True)), [mine.id])
        self.assertEqual(route.expires_at, datetime.combine(self.day + timedelta(days=1), time(0), tzinfo=ZONE))

    def test_resync_keeps_sent_alerts_and_drops_done_stops(self):
        body, _ = self.body()
        self.me.put(URL, body, format="json")
        DayRouteStop.objects.filter(task_id="b_2").update(go_sent_for=self.ten)
        body["stops"] = body["stops"][1:]
        self.assertEqual(self.me.put(URL, body, format="json").status_code, 200)
        only = DayRouteStop.objects.get(route__user=self.customer)
        self.assertEqual((only.task_id, only.position, only.go_sent_for), ("b_2", 0, self.ten))
        self.assertEqual(DayRouteBooking.objects.count(), 0)

    def test_end_route_deletes_it_and_signed_out_cannot_save(self):
        body, _ = self.body()
        self.me.put(URL, body, format="json")
        self.assertEqual(self.me.delete(URL).status_code, 204)
        self.assertFalse(DayRoute.objects.exists())
        self.assertIn(api().put(URL, body, format="json").status_code, (401, 403))

    def test_rejects_bad_zone_lead_day_and_repeated_stops(self):
        body, _ = self.body()
        for bad in (
            {"tz": "Mars/Base"},
            {"lead_minutes": 7},
            {"day": (self.day - timedelta(days=3)).isoformat()},
            {"stops": [body["stops"][1], body["stops"][1]]},
            {"stops": [{**body["stops"][1], "task_id": "../x"}]},
        ):
            res = self.me.put(URL, {**body, **bad}, format="json")
            self.assertEqual(res.status_code, 400, bad)
        self.assertFalse(DayRoute.objects.exists())


class TimeToGoTests(Base):
    def test_sent_once_lead_minutes_before_leaving(self):
        route = self.route(lead=10)
        self.stop(route, 1, leave=self.ten + timedelta(minutes=10))
        self.run_at(self.ten - timedelta(minutes=1))
        self.assertFalse(self.alerts().exists())
        self.assertEqual(self.run_at(self.ten)["go"], 1)
        self.run_at(self.ten + timedelta(minutes=1))
        n = self.alerts("route_time_to_go").get()
        self.assertEqual(n.link_href, "/plan?stop=t1")
        self.assertEqual((n.data["leave"], n.data["arrive"], n.data["place"]), ("10:10", "10:25", "Café Rose"))
        self.assertEqual(n.category, "route")

    def test_not_sent_long_after_the_leave_time(self):
        route = self.route(lead=10)
        self.stop(route, 0, leave=self.ten + timedelta(minutes=5))
        self.stop(route, 1, task="t2", leave=self.ten - timedelta(minutes=6))
        self.run_at(self.ten)
        self.assertEqual(list(self.alerts().values_list("data__task_id", flat=True)), ["t1"])

    def test_skipped_when_the_reminder_came_before_the_plan(self):
        route = self.route(lead=15, planned_from=self.ten)
        self.stop(route, 0, leave=self.ten + timedelta(minutes=5))
        self.run_at(self.ten + timedelta(minutes=1))
        self.assertFalse(self.alerts().exists())

    def test_sent_again_only_when_the_leave_time_moved_a_lot(self):
        stop = self.stop(self.route(lead=5), 1, leave=self.ten)
        self.run_at(self.ten)
        DayRouteStop.objects.filter(pk=stop.pk).update(leave_at=self.ten + timedelta(minutes=10))
        self.run_at(self.ten + timedelta(minutes=6))
        self.assertEqual(self.alerts("route_time_to_go").count(), 1)
        DayRouteStop.objects.filter(pk=stop.pk).update(leave_at=self.ten + timedelta(minutes=40))
        self.run_at(self.ten + timedelta(minutes=36))
        self.assertEqual(self.alerts("route_time_to_go").count(), 2)

    def test_muted_route_alerts_are_not_shown(self):
        NotificationPreference.objects.create(user=self.customer, tenant=None, category="route", enabled=False)
        self.stop(self.route(), 1, leave=self.ten)
        self.run_at(self.ten)
        self.assertFalse(self.alerts().exists())


class OrderReadyTests(Base):
    def ready(self, order):
        order.status = OrderStatus.READY
        order.save(update_fields=["status"])
        with self.captureOnCommitCallbacks(execute=True):
            events.order_status_changed(order, actor=self.owner)

    def on_route(self, order, task="t9"):
        stop = self.stop(self.route(), 2, task=task, leave=self.ten + timedelta(hours=2))
        DayRouteBooking.objects.create(stop=stop, kind="order", object_id=order.id)

    def test_one_route_alert_instead_of_the_usual_update(self):
        order = make_order(self.branch, customer=self.customer)
        self.on_route(order)
        self.ready(order)
        self.assertEqual(list(self.alerts().values_list("type", flat=True)), ["route_order_ready"])
        n = self.alerts().get()
        self.assertEqual(n.link_href, "/plan?stop=t9")
        self.assertEqual(n.data["order_number"], order.order_number)

    def test_usual_update_when_not_on_the_route_or_route_alerts_off(self):
        order = make_order(self.branch, customer=self.customer)
        self.ready(order)
        self.assertEqual(list(self.alerts().values_list("type", flat=True)), ["order_status_changed"])
        self.alerts().delete()
        self.on_route(order)
        NotificationPreference.objects.create(user=self.customer, tenant=None, category="route", enabled=False)
        self.ready(order)
        self.assertEqual(list(self.alerts().values_list("type", flat=True)), ["order_status_changed"])

    def test_other_statuses_and_ended_routes_use_the_usual_update(self):
        order = make_order(self.branch, customer=self.customer)
        self.on_route(order)
        order.status = OrderStatus.PREPARING
        with self.captureOnCommitCallbacks(execute=True):
            events.order_status_changed(order, actor=self.owner)
        DayRoute.objects.all().delete()
        self.ready(order)
        self.assertEqual(self.alerts("order_status_changed").count(), 2)
        self.assertFalse(self.alerts("route_order_ready").exists())


class RunningLateTests(Base):
    def table(self, at, status=ReservationStatus.CONFIRMED, customer=None):
        return make_reservation(self.branch, customer=customer or self.customer, reserved_at=at, status=status)

    def booked_stop(self, row, kind="reservation", position=1, travel=20):
        route = DayRoute.objects.filter(user=self.customer).first() or self.route()
        if position:
            self.stop(route, 0, task="before", leave=self.ten - timedelta(hours=1))
        stop = self.stop(route, position, task="booked", leave=self.ten, travel=travel)
        DayRouteBooking.objects.create(stop=stop, kind=kind, object_id=row.id)
        return stop

    def test_ten_minutes_after_the_latest_leave_time_once(self):
        at = self.ten + timedelta(minutes=30)
        self.booked_stop(self.table(at), travel=20)  # leave by 10:10, late from 10:20
        self.run_at(self.ten + timedelta(minutes=19))
        self.assertFalse(self.alerts("route_late_table").exists())
        self.assertEqual(self.run_at(self.ten + timedelta(minutes=20))["late"], 1)
        self.run_at(self.ten + timedelta(minutes=25))
        n = self.alerts("route_late_table").get()
        self.assertEqual(n.link_href, "/plan?move=booked")
        self.assertEqual((n.data["time"], n.data["branch"]), ("10:30", "Café Rose"))

    def test_sent_again_when_the_table_was_moved(self):
        table = self.table(self.ten + timedelta(minutes=30))
        self.booked_stop(table)
        self.run_at(self.ten + timedelta(minutes=20))
        table.reserved_at = self.ten + timedelta(minutes=60)
        table.save()
        self.run_at(self.ten + timedelta(minutes=50))
        self.assertEqual(self.alerts("route_late_table").count(), 2)

    def test_not_for_the_next_stop_cancelled_bookings_or_after_the_time(self):
        self.booked_stop(self.table(self.ten + timedelta(minutes=30)), position=0)
        self.run_at(self.ten + timedelta(minutes=25))
        self.assertFalse(self.alerts("route_late_table").exists())
        DayRoute.objects.all().delete()
        self.booked_stop(self.table(self.ten + timedelta(minutes=30), status=ReservationStatus.CANCELLED))
        self.run_at(self.ten + timedelta(minutes=25))
        self.assertFalse(self.alerts("route_late_table").exists())
        DayRoute.objects.all().delete()
        self.booked_stop(self.table(self.ten + timedelta(minutes=30)))
        self.run_at(self.ten + timedelta(minutes=31))
        self.assertFalse(self.alerts("route_late_table").exists())

    def test_appointments_say_the_service(self):
        provider = Provider.objects.create(branch=self.branch, name="Sara")
        row = Appointment.objects.create(
            branch=self.branch, provider=provider, service_name="Haircut", price=Decimal("1"), currency="IRT",
            duration_minutes=45, starts_at=self.ten + timedelta(minutes=30), customer=self.customer,
            guest_name="L", guest_phone="1", status=AppointmentStatus.CONFIRMED,
        )
        self.booked_stop(row, kind="appointment", travel=20)
        self.run_at(self.ten + timedelta(minutes=30))
        self.assertFalse(self.alerts("route_late_appointment").exists())  # at the booked time: too late to ask
        self.run_at(self.ten + timedelta(minutes=29))
        n = self.alerts("route_late_appointment").get()
        self.assertEqual((n.data["service"], n.link_href), ("Haircut", "/plan?move=booked"))


class CleanupTests(Base):
    def test_routes_past_their_day_are_deleted_and_the_task_runs(self):
        self.route()
        other = make_user()
        old = self.route(user=other)
        old.expires_at = timezone.now() - timedelta(minutes=1)
        old.save()
        result = send_task.apply().get()
        self.assertEqual(result["removed"] >= 1, True)
        self.assertEqual(list(DayRoute.objects.values_list("user_id", flat=True)), [self.customer.id])
