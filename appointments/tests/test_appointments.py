"""Salon / clinic appointments: free times, booking with a person or anyone,
changing, the console, providers and the commission when one is done."""
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from access.models import Permission, Role, RolePermission
from access.tests.helpers import create_canonical_assignment, make_membership
from appointments.models import Appointment, AppointmentStatus, BranchAppointmentSettings, Provider, ProviderHours
from appointments.services.automation import close_past, send_reminders
from menu.models import MenuCategory, MenuItem
from notifications.models import Notification
from orders.tests.test_console_websocket import make_branch, make_tenant_with_owner, make_user
from platform_settings.models import PlatformSetting
from reservations.services.slots import branch_zone
from settlement import services as settlement
from settlement.models import AppointmentSettlement
from wallet.models import AccountKind, WalletAccount


class Base(TestCase):
    def setUp(self):
        cache.clear()
        PlatformSetting.objects.update_or_create(
            key=settlement.SETTINGS_KEY,
            defaults={"value": {"commission_percent": "10", "hold_days": 3, "min_payout": {"IRT": "50000"}}},
        )
        self.owner, self.tenant = make_tenant_with_owner()
        # No hours of its own: 12:00-22:00, like table reservations.
        self.branch = make_branch(self.tenant, currency="IRT")
        cat = MenuCategory.objects.create(branch=self.branch, name="Hair")
        self.cut = MenuItem.objects.create(
            branch=self.branch, category=cat, name="Haircut", price=Decimal("300000"),
            item_kind="service", attributes={"duration_minutes": 45},
        )
        self.color = MenuItem.objects.create(
            branch=self.branch, category=cat, name="Colour", price=Decimal("900000"),
            item_kind="service", attributes={"duration_minutes": 90},
        )
        self.drink = MenuItem.objects.create(branch=self.branch, category=cat, name="Tea", price=Decimal("50000"))
        self.sara = Provider.objects.create(branch=self.branch, name="Sara", sort_order=0)
        self.mina = Provider.objects.create(branch=self.branch, name="Mina", sort_order=1)
        self.mina.services.set([self.cut])
        self.zone = branch_zone(self.branch)
        self.day = timezone.now().astimezone(self.zone).date() + timedelta(days=2)
        self.customer = make_user()
        self.api = APIClient()
        self.api.force_authenticate(self.customer)
        self.owner_api = APIClient()
        self.owner_api.force_authenticate(self.owner)
        self.console = f"/api/appointments/console/tenants/{self.tenant.id}/"

    def at(self, hour, minute=0, day=None):
        return datetime.combine(day or self.day, time(hour, minute), tzinfo=self.zone)

    def book(self, at="13:00", service=None, provider=None, api=None, **extra):
        body = {
            "branch_id": str(self.branch.id), "service_id": str((service or self.cut).id),
            "date": self.day.isoformat(), "time": at, "guest_name": "Leila", "guest_phone": "0912", **extra,
        }
        if provider is not None:
            body["provider_id"] = str(provider.id)
        with self.captureOnCommitCallbacks(execute=True):
            return (api or self.api).post("/api/appointments/", body, format="json")

    def make(self, provider, hour, minute=0, *, minutes=45, status=AppointmentStatus.CONFIRMED, customer=None):
        return Appointment.objects.create(
            branch=self.branch, provider=provider, service=self.cut, service_name="Haircut", price=Decimal("300000"),
            currency="IRT", duration_minutes=minutes, starts_at=self.at(hour, minute), customer=customer or make_user(),
            guest_name="X", guest_phone="1", status=status,
        )

    def times(self, service=None, provider=None):
        q = {"branch_id": self.branch.id, "service_id": (service or self.cut).id, "date": self.day.isoformat()}
        if provider is not None:
            q["provider_id"] = provider.id
        res = APIClient().get("/api/appointments/available-times/", q)
        self.assertEqual(res.status_code, 200, res.content)
        return {row["time"]: row["provider_ids"] for row in res.data}


class CatalogAndTimesTests(Base):
    def test_catalog_lists_bookable_services_and_providers(self):
        res = APIClient().get(f"/api/appointments/branches/{self.branch.id}/catalog/")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.data["enabled"])
        self.assertEqual([s["name"] for s in res.data["services"]], ["Colour", "Haircut"])
        self.assertEqual(res.data["services"][1]["duration_minutes"], 45)
        self.assertEqual([p["name"] for p in res.data["providers"]], ["Sara", "Mina"])

    def test_catalog_is_off_without_providers_or_when_switched_off(self):
        Provider.objects.update(is_active=False)
        self.assertFalse(APIClient().get(f"/api/appointments/branches/{self.branch.id}/catalog/").data["enabled"])
        Provider.objects.update(is_active=True)
        BranchAppointmentSettings.objects.create(branch=self.branch, enabled=False)
        self.assertFalse(APIClient().get(f"/api/appointments/branches/{self.branch.id}/catalog/").data["enabled"])

    def test_times_fit_the_service_inside_hours_and_list_who_is_free(self):
        t = self.times()
        self.assertEqual(min(t), "12:00")
        self.assertEqual(max(t), "21:15")  # 45 minutes must end by 22:00
        self.assertEqual(t["12:00"], [str(self.sara.id), str(self.mina.id)])
        # Mina does not colour.
        self.assertEqual(self.times(self.color)["12:00"], [str(self.sara.id)])
        self.assertNotIn("20:45", self.times(self.color))

    def test_busy_provider_is_not_free_and_own_hours_win(self):
        self.make(self.sara, 13)
        t = self.times()
        self.assertEqual(t["13:00"], [str(self.mina.id)])
        self.assertEqual(t["12:30"], [str(self.mina.id)])
        self.assertEqual(len(t["12:15"]), 2)  # ends right as Sara's starts
        self.assertIn(str(self.sara.id), t["13:45"])
        ProviderHours.objects.create(provider=self.mina, day=self.day.weekday(), open_time=time(9), close_time=time(11))
        self.assertEqual(min(self.times(provider=self.mina)), "09:00")
        self.assertEqual(max(self.times(provider=self.mina)), "10:15")

    def test_past_lead_and_far_days_have_no_times(self):
        BranchAppointmentSettings.objects.create(branch=self.branch, max_days_ahead=1)
        self.assertEqual(self.times(), {})


class BookingTests(Base):
    def test_books_with_a_chosen_person_and_tells_the_business(self):
        res = self.book("13:00", provider=self.mina)
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual((res.data["provider_name"], res.data["local_time"], res.data["local_end_time"]), ("Mina", "13:00", "13:45"))
        self.assertEqual((res.data["status"], res.data["price"]), ("confirmed", "300000.00"))
        self.assertTrue(Notification.objects.filter(recipient=self.owner, type="appointment_created").exists())

    def test_anyone_spreads_the_work(self):
        self.make(self.sara, 18)
        res = self.book("13:00")
        self.assertEqual(res.data["provider_name"], "Mina")
        res = self.book("15:00", api=self._other())
        self.assertEqual(res.data["provider_name"], "Sara")

    def _other(self):
        api = APIClient()
        api.force_authenticate(make_user())
        return api

    def test_refuses_taken_or_wrong_times_and_double_booking(self):
        self.make(self.sara, 13)
        self.assertEqual(self.book("13:00", provider=self.sara).status_code, 400)
        self.assertEqual(self.book("13:05").status_code, 400)  # not on the grid
        self.assertEqual(self.book("21:30").status_code, 400)  # does not fit
        self.assertEqual(self.book("13:00", service=self.color, provider=self.mina).status_code, 400)  # not hers
        self.assertEqual(self.book("13:00", service=self.drink).status_code, 400)  # not a service
        self.assertEqual(self.book("14:00").status_code, 201)
        self.assertEqual(self.book("14:15").status_code, 400)  # the customer is already booked then

    def test_waits_for_the_business_when_auto_confirm_is_off(self):
        BranchAppointmentSettings.objects.create(branch=self.branch, auto_confirm=False)
        self.assertEqual(self.book().data["status"], "pending")

    def test_cancel_and_move_own_appointment(self):
        a = self.book("13:00", provider=self.sara).data
        with self.captureOnCommitCallbacks(execute=True):
            res = self.api.post(f"/api/appointments/{a['id']}/reschedule/", {"time": "15:30"}, format="json")
        self.assertEqual((res.status_code, res.data["local_time"], res.data["provider_name"]), (200, "15:30", "Sara"))
        self.assertTrue(Notification.objects.filter(recipient=self.owner, type="appointment_moved_by_customer").exists())
        q = {"branch_id": self.branch.id, "service_id": self.cut.id, "date": self.day.isoformat(), "provider_id": self.sara.id}
        self.assertNotIn("15:30", [r["time"] for r in APIClient().get("/api/appointments/available-times/", q).data])
        self.assertIn("15:30", [r["time"] for r in APIClient().get("/api/appointments/available-times/", {**q, "exclude_id": a["id"]}).data])
        self.make(self.sara, 17)
        self.assertEqual(self.api.post(f"/api/appointments/{a['id']}/reschedule/", {"time": "17:00"}, format="json").status_code, 400)
        self.assertEqual(self._other().post(f"/api/appointments/{a['id']}/cancel/").status_code, 404)
        with self.captureOnCommitCallbacks(execute=True):
            res = self.api.post(f"/api/appointments/{a['id']}/cancel/")
        self.assertEqual(res.data["status"], "cancelled")
        self.assertEqual(self.api.post(f"/api/appointments/{a['id']}/reschedule/", {"time": "16:00"}, format="json").status_code, 400)
        mine = self.api.get("/api/appointments/")
        self.assertEqual(mine.data["count"], 1)

    def test_needs_sign_in(self):
        self.assertEqual(self.book(api=APIClient()).status_code, 401)


class ConsoleTests(Base):
    def test_lists_a_day_with_counts_and_filters(self):
        self.make(self.sara, 13)
        self.make(self.mina, 14, status=AppointmentStatus.PENDING)
        Appointment.objects.create(
            branch=self.branch, provider=self.sara, service_name="Haircut", price=1, currency="IRT", duration_minutes=30,
            starts_at=self.at(13, day=self.day + timedelta(days=1)), guest_name="Y", guest_phone="2",
        )
        res = self.owner_api.get(self.console, {"date": self.day.isoformat()})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual([r["local_time"] for r in res.data["results"]], ["13:00", "14:00"])
        self.assertEqual(res.data["counts"], {"confirmed": 1, "pending": 1})
        res = self.owner_api.get(self.console, {"date": self.day.isoformat(), "provider_id": self.mina.id})
        self.assertEqual(len(res.data["results"]), 1)
        self.assertEqual(self._stranger().get(self.console).status_code, 403)

    def _stranger(self):
        api = APIClient()
        api.force_authenticate(make_user())
        return api

    def test_done_charges_commission_once_from_the_business_wallet(self):
        a = self.make(self.sara, 13)
        url = f"/api/appointments/{a.id}/status/"
        self.assertEqual(self._stranger().patch(url, {"status": "arrived"}, format="json").status_code, 403)
        self.assertEqual(self.owner_api.patch(url, {"status": "arrived"}, format="json").status_code, 200)
        with self.captureOnCommitCallbacks(execute=True):
            res = self.owner_api.patch(url, {"status": "completed"}, format="json")
        self.assertEqual(res.data["status"], "completed")
        s = AppointmentSettlement.objects.get(appointment=a)
        self.assertEqual((s.gross, s.commission, s.net), (Decimal("300000"), Decimal("30000"), Decimal("270000")))
        business = WalletAccount.objects.get(tenant=self.tenant, kind=AccountKind.BUSINESS, currency="IRT")
        self.assertEqual(business.balance, Decimal("-30000"))
        revenue = WalletAccount.objects.get(kind=AccountKind.SYSTEM_REVENUE, currency="IRT")
        self.assertEqual(revenue.balance, Decimal("30000"))
        self.assertEqual(self.owner_api.patch(url, {"status": "cancelled"}, format="json").status_code, 400)

    def test_pending_needs_confirming_before_arrival(self):
        a = self.make(self.sara, 13, status=AppointmentStatus.PENDING)
        url = f"/api/appointments/{a.id}/status/"
        self.assertEqual(self.owner_api.patch(url, {"status": "completed"}, format="json").status_code, 400)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.owner_api.patch(url, {"status": "confirmed"}, format="json").status_code, 200)
        self.assertTrue(Notification.objects.filter(recipient=a.customer, type="appointment_confirmed").exists())


class OwnDayTests(Base):
    """A provider linked to a staff account who may not manage reservations
    sees only their own appointments; owners and managers see everyone's."""

    def setUp(self):
        super().setUp()
        role, _ = Role.objects.get_or_create(slug="support", defaults={"name": "Support"})
        RolePermission.objects.filter(role=role).delete()
        view, _ = Permission.objects.get_or_create(
            slug="reservations.view", defaults={"resource": "reservations", "action": "view"}
        )
        RolePermission.objects.create(role=role, permission=view)
        self.stylist = make_user()
        create_canonical_assignment(
            membership=make_membership(user=self.stylist, tenant=self.tenant), role=role, all_locations=True,
        )
        self.stylist_api = APIClient()
        self.stylist_api.force_authenticate(self.stylist)
        self.sara.staff_user = self.stylist
        self.sara.save(update_fields=["staff_user"])

    def test_linked_staff_see_only_their_own(self):
        own = self.make(self.sara, 13)
        other = self.make(self.mina, 14, status=AppointmentStatus.PENDING)
        res = self.stylist_api.get(self.console, {"date": self.day.isoformat()})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual([r["id"] for r in res.data["results"]], [str(own.id)])
        self.assertEqual(res.data["counts"], {"confirmed": 1})
        self.assertEqual((res.data["own_only"], res.data["my_provider_ids"]), (True, [str(self.sara.id)]))
        self.assertEqual(self.stylist_api.get(f"{self.console}{own.id}/").status_code, 200)
        self.assertEqual(self.stylist_api.get(f"{self.console}{other.id}/").status_code, 404)
        # Not linked: as before, everyone's.
        Provider.objects.filter(id=self.sara.id).update(staff_user=None)
        res = self.stylist_api.get(self.console, {"date": self.day.isoformat()})
        self.assertEqual((len(res.data["results"]), res.data["own_only"]), (2, False))

    def test_managers_see_all_and_can_ask_for_their_own(self):
        self.make(self.sara, 13)
        mine = self.make(self.mina, 14)
        Provider.objects.filter(id=self.mina.id).update(staff_user=self.owner)
        res = self.owner_api.get(self.console, {"date": self.day.isoformat()})
        self.assertEqual((len(res.data["results"]), res.data["own_only"]), (2, False))
        self.assertEqual(res.data["my_provider_ids"], [str(self.mina.id)])
        res = self.owner_api.get(self.console, {"date": self.day.isoformat(), "mine": "true"})
        self.assertEqual([r["id"] for r in res.data["results"]], [str(mine.id)])

    def test_link_needs_someone_on_staff(self):
        url = f"{self.console}branches/{self.branch.id}/providers/{self.mina.id}/"
        stranger = make_user()
        self.assertEqual(self.owner_api.patch(url, {"staff_user_id": str(stranger.id)}, format="json").status_code, 400)
        res = self.owner_api.patch(url, {"staff_user_id": str(self.stylist.id)}, format="json")
        self.assertEqual((res.status_code, str(res.data["staff_user_id"])), (200, str(self.stylist.id)))
        res = self.owner_api.patch(url, {"staff_user_id": None}, format="json")
        self.assertEqual((res.status_code, res.data["staff_user_id"]), (200, None))


class SetupTests(Base):
    def url(self, rest=""):
        return f"{self.console}branches/{self.branch.id}/{rest}"

    def test_add_change_and_remove_providers(self):
        res = self.owner_api.post(self.url("providers/"), {
            "name": "Neda", "title": "Colourist", "service_ids": [str(self.color.id)],
            "hours": [{"day": 0, "open_time": "10:00", "close_time": "18:00"}, {"day": 4, "is_closed": True}],
        }, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.data["service_ids"], [str(self.color.id)])
        self.assertEqual(res.data["hours"][0]["open_time"], "10:00")
        pid = res.data["id"]
        self.assertEqual(self.owner_api.post(self.url("providers/"), {"name": "Z", "service_ids": [str(self.drink.id)]}, format="json").status_code, 400)
        self.assertEqual(self.owner_api.post(self.url("providers/"), {"name": "Z", "hours": [{"day": 1}]}, format="json").status_code, 400)
        res = self.owner_api.patch(self.url(f"providers/{pid}/"), {"title": "Senior", "service_ids": []}, format="json")
        self.assertEqual((res.data["title"], res.data["service_ids"], len(res.data["hours"])), ("Senior", [], 2))
        self.assertEqual(len(self.owner_api.get(self.url("providers/")).data), 3)
        self.assertTrue(self.owner_api.delete(self.url(f"providers/{pid}/")).data["deleted"])
        self.make(self.sara, 13)
        res = self.owner_api.delete(self.url(f"providers/{self.sara.id}/"))
        self.assertEqual((res.data["deleted"], res.data["provider"]["is_active"]), (False, False))

    def test_settings_and_who_may_change_them(self):
        self.assertTrue(self.owner_api.get(self.url("settings/")).data["auto_confirm"])
        res = self.owner_api.put(self.url("settings/"), {"auto_confirm": False, "slot_minutes": 30}, format="json")
        self.assertEqual((res.status_code, res.data["auto_confirm"], res.data["slot_minutes"]), (200, False, 30))
        self.assertEqual(self.owner_api.put(self.url("settings/"), {"slot_minutes": 2}, format="json").status_code, 400)
        stranger = APIClient()
        stranger.force_authenticate(make_user())
        self.assertEqual(stranger.put(self.url("settings/"), {"enabled": False}, format="json").status_code, 403)
        self.assertEqual(stranger.post(self.url("providers/"), {"name": "X"}, format="json").status_code, 403)


class AutomationTests(Base):
    def test_reminds_once_and_closes_past(self):
        soon = Appointment.objects.create(
            branch=self.branch, provider=self.sara, service_name="Haircut", price=1, currency="IRT", duration_minutes=30,
            starts_at=timezone.now() + timedelta(minutes=40), customer=self.customer, guest_name="Y", guest_phone="2",
            status=AppointmentStatus.CONFIRMED,
        )
        Appointment.objects.filter(id=soon.id).update(created_at=timezone.now() - timedelta(days=1))
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(send_reminders(), {"sent": 1, "skipped": 0})
        self.assertEqual(send_reminders(), {"sent": 0, "skipped": 0})
        self.assertTrue(Notification.objects.filter(recipient=self.customer, type="appointment_reminder").exists())
        soon.refresh_from_db()
        self.assertIsNotNone(soon.reminder_sent_at)

        def past(status, minutes_ago):
            return Appointment.objects.create(
                branch=self.branch, provider=self.mina, service_name="Haircut", price=Decimal("100000"), currency="IRT",
                duration_minutes=30, starts_at=timezone.now() - timedelta(minutes=minutes_ago), guest_name="Y",
                guest_phone="2", status=status,
            )
        missed = past(AppointmentStatus.CONFIRMED, 120)
        waiting = past(AppointmentStatus.PENDING, 120)
        there = past(AppointmentStatus.ARRIVED, 120)
        recent = past(AppointmentStatus.CONFIRMED, 10)
        close_past()
        for row, status in ((missed, "no_show"), (waiting, "cancelled"), (there, "completed"), (recent, "confirmed")):
            row.refresh_from_db()
            self.assertEqual(row.status, status, row.guest_name)
        self.assertTrue(AppointmentSettlement.objects.filter(appointment=there).exists())
