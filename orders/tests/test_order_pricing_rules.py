"""What a customer is charged and which orders are refused: item discounts,
extras per unit, one branch's menu, edits of paid orders, payment methods
without a gateway, and delivery to a saved address."""
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from currencies.models import Currency
from currencies.services import invalidate
from menu.models import Extra, ExtraGroup, MenuCategory, MenuItem, MenuItemExtra
from orders.models import Order, PaymentStatus
from orders.tests.test_console_websocket import make_branch, make_tenant_with_owner, make_user
from tenants.api.serializers.response.tenant_response import BranchResponseSerializer
from wallet import services as wallet
from wallet.tests.test_wallet import fund

BRANCH = {
    "currency": "IRT",
    "ordering_enabled": True,
    "pickup_enabled": True,
    "delivery_enabled": True,
    "table_ordering_enabled": True,
    "cash_payment_enabled": True,
    "cash_on_delivery_enabled": True,
    "card_payment_enabled": True,
    "online_payment_enabled": True,
    "wallet_payment_enabled": True,
}


class OrderRulesCase(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant, **BRANCH)
        self.category = MenuCategory.objects.create(branch=self.branch, name="Mains")
        self.tea = self.item("Tea", "10000")
        self.steak = self.item("Steak", "900000")
        self.customer = make_user()
        self.client = APIClient()
        self.client.force_authenticate(self.customer)

    def item(self, name, price, **kwargs):
        return MenuItem.objects.create(
            branch=self.branch, category=self.category, name=name, price=Decimal(price), **kwargs
        )

    def body(self, item, *, pay="cash", quantity=1, extras=(), **kwargs):
        line = {"menu_item_id": str(item.id), "quantity": quantity, "extras": [str(e) for e in extras]}
        return {
            "branch_id": str(self.branch.id), "order_type": "pickup",
            "payment_method": pay, "items": [line], **kwargs,
        }

    def place(self, *args, status=201, **kwargs):
        response = self.client.post("/api/orders/", self.body(*args, **kwargs), format="json")
        self.assertEqual(response.status_code, status, response.content)
        return Order.objects.first() if status == 201 else response

    def edit(self, order, *args, **kwargs):
        return self.client.patch(f"/api/orders/{order.id}/", self.body(*args, **kwargs), format="json")


class PricingTests(OrderRulesCase):
    def test_the_item_discount_is_charged(self):
        cake = self.item("Cake", "10000", discount=Decimal("50"))
        order = self.place(cake, quantity=2)
        self.assertEqual(order.total, Decimal("10000"))
        self.assertEqual(order.items.get().unit_price, Decimal("5000"))

    def test_extras_are_charged_for_every_unit_and_not_discounted(self):
        cake = self.item("Cake", "10000", discount=Decimal("50"))
        group = ExtraGroup.objects.create(branch=self.branch, name="Toppings")
        extra = Extra.objects.create(branch=self.branch, group=group, name="Cream", price=Decimal("5000"))
        MenuItemExtra.objects.get_or_create(item=self.tea, extra=extra)
        MenuItemExtra.objects.get_or_create(item=cake, extra=extra)
        self.assertEqual(self.place(self.tea, quantity=3, extras=[extra.id]).total, Decimal("45000"))
        Order.objects.all().delete()
        self.assertEqual(self.place(cake, quantity=3, extras=[extra.id]).total, Decimal("30000"))

    def test_the_owners_price_in_another_currency_gets_the_discount_too(self):
        Currency.objects.update_or_create(
            code="USD",
            defaults={"name": "Dollar", "symbol": "$", "decimals": 2, "rounding_step": Decimal("0.01"),
                      "rate": Decimal("100000"), "enabled": True},
        )
        invalidate()
        cake = self.item("Cake", "400000", discount=Decimal("25"), prices={"USD": "8.00"})
        order = self.place(cake, quantity=2, display_currency="USD")
        self.assertEqual(order.total, Decimal("600000"))
        self.assertEqual(order.display_total, Decimal("12"))

    def test_an_item_of_another_branch_is_refused(self):
        other = make_branch(self.tenant, **BRANCH)
        category = MenuCategory.objects.create(branch=other, name="Mains")
        item = MenuItem.objects.create(branch=other, category=category, name="Soup", price=Decimal("1"))
        response = self.place(item, status=400)
        self.assertIn("not on this branch", response.content.decode())

    def test_tax_and_service_charge_match_what_the_branch_publishes(self):
        self.tenant.tax_percentage = Decimal("10")
        self.tenant.service_charge_percentage = Decimal("5")
        self.tenant.save()
        self.branch.refresh_from_db()
        expected = {"taxPercentage": "10.00", "serviceChargePercentage": "5.00"}
        self.assertEqual(BranchResponseSerializer(self.branch).data["checkout"]["charges"], expected)
        public = self.client.get(f"/api/tenants/{self.tenant.id}/branches/{self.branch.id}/")
        self.assertEqual(public.json()["checkout"]["charges"], expected)
        self.assertEqual(self.place(self.tea).total, Decimal("11000"))
        Order.objects.all().delete()
        self.assertEqual(self.place(self.tea, order_type="dine_in", table_number=1).total, Decimal("11500"))


class EditTests(OrderRulesCase):
    def test_a_wallet_order_cannot_be_edited(self):
        fund(self.customer, "20000")
        order = self.place(self.tea, pay="wallet")
        for pay in ("wallet", "cash"):
            response = self.edit(order, self.steak, pay=pay)
            self.assertEqual(response.status_code, 400)
            self.assertIn("order_not_editable", response.content.decode())
        order.refresh_from_db()
        self.assertEqual((order.total, order.payment_status), (Decimal("10000"), PaymentStatus.PAID))
        self.assertEqual(order.items.get().menu_item_id, self.tea.id)
        self.assertEqual(wallet.balance_of(self.customer, "IRT"), Decimal("10000"))

    def test_a_cash_order_cannot_become_a_wallet_order(self):
        order = self.place(self.tea)
        self.assertEqual(self.edit(order, self.tea, pay="wallet").status_code, 400)
        order.refresh_from_db()
        self.assertEqual(order.payment_method, "cash")

    def test_a_cash_order_can_still_be_edited(self):
        order = self.place(self.tea)
        self.assertEqual(self.edit(order, self.steak, quantity=2).status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.total, Decimal("1800000"))

    def test_an_order_cannot_move_to_another_branch(self):
        order = self.place(self.tea)
        self.branch = make_branch(self.tenant, **BRANCH)
        self.category = MenuCategory.objects.create(branch=self.branch, name="Mains")
        self.assertEqual(self.edit(order, self.item("Soup", "5")).status_code, 400)


class PaymentMethodTests(OrderRulesCase):
    def test_card_and_online_are_refused_without_a_gateway(self):
        for pay in ("card", "online"):
            response = self.place(self.tea, pay=pay, status=400)
            self.assertIn("payment_method_not_enabled", response.content.decode())
        self.assertFalse(Order.objects.exists())


class DeliveryTests(OrderRulesCase):
    """The two calls the checkout makes for a saved address."""

    def test_check_then_order_to_a_saved_address(self):
        from addresses.models import Address

        self.branch.latitude, self.branch.longitude = Decimal("35.70"), Decimal("51.40")
        self.branch.save()
        address = Address.objects.create(
            user=self.customer, first_name="Test", last_name="User", phone="+15550000000",
            country="IR", city="Tehran", street="Valiasr 1", latitude=35.71, longitude=51.41,
        )
        check = self.client.post(
            "/api/users/addresses/check-serviceability/",
            {"branch_id": str(self.branch.id), "address_id": str(address.id)}, format="json",
        )
        self.assertEqual(check.status_code, 200, check.content)
        self.assertIs(check.json()["serviceable"], True, check.content)
        order = self.place(
            self.tea, order_type="delivery",
            delivery_address={"address_id": str(address.id), "unit": "7"},
        )
        self.assertEqual((order.delivery_address.street, order.delivery_address.unit), ("Valiasr 1", "7"))
