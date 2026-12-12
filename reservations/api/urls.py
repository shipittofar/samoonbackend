from django.urls import path

from reservations.api.views import (
    AvailableSlotsView,
    AvailableTablesView,
    ConsoleReservationTablesView,
    ConsoleWalkInView,
    ConsoleWaitlistBookView,
    ConsoleWaitlistCallView,
    ConsoleWaitlistRemoveView,
    ConsoleWaitlistSeatView,
    ConsoleWaitlistView,
    WaitlistJoinView,
    WaitlistLeaveView,
    ReservationChangeSlotsView,
    ReservationChangeTablesView,
    ReservationChangeView,
    BranchReservationRulesView,
    ConsoleReservationDetailView,
    ConsoleReservationListView,
    ConsolePendingReservationCountView,
    ReservationCancelView,
    PlatformReservationRulesView,
    ReservationCreateView,
    ReservationDurationView,
    ReservationRescheduleView,
    ReservationStatusUpdateView,
)
from tenants.api.views.qr_manage import (
    ReservationQrDisableAPIView,
    ReservationQrEnableAPIView,
    ReservationQrRegenerateAPIView,
    ReservationQrRetrieveAPIView,
)

app_name = "reservations"

urlpatterns = [
    path(
        "branches/<uuid:branch_id>/qr/",
        ReservationQrRetrieveAPIView.as_view(),
        name="reservation-branch-qr",
    ),
    path(
        "branches/<uuid:branch_id>/qr/enable/",
        ReservationQrEnableAPIView.as_view(),
        name="reservation-branch-qr-enable",
    ),
    path(
        "branches/<uuid:branch_id>/qr/disable/",
        ReservationQrDisableAPIView.as_view(),
        name="reservation-branch-qr-disable",
    ),
    path(
        "branches/<uuid:branch_id>/qr/regenerate/",
        ReservationQrRegenerateAPIView.as_view(),
        name="reservation-branch-qr-regenerate",
    ),
    path("", ReservationCreateView.as_view(), name="reservation-create"),
    path("platform-rules/", PlatformReservationRulesView.as_view(), name="platform-rules"),
    path(
        "console-reservations/tenants/<uuid:tenant_id>/branches/<uuid:branch_id>/rules/",
        BranchReservationRulesView.as_view(),
        name="branch-rules",
    ),
    path("<uuid:reservation_id>/duration/", ReservationDurationView.as_view(), name="reservation-duration"),
    path("waitlist/", WaitlistJoinView.as_view(), name="waitlist"),
    path("waitlist/<uuid:entry_id>/leave/", WaitlistLeaveView.as_view(), name="waitlist-leave"),
    path("available-slots/", AvailableSlotsView.as_view(), name="available-slots"),
    path("available-tables/", AvailableTablesView.as_view(), name="available-tables"),
    path("<uuid:reservation_id>/", ReservationChangeView.as_view(), name="reservation-change"),
    path("<uuid:reservation_id>/change-slots/", ReservationChangeSlotsView.as_view(), name="reservation-change-slots"),
    path("<uuid:reservation_id>/change-tables/", ReservationChangeTablesView.as_view(), name="reservation-change-tables"),
    path(
        "console-reservations/tenants/<uuid:tenant_id>/<uuid:reservation_id>/tables/",
        ConsoleReservationTablesView.as_view(),
        name="console-reservation-tables",
    ),
    path(
        "console-reservations/tenants/<uuid:tenant_id>/",
        ConsoleReservationListView.as_view(),
        name="console-reservation-list",
    ),
    path(
        "console-reservations/tenants/<uuid:tenant_id>/<uuid:reservation_id>/",
        ConsoleReservationDetailView.as_view(),
        name="console-reservation-detail",
    ),
    path(
        "<uuid:reservation_id>/cancel/",
        ReservationCancelView.as_view(),
        name="reservation-cancel",
    ),
    path(
        "<uuid:reservation_id>/reschedule/",
        ReservationRescheduleView.as_view(),
        name="reservation-reschedule",
    ),
    path(
        "<uuid:reservation_id>/status/",
        ReservationStatusUpdateView.as_view(),
        name="reservation-status-update",
    ),
    path(
        "console-reservations/tenants/<uuid:tenant_id>/branches/<uuid:branch_id>/walk-ins/",
        ConsoleWalkInView.as_view(),
        name="console-reservation-walk-ins",
    ),
    path(
        "console-reservations/tenants/<uuid:tenant_id>/branches/<uuid:branch_id>/waitlist/",
        ConsoleWaitlistView.as_view(),
        name="console-waitlist",
    ),
    path("console-reservations/tenants/<uuid:tenant_id>/waitlist/<uuid:entry_id>/call/", ConsoleWaitlistCallView.as_view(), name="console-waitlist-call"),
    path("console-reservations/tenants/<uuid:tenant_id>/waitlist/<uuid:entry_id>/seat/", ConsoleWaitlistSeatView.as_view(), name="console-waitlist-seat"),
    path("console-reservations/tenants/<uuid:tenant_id>/waitlist/<uuid:entry_id>/book/", ConsoleWaitlistBookView.as_view(), name="console-waitlist-book"),
    path("console-reservations/tenants/<uuid:tenant_id>/waitlist/<uuid:entry_id>/remove/", ConsoleWaitlistRemoveView.as_view(), name="console-waitlist-remove"),
    path(
        "console-reservations/tenants/<uuid:tenant_id>/branches/<uuid:branch_id>/pending-count/",
        ConsolePendingReservationCountView.as_view(),
        name="console-reservation-pending-count",
    ),
]
