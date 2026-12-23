from __future__ import annotations

from decimal import Decimal

from django.db.models import (
    F,
    CharField,
    Count,
    DateTimeField,
    Exists,
    IntegerField,
    Max,
    Min,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
)
from django.db.models.functions import Coalesce, Concat, Greatest
from django.db.models.query import QuerySet

from accounts.models import User
from orders.models import Order, OrderItem, OrderStatus
from reservations.models import Reservation


class ConsoleCustomersDataAccessLayer:
    """Read-only customer listing derived from Order and Reservation activity."""

    @staticmethod
    def list_customers_for_console_tenant(
        *,
        tenant_id,
        branch_id=None,
        search: str | None = None,
    ) -> QuerySet[User]:
        order_scope = ConsoleCustomersDataAccessLayer._scoped_orders(
            tenant_id=tenant_id,
            branch_id=branch_id,
        )
        reservation_scope = ConsoleCustomersDataAccessLayer._scoped_reservations(
            tenant_id=tenant_id,
            branch_id=branch_id,
        )

        has_order = Exists(
            order_scope.filter(customer_id=OuterRef("pk"))
        )
        has_reservation = Exists(
            reservation_scope.filter(customer_id=OuterRef("pk"))
        )

        orders_count = Subquery(
            order_scope.filter(customer_id=OuterRef("pk"))
            .order_by()
            .values("customer_id")
            .annotate(c=Count("id"))
            .values("c")[:1],
            output_field=IntegerField(),
        )
        reservations_count = Subquery(
            reservation_scope.filter(customer_id=OuterRef("pk"))
            .order_by()
            .values("customer_id")
            .annotate(c=Count("id"))
            .values("c")[:1],
            output_field=IntegerField(),
        )
        last_order_at = Subquery(
            order_scope.filter(customer_id=OuterRef("pk"))
            .order_by("-created_at")
            .values("created_at")[:1],
            output_field=DateTimeField(),
        )
        last_reservation_at = Subquery(
            reservation_scope.filter(customer_id=OuterRef("pk"))
            .order_by("-created_at")
            .values("created_at")[:1],
            output_field=DateTimeField(),
        )

        queryset = (
            User.objects.filter(is_superuser=False)  # platform superusers are not customers
            .filter(Q(has_order) | Q(has_reservation))
            .annotate(
                orders_count=Coalesce(orders_count, Value(0)),
                reservations_count=Coalesce(reservations_count, Value(0)),
                last_order_at=last_order_at,
                last_reservation_at=last_reservation_at,
            )
            .annotate(
                last_activity_at=Greatest(
                    Coalesce("last_order_at", "last_reservation_at"),
                    Coalesce("last_reservation_at", "last_order_at"),
                ),
            )
        )

        if search:
            term = search.strip()
            if term:
                full_name = Concat(
                    Coalesce("first_name", Value("")),
                    Value(" "),
                    Coalesce("last_name", Value("")),
                    output_field=CharField(),
                )
                queryset = queryset.annotate(_search_full_name=full_name).filter(
                    Q(email__icontains=term)
                    | Q(phone_number__icontains=term)
                    | Q(first_name__icontains=term)
                    | Q(last_name__icontains=term)
                    | Q(_search_full_name__icontains=term)
                )

        return queryset.order_by("-last_activity_at", "id")

    @staticmethod
    def get_customer_for_console_tenant(*, tenant_id, customer_id) -> User | None:
        """One customer of the tenant with their activity there, or None when
        they never ordered or booked at this business."""
        customer = (
            ConsoleCustomersDataAccessLayer.list_customers_for_console_tenant(
                tenant_id=tenant_id,
            )
            .filter(pk=customer_id)
            .first()
        )
        if customer is None:
            return None

        all_orders = ConsoleCustomersDataAccessLayer._scoped_orders(
            tenant_id=tenant_id
        ).filter(customer_id=customer_id).order_by()
        all_reservations = ConsoleCustomersDataAccessLayer._scoped_reservations(
            tenant_id=tenant_id
        ).filter(customer_id=customer_id).order_by()

        # Cancelled orders are not revenue (same rule as analytics).
        kept = all_orders.exclude(status=OrderStatus.CANCELLED)
        money = kept.aggregate(total=Sum(F("total") - F("refunded_amount")), n=Count("id"))
        customer.total_spent = money["total"] or Decimal("0")
        customer.avg_order_value = (
            (customer.total_spent / money["n"]).quantize(Decimal("0.01"))
            if money["n"] else Decimal("0")
        )
        customer.favorite_item = (
            OrderItem.objects.filter(order__in=kept)
            .values("name")
            .annotate(qty=Sum("quantity"))
            .order_by("-qty", "name")
            .values_list("name", flat=True)
            .first()
        )

        branches: dict = {}
        firsts = []
        for key, activity in (
            ("orders_count", all_orders),
            ("reservations_count", all_reservations),
        ):
            rows = activity.values("branch_id", "branch__name", "branch__currency").annotate(
                n=Count("id"), first=Min("created_at"), last=Max("created_at")
            )
            for row in rows:
                branch = branches.setdefault(
                    row["branch_id"],
                    {
                        "branch_id": row["branch_id"],
                        "branch_name": row["branch__name"],
                        "currency": row["branch__currency"],
                        "orders_count": 0,
                        "reservations_count": 0,
                        "last_activity_at": row["last"],
                    },
                )
                branch[key] = row["n"]
                branch["last_activity_at"] = max(branch["last_activity_at"], row["last"])
                firsts.append(row["first"])
        customer.first_activity_at = min(firsts)
        customer.branches = sorted(
            branches.values(), key=lambda b: b["last_activity_at"], reverse=True
        )
        # Money is in the branches' menu currency, as in analytics.
        customer.currency = next(
            (b["currency"] for b in customer.branches if b["currency"]), "IRT"
        )
        return customer

    @staticmethod
    def _scoped_orders(*, tenant_id, branch_id=None):
        queryset = Order.objects.filter(branch__tenant_id=tenant_id)
        if branch_id is not None:
            queryset = queryset.filter(branch_id=branch_id)
        return queryset

    @staticmethod
    def _scoped_reservations(*, tenant_id, branch_id=None):
        queryset = Reservation.objects.filter(branch__tenant_id=tenant_id)
        if branch_id is not None:
            queryset = queryset.filter(branch_id=branch_id)
        return queryset
