"""A business's own loyalty club: earning on the server, tiers, rewards and
codes used at the counter, expiry, and who may do what."""
from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from loyalty.models import LoyaltyAccount, LoyaltyProgram, LoyaltyReward, LoyaltyTransaction, Redemption
from loyalty.services import expire_idle, on_appointment_done, on_order_done, on_order_refunded
from notifications.models import Notification
from orders.models import OrderStatus, OrderType, PaymentMethod
from orders.services.orders_bll import OrdersBusinessLogicLayer
from orders.tests.test_console_websocket import make_branch, make_order, make_tenant_with_owner, make_user
from menu.models import MenuCategory, MenuItem


def api(user=None):
    c = APIClient()
    if user is not None:
        c.force_authenticate(user)
    return c


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant, currency="IRT", ordering_enabled=True, cash_payment_enabled=True)
        self.program = LoyaltyProgram.objects.create(tenant=self.tenant, enabled=True, spend_per_point={"IRT": "10000"})
        self.customer = make_user()
        self.me = api(self.customer)
        self.console = f"/api/loyalty/console/tenants/{self.tenant.id}/"
        self.mine = f"/api/loyalty/tenants/{self.tenant.id}/"

    def earn(self, total, user=None):
        order = make_order(self.branch, customer=user or self.customer, total=Decimal(total), currency="IRT",
                           status=OrderStatus.COMPLETED)
        with self.captureOnCommitCallbacks(execute=True):
            on_order_done(order)
        return order

    def account(self, user=None):
        return LoyaltyAccount.objects.get(tenant=self.tenant, user=user or self.customer)


class EarningTests(Base):
    def test_points_by_spend_once_per_order_and_told(self):
        order = self.earn("255000")
        on_order_done(order)
        a = self.account()
        self.assertEqual((a.points, a.lifetime_points), (25, 25))
        self.assertTrue(Notification.objects.filter(recipient=self.customer, type="loyalty_points_earned").exists())

    def test_nothing_when_off_without_rate_or_without_customer(self):
        self.program.enabled = False
        self.program.save()
        self.earn("500000")
        self.program.enabled = True
        self.program.spend_per_point = {"IRT": "0"}
        self.program.save()
        self.earn("500000")
        self.assertFalse(LoyaltyAccount.objects.filter(user=self.customer, points__gt=0).exists())
        self.program.spend_per_point = {"IRT": "10000"}
        self.program.save()
        on_order_done(make_order(self.branch, customer=None, total=Decimal("500000"), currency="IRT"))
        self.assertEqual(LoyaltyTransaction.objects.count(), 0)

    def test_earned_through_real_order_flow_and_appointments(self):
        cat = MenuCategory.objects.create(branch=self.branch, name="Coffee")
        item = MenuItem.objects.create(branch=self.branch, category=cat, name="Espresso", price=Decimal("120000"))
        bll = OrdersBusinessLogicLayer()
        order = bll.create_order(customer=self.customer, validated_data={
            "branch_id": self.branch.id, "order_type": OrderType.PICKUP, "payment_method": PaymentMethod.CASH,
            "items": [{"menu_item_id": item.id, "quantity": 1}],
        })
        for status in (OrderStatus.CONFIRMED, OrderStatus.PREPARING, OrderStatus.READY, OrderStatus.PICKED_UP):
            bll.update_order_status(user=self.owner, public_id=order.id, new_status=status)
        self.assertEqual(self.account().points, 12)

        from appointments.models import Appointment, Provider

        provider = Provider.objects.create(branch=self.branch, name="Sara")
        appt = Appointment.objects.create(
            branch=self.branch, provider=provider, service_name="Haircut", price=Decimal("300000"), currency="IRT",
            duration_minutes=30, starts_at=timezone.now(), customer=self.customer, guest_name="X", guest_phone="1",
        )
        on_appointment_done(appt)
        self.assertEqual(self.account().points, 42)

    def test_refund_takes_points_back_but_never_below_zero(self):
        order = self.earn("300000")
        a = self.account()
        a.points = 10  # 20 already spent
        a.save()
        on_order_refunded(order)
        on_order_refunded(order)
        a.refresh_from_db()
        self.assertEqual((a.points, a.lifetime_points), (0, 0))

    def test_client_cannot_earn(self):
        self.assertEqual(self.me.post("/api/loyalty/earn/", {"orderId": "x", "amount": 1000}, format="json").status_code, 404)


class CustomerTests(Base):
    def setUp(self):
        super().setUp()
        self.coffee = LoyaltyReward.objects.create(tenant=self.tenant, name="Free coffee", points_cost=20)
        self.vip = LoyaltyReward.objects.create(tenant=self.tenant, name="VIP", points_cost=10, minimum_tier="silver")
        LoyaltyReward.objects.create(tenant=self.tenant, name="Old", points_cost=1, expires_at=timezone.now() - timedelta(days=1))
        LoyaltyReward.objects.create(tenant=self.tenant, name="Off", points_cost=1, active=False)

    def test_summary_tier_progress_and_open_rewards(self):
        self.earn("300000")
        res = self.me.get(self.mine)
        self.assertEqual(res.status_code, 200)
        self.assertEqual((res.data["points"], res.data["tier"], res.data["next_tier"], res.data["points_to_next"]), (30, "bronze", "silver", 970))
        self.assertEqual([r["name"] for r in res.data["rewards"]], ["VIP", "Free coffee"])
        self.assertEqual(self.me.get("/api/loyalty/mine/").data[0]["points"], 30)
        # Guests see the rules and rewards (the business page invites them), never points or codes.
        guest = api().get(self.mine)
        self.assertEqual(guest.status_code, 200)
        self.assertEqual((guest.data["enabled"], guest.data["points"], guest.data["account"], guest.data["codes"]), (True, 0, None, []))
        self.assertEqual(len(guest.data["rewards"]), 2)
        self.assertEqual(api().get("/api/loyalty/mine/").status_code, 401)

    def test_points_earned_since_a_time(self):
        start = timezone.now()
        earlier = self.earn("500000")
        LoyaltyTransaction.objects.filter(order=earlier).update(created_at=start - timedelta(hours=5))
        refunded = self.earn("200000")
        self.earn("300000")
        on_order_refunded(refunded)
        res = self.me.get("/api/loyalty/mine/", {"since": (start - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")})
        self.assertEqual((res.data[0]["points"], res.data[0]["earned_since"]), (80, 30))
        self.assertNotIn("earned_since", self.me.get("/api/loyalty/mine/").data[0])
        # Too far back, in the future or not a time: ignored.
        for bad in ((start - timedelta(days=3)).isoformat(), (start + timedelta(hours=1)).isoformat(), "2026-13-45T10:00:00", "soon"):
            self.assertNotIn("earned_since", self.me.get("/api/loyalty/mine/", {"since": bad}).data[0])

    def test_redeem_gives_a_code_and_unused_code_can_come_back(self):
        self.earn("300000")
        url = f"{self.mine}rewards/{self.coffee.id}/redeem/"
        res = self.me.post(url)
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(len(res.data["code"]), 6)
        self.assertEqual(self.account().points, 10)
        self.assertEqual(self.me.post(url).data["error"]["code"], "not_enough_points")
        self.assertEqual(self.me.post(f"{self.mine}rewards/{self.vip.id}/redeem/").data["error"]["code"], "reward_tier_too_low")
        self.assertEqual(api(make_user()).post(f"/api/loyalty/redemptions/{res.data['id']}/give-back/").status_code, 404)
        back = self.me.post(f"/api/loyalty/redemptions/{res.data['id']}/give-back/")
        self.assertEqual(back.data["status"], "returned")
        self.assertEqual(self.account().points, 30)
        self.assertEqual(self.me.post(f"/api/loyalty/redemptions/{res.data['id']}/give-back/").status_code, 400)
        history = self.me.get(f"{self.mine}transactions/").data["results"]
        self.assertEqual([h["type"] for h in history], ["return", "redeem", "earn"])

    def test_off_club_refuses_redeeming(self):
        self.earn("300000")
        self.program.enabled = False
        self.program.save()
        self.assertEqual(self.me.post(f"{self.mine}rewards/{self.coffee.id}/redeem/").data["error"]["code"], "loyalty_disabled")


class ConsoleTests(Base):
    def test_owner_sets_rules_and_rewards_strangers_cannot(self):
        owner = api(self.owner)
        res = owner.put(f"{self.console}program/", {"spend_per_point": {"IRT": "5000"}, "silver_at": 500, "expiry_months": 6}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.data["rates"]["IRT"], res.data["silver_at"], res.data["expiry_months"]), ("5000", 500, 6))
        self.assertEqual(owner.put(f"{self.console}program/", {"silver_at": 9000}, format="json").status_code, 400)
        r = owner.post(f"{self.console}rewards/", {"name": "Free cake", "points_cost": 50, "minimum_tier": "gold"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertFalse(owner.delete(f"{self.console}rewards/{r.data['id']}/").data["active"])
        stranger = api(make_user())
        self.assertEqual(stranger.get(f"{self.console}program/").status_code, 403)
        self.assertEqual(stranger.post(f"{self.console}rewards/", {"name": "x", "points_cost": 1}, format="json").status_code, 403)

    def test_staff_find_and_use_a_code_once(self):
        self.earn("300000")
        reward = LoyaltyReward.objects.create(tenant=self.tenant, name="Free coffee", points_cost=20)
        code = self.me.post(f"{self.mine}rewards/{reward.id}/redeem/").data
        owner = api(self.owner)
        found = owner.post(f"{self.console}codes/lookup/", {"code": code["code"].lower()}, format="json")
        self.assertEqual((found.status_code, found.data["reward_name"], found.data["status"]), (200, "Free coffee", "issued"))
        used = owner.post(f"{self.console}codes/{code['id']}/use/", {"branch_id": str(self.branch.id)}, format="json")
        self.assertEqual((used.data["status"], used.data["used_branch_name"]), ("used", self.branch.name))
        self.assertEqual(owner.post(f"{self.console}codes/{code['id']}/use/", {}, format="json").data["error"]["code"], "redemption_closed")
        self.assertEqual(self.me.post(f"/api/loyalty/redemptions/{code['id']}/give-back/").status_code, 400)
        self.assertEqual(owner.post(f"{self.console}codes/lookup/", {"code": "ZZZZZZ"}, format="json").status_code, 404)
        other_owner, other = make_tenant_with_owner()
        self.assertEqual(api(other_owner).post(f"/api/loyalty/console/tenants/{other.id}/codes/lookup/", {"code": code["code"]}, format="json").status_code, 404)

    def test_members_adjust_and_stats(self):
        self.earn("300000")
        self.earn("900000", user=make_user(first_name="Nima"))
        owner = api(self.owner)
        res = owner.get(f"{self.console}members/")
        self.assertEqual([m["points"] for m in res.data["results"]], [90, 30])
        mine = self.account()
        adj = owner.post(f"{self.console}members/{mine.id}/adjust/", {"points": 1000, "reason": "Welcome back"}, format="json")
        self.assertEqual((adj.data["points"], adj.data["tier"]), (1030, "silver"))
        self.assertEqual(owner.post(f"{self.console}members/{mine.id}/adjust/", {"points": -5000, "reason": "x"}, format="json").status_code, 400)
        self.assertEqual(owner.get(f"{self.console}members/", {"search": "Nima"}).data["count"], 1)
        one = owner.get(f"{self.console}members/", {"user": str(mine.user_id)}).data
        self.assertEqual([m["id"] for m in one["results"]], [str(mine.id)])
        self.assertEqual(owner.get(f"{self.console}members/", {"user": "nope"}).data["count"], 2)
        stats = owner.get(f"{self.console}stats/").data
        self.assertEqual((stats["members"], stats["points_outstanding"], stats["by_tier"]["silver"]), (2, 1120, 1))


class ExpiryTests(Base):
    def test_idle_points_expire_only_when_turned_on(self):
        self.earn("300000")
        LoyaltyAccount.objects.update(last_activity_at=timezone.now() - timedelta(days=400))
        self.assertEqual(expire_idle(), 0)
        self.program.expiry_months = 12
        self.program.save()
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(expire_idle(), 1)
        a = self.account()
        self.assertEqual((a.points, a.lifetime_points), (0, 30))
        self.assertTrue(Notification.objects.filter(recipient=self.customer, type="loyalty_points_expired").exists())
        self.assertEqual(expire_idle(), 0)
