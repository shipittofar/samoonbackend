"""Referrals: joining with a code, qualifying on the server, hold and payment
through the wallet, reversal on refund, limits, fraud review, the superuser
panel and who may see what."""
from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import OTPCode
from notifications.models import Notification
from orders.models import OrderStatus
from orders.services.orders_bll import OrdersBusinessLogicLayer
from orders.tests.test_console_websocket import make_branch, make_order, make_tenant_with_owner, make_user
from platform_settings.models import PlatformSettingChange
from referrals import services
from referrals.models import Referral, ReferralCode, ReferralProgram, ReferralStatus
from referrals.services import FLAG_REFERRER_LIMIT, FLAG_SAME_IP
from wallet.models import AccountKind, WalletAccount
from wallet.services import balance_of


def api(user=None):
    c = APIClient()
    if user is not None:
        c.force_authenticate(user)
    return c


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.program = services.default_program()
        self.program.active = True
        self.program.referrer_reward = Decimal("100000")
        self.program.referee_reward = Decimal("50000")
        self.program.min_order_amount = Decimal("200000")
        self.program.hold_days = 7
        self.program.save()
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant, currency="IRT", ordering_enabled=True, cash_payment_enabled=True)
        self.referrer = make_user(first_name="Sara", phone_number="+989120000001")
        self.code = services.code_for(self.referrer).code
        self.friend = make_user(first_name="Ali", last_name="Rezaei", phone_number="+989350000002")

    def join(self, user=None, **kwargs):
        return services.attach(user or self.friend, self.code, **kwargs)

    def done_order(self, total="250000", user=None):
        order = make_order(self.branch, customer=user or self.friend, total=Decimal(total), currency="IRT",
                           status=OrderStatus.COMPLETED)
        with self.captureOnCommitCallbacks(execute=True):
            services.on_order_done(order)
        return order

    def later(self, days):
        Referral.objects.update(release_at=timezone.now() - timedelta(seconds=1))


class CodeTests(Base):
    def test_one_stable_code_per_user_without_lookalikes(self):
        self.assertEqual(services.code_for(self.referrer).code, self.code)
        self.assertEqual(len(self.code), 7)
        self.assertFalse(set(self.code) & set("01OI"))

    def test_preview_shows_first_name_and_reward_only(self):
        r = api().get(f"/api/referrals/preview/{self.code.lower()}/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["referrerName"], "Sara")
        self.assertEqual(r.json()["program"]["refereeReward"], "50000.00")
        self.assertNotIn("phone", str(r.json()))
        self.assertEqual(api().get("/api/referrals/preview/NOPE123/").status_code, 404)

    def test_no_preview_when_program_off(self):
        self.program.active = False
        self.program.save()
        self.assertEqual(api().get(f"/api/referrals/preview/{self.code}/").status_code, 404)


class JoiningTests(Base):
    def test_join_once_not_self_not_circular(self):
        from rest_framework.exceptions import ValidationError

        referral = self.join()
        self.assertEqual(referral.status, ReferralStatus.PENDING)
        self.assertEqual(referral.rules["referee_reward"], "50000.00")
        with self.assertRaises(ValidationError):
            self.join()
        with self.assertRaises(ValidationError):
            services.attach(self.referrer, self.code)  # own code
        friend_code = services.code_for(self.friend).code
        with self.assertRaises(ValidationError):
            services.attach(self.referrer, friend_code)  # friend invites the one who invited them

    def test_inviter_told_when_friend_joins(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.join()
        self.assertTrue(Notification.objects.filter(recipient=self.referrer, type="referral_joined").exists())

    def test_register_api_takes_code_and_never_fails_on_bad_code(self):
        phone = {"country_code": "+98", "phone_number": "9121112233"}
        c = APIClient()
        for code, name in ((self.code, "Reza"), ("BADBAD9", "Mina")):
            cache.clear()
            phone["phone_number"] = "912111223" + ("3" if name == "Reza" else "4")
            c.post("/api/auth/send-otp/", phone, format="json")
            otp = OTPCode.objects.filter(identifier="+98" + phone["phone_number"]).order_by("-created_at").first()
            c.post("/api/auth/verify-otp/", {**phone, "code": otp.code}, format="json")
            r = c.post("/api/auth/register/", {**phone, "first_name": name, "referral_code": code,
                                               "referral_from_link": True}, format="json")
            self.assertEqual(r.status_code, 201, r.content)
        referral = Referral.objects.get(referee__first_name="Reza")
        self.assertEqual((referral.referrer, referral.source), (self.referrer, "link"))
        self.assertFalse(Referral.objects.filter(referee__first_name="Mina").exists())

    def test_claim_after_signup_only_before_first_order(self):
        r = api(self.friend).post("/api/referrals/me/claim/", {"code": self.code}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["invitedBy"]["name"], "Sara")
        late = make_user()
        make_order(self.branch, customer=late, total=Decimal("1"), status=OrderStatus.COMPLETED)
        r = api(late).post("/api/referrals/me/claim/", {"code": self.code}, format="json")
        self.assertEqual((r.status_code, r.json()["reason"]), (400, "claim_closed"))
        r = api(make_user()).post("/api/referrals/me/claim/", {"code": "ZZZZ999"}, format="json")
        self.assertEqual(r.json()["reason"], "invalid_code")

    def test_campaign_beats_default_and_personal_beats_both(self):
        campaign = ReferralProgram.objects.create(name="Nowruz", referrer_reward=Decimal("300000"),
                                                  referee_reward=Decimal("1"))
        self.assertEqual(services.current_program(), campaign)
        vip = ReferralProgram.objects.create(name="VIP", is_personal=True, referrer_reward=Decimal("900000"))
        row = ReferralCode.objects.get(user=self.referrer)
        row.program = vip
        row.save()
        self.assertEqual(self.join().program, vip)
        campaign.ends_at = timezone.now() - timedelta(days=1)
        campaign.save()
        self.assertEqual(services.current_program(), self.program)


class QualifyingTests(Base):
    def test_small_or_late_order_does_not_count(self):
        self.join()
        self.done_order("100000")
        self.assertEqual(Referral.objects.get().status, ReferralStatus.PENDING)
        Referral.objects.update(qualify_deadline=timezone.now() - timedelta(minutes=1))
        self.done_order("900000")
        self.assertEqual(Referral.objects.get().status, ReferralStatus.PENDING)
        self.assertEqual(services.release_due()["expired"], 1)
        self.assertEqual(Referral.objects.get().status, ReferralStatus.EXPIRED)

    def test_qualify_hold_then_pay_both_once(self):
        self.join()
        self.done_order()
        referral = Referral.objects.get()
        self.assertEqual(referral.status, ReferralStatus.QUALIFIED)
        self.assertEqual(balance_of(self.friend, "IRT"), 0)
        self.assertEqual(services.release_due()["paid"], 0)
        self.later(7)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(services.release_due()["paid"], 1)
        services.release_due()
        self.assertEqual(balance_of(self.referrer, "IRT"), Decimal("100000"))
        self.assertEqual(balance_of(self.friend, "IRT"), Decimal("50000"))
        pool = WalletAccount.objects.get(kind=AccountKind.SYSTEM_REFERRAL, currency="IRT")
        self.assertEqual(pool.balance, Decimal("-150000"))
        self.assertEqual(Referral.objects.get().status, ReferralStatus.REWARDED)
        self.assertTrue(Notification.objects.filter(recipient=self.referrer, type="referral_rewarded").exists())
        self.assertTrue(Notification.objects.filter(recipient=self.friend, type="referral_welcome_rewarded").exists())

    def test_no_hold_pays_at_once(self):
        self.program.hold_days = 0
        self.program.save()
        self.join()
        self.done_order()
        self.assertEqual(Referral.objects.get().status, ReferralStatus.REWARDED)

    def test_rule_change_does_not_touch_existing_referrals(self):
        self.join()
        self.program.referrer_reward = Decimal("1")
        self.program.save()
        self.done_order()
        self.assertEqual(Referral.objects.get().referrer_amount, Decimal("100000"))

    def test_real_order_flow_qualifies_and_cancel_reopens(self):
        from menu.models import MenuCategory, MenuItem
        from orders.models import OrderType, PaymentMethod

        self.join()
        cat = MenuCategory.objects.create(branch=self.branch, name="Food")
        item = MenuItem.objects.create(branch=self.branch, category=cat, name="Kebab", price=Decimal("300000"))
        bll = OrdersBusinessLogicLayer()
        order = bll.create_order(customer=self.friend, validated_data={
            "branch_id": self.branch.id, "order_type": OrderType.PICKUP, "payment_method": PaymentMethod.CASH,
            "items": [{"menu_item_id": item.id, "quantity": 1}],
        })
        for status in (OrderStatus.CONFIRMED, OrderStatus.PREPARING, OrderStatus.READY, OrderStatus.PICKED_UP):
            bll.update_order_status(user=self.owner, public_id=order.id, new_status=status)
        self.assertEqual(Referral.objects.get().status, ReferralStatus.QUALIFIED)
        services.on_order_refunded(order)
        referral = Referral.objects.get()
        self.assertEqual((referral.status, referral.order_id), (ReferralStatus.PENDING, None))

    def test_partial_refund_counts_while_enough_is_left(self):
        self.join()
        order = self.done_order("300000")
        services.on_order_partly_refunded(order, remaining=Decimal("200000"))
        self.assertEqual(Referral.objects.get().status, ReferralStatus.QUALIFIED)
        services.on_order_partly_refunded(order, remaining=Decimal("199999"))
        self.assertEqual(Referral.objects.get().status, ReferralStatus.PENDING)

    def test_refund_after_reward_takes_back_what_is_left(self):
        self.program.hold_days = 0
        self.program.save()
        self.join()
        order = self.done_order()
        services.on_order_refunded(order)
        self.assertEqual(Referral.objects.get().status, ReferralStatus.REVERSED)
        self.assertEqual(balance_of(self.friend, "IRT"), 0)
        self.assertEqual(balance_of(self.referrer, "IRT"), 0)

    def test_referrer_limit_pays_only_the_friend(self):
        self.program.max_per_referrer_total = 1
        self.program.hold_days = 0
        self.program.save()
        self.join()
        self.done_order()
        second = make_user(phone_number="+989350000099")
        services.attach(second, self.code)
        self.done_order(user=second)
        referral = Referral.objects.get(referee=second)
        self.assertEqual(referral.referrer_amount, 0)
        self.assertIn(FLAG_REFERRER_LIMIT, referral.flags)
        self.assertEqual(balance_of(second, "IRT"), Decimal("50000"))
        self.assertEqual(balance_of(self.referrer, "IRT"), Decimal("100000"))

    def test_budget_runs_out_goes_to_review(self):
        self.program.budget = Decimal("100000")
        self.program.save()
        self.join()
        self.done_order()
        self.assertEqual(Referral.objects.get().status, ReferralStatus.REVIEW)


class FraudTests(Base):
    def test_many_signups_from_one_address_wait_for_review_then_approve(self):
        self.program.max_signups_per_ip_day = 1
        self.program.save()
        services.attach(make_user(phone_number="+989350000010"), self.code, ip="5.6.7.8")
        self.join(ip="5.6.7.8")
        referral = Referral.objects.get(referee=self.friend)
        self.assertIn(FLAG_SAME_IP, referral.flags)
        self.done_order()
        referral.refresh_from_db()
        self.assertEqual(referral.status, ReferralStatus.REVIEW)
        # The customer just sees "on hold".
        mine = api(self.referrer).get("/api/referrals/me/referrals/").json()["results"]
        self.assertEqual({r["status"] for r in mine}, {"pending", "qualified"})
        root = api(make_user(is_superuser=True, is_staff=True))
        r = root.post(f"/api/referrals/admin/referrals/{referral.id}/approve/", {"payNow": True}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["status"], "rewarded")
        self.assertEqual([e["action"] for e in r.json()["events"]][-2:], ["approved", "rewarded"])

    def test_returning_deleted_account_is_flagged(self):
        make_user(phone_number=None, email=None, is_deleted=True, deleted_phone_number="+989350000077")
        user = make_user(phone_number="+989350000077")
        referral = services.attach(user, self.code)
        self.assertIn(services.FLAG_RETURNING, referral.flags)


class PanelTests(Base):
    def setUp(self):
        super().setUp()
        self.root = api(make_user(is_superuser=True, is_staff=True))

    def test_only_superusers(self):
        for url in ("overview/", "programs/", "referrals/", "codes/"):
            self.assertEqual(api(self.friend).get(f"/api/referrals/admin/{url}").status_code, 403)

    def test_edit_rules_is_logged_with_reason(self):
        url = f"/api/referrals/admin/programs/{self.program.id}/"
        r = self.root.patch(url, {"referrerReward": "250000", "holdDays": 3, "maxPerReferrerMonth": 5,
                                  "reason": "Nowruz"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()["referrerReward"], r.json()["holdDays"]), ("250000.00", 3))
        change = PlatformSettingChange.objects.filter(key__startswith="referrals.program:").first()
        self.assertEqual((change.reason, change.previous_value["referrerReward"]), ("Nowruz", "100000.00"))
        history = self.root.get(f"{url}history/").json()["results"]
        self.assertEqual(history[0]["after"]["referrerReward"], "250000.00")
        bad = self.root.patch(url, {"holdDays": -1}, format="json")
        self.assertEqual(bad.status_code, 400)

    def test_campaign_create_delete_and_default_kept(self):
        r = self.root.post("/api/referrals/admin/programs/", {"name": "Yalda", "referrerReward": "1000",
                                                              "refereeReward": "1000", "currency": "IRT"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.root.delete(f"/api/referrals/admin/programs/{r.json()['id']}/").status_code, 204)
        self.assertEqual(self.root.delete(f"/api/referrals/admin/programs/{self.program.id}/").status_code, 400)

    def test_reject_and_reverse_need_reason(self):
        self.program.hold_days = 0
        self.program.save()
        referral = self.join()
        url = f"/api/referrals/admin/referrals/{referral.id}/"
        self.assertEqual(self.root.post(f"{url}reject/", {}, format="json").status_code, 400)
        self.done_order()
        self.assertEqual(self.root.post(f"{url}reject/", {"reason": "x"}, format="json").status_code, 400)
        r = self.root.post(f"{url}reverse/", {"reason": "fake account"}, format="json")
        self.assertEqual(r.json()["status"], "reversed")
        self.assertEqual(balance_of(self.friend, "IRT"), 0)

    def test_codes_custom_value_and_switch_off(self):
        url = f"/api/referrals/admin/codes/{self.referrer.id}/"
        r = self.root.patch(url, {"code": "sara-2026", "note": "partner"}, format="json")
        self.assertEqual(r.json()["code"], "SARA2026")
        taken = self.root.patch(f"/api/referrals/admin/codes/{self.friend.id}/", {"code": "SARA2026"}, format="json")
        self.assertEqual(taken.status_code, 400)
        self.root.patch(url, {"active": False}, format="json")
        self.assertIsNone(services.find_code("SARA2026"))
        self.assertEqual(self.root.get("/api/referrals/admin/codes/?search=sara").json()["count"], 1)

    def test_overview_and_list_filters(self):
        self.join()
        self.done_order()
        o = self.root.get("/api/referrals/admin/overview/").json()
        self.assertEqual(o["byStatus"]["qualified"], 1)
        self.assertEqual(o["money"]["IRT"]["onHold"], "150000.00")
        self.assertEqual(o["top"][0]["code"], self.code)
        rows = self.root.get("/api/referrals/admin/referrals/?status=qualified&search=Ali").json()
        self.assertEqual(rows["count"], 1)

    def test_customer_summary(self):
        self.join()
        me = api(self.referrer).get("/api/referrals/me/").json()
        self.assertEqual((me["code"], me["counts"]["invited"], me["counts"]["pending"]), (self.code, 1, 1))
        friends = api(self.referrer).get("/api/referrals/me/referrals/").json()["results"]
        self.assertEqual(friends[0]["friend"], "Ali R.")
