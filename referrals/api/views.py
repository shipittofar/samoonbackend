"""/api/referrals/

Anyone:
  GET  preview/<code>/            who invites and the current reward (invite link page)

Signed in (own data only):
  GET  me/                        code, link rules, counts, earned, who invited me
  GET  me/referrals/?page=        friends I invited (names masked)
  POST me/claim/ {code, deviceId} add an invite code shortly after signup

Platform superusers:
  GET  admin/overview/            totals, money, conversion, top inviters
  GET/POST admin/programs/        programs (default, campaigns, personal)
  GET/PATCH/DELETE admin/programs/<id>/   (PATCH may carry "reason")
  GET  admin/programs/<id>/history/       who changed the rules, when, from what
  GET/POST admin/referrals/?status=&flag=&program=&search=&page=
  GET  admin/referrals/<id>/      with its events
  POST admin/referrals/<id>/approve/ {reason?, payNow?} | reject/ {reason} | reverse/ {reason}
  GET  admin/codes/?search=       users' codes
  PATCH admin/codes/<user_id>/ {code?, active?, programId?, note?}
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts.models import User
from referrals import services
from referrals.models import Referral, ReferralCode, ReferralProgram, ReferralStatus
from superadmin.api.permissions import IsPlatformSuperuser

MAX_PAGE = 100


def _paging(params) -> tuple[int, int]:
    try:
        page = max(1, int(params.get("page", 1)))
        size = min(MAX_PAGE, max(1, int(params.get("pageSize", 20))))
    except ValueError:
        page, size = 1, 20
    return page, size


def _amount(value) -> str:
    return str(Decimal(value or 0).quantize(Decimal("0.01")))


def _person(u: User | None) -> dict | None:
    if u is None:
        return None
    return {
        "id": str(u.id),
        "name": " ".join(p for p in (u.first_name, u.last_name) if p),
        "phone": u.phone_number or "",
        "email": u.email or "",
    }


# ── Anyone / customer ────────────────────────────────────────────────────────


class PreviewView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "referral_preview"

    def get(self, request, code):
        data = services.preview(code)
        if data is None:
            raise NotFound("This invite code is not valid.")
        return Response(data)


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(services.summary(request.user))


class MyReferralsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        page, size = _paging(request.query_params)
        return Response(services.my_referrals(request.user, page=page, size=size))


class ClaimView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "referral_claim"

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        try:
            services.claim(
                request.user, str(data.get("code") or ""), ip=services.client_ip(request),
                device_id=str(data.get("deviceId") or "")[:64],
            )
        except ValidationError as exc:
            # A stable reason the page can translate: invalid_code, own_code,
            # already_referred, circular, program_off, claim_closed.
            def first(value):
                return value[0] if isinstance(value, (list, tuple)) and value else value

            codes = exc.get_codes()
            reason = first(codes.get("code")) if isinstance(codes, dict) else None
            message = first(exc.detail.get("code")) if isinstance(exc.detail, dict) else ""
            return Response({"code": [str(message or "")], "reason": str(reason or "invalid")}, status=400)
        return Response(services.summary(request.user), status=201)


# ── Superuser: overview ──────────────────────────────────────────────────────


class OverviewView(APIView):
    permission_classes = [IsPlatformSuperuser]

    def get(self, request):
        try:
            days = min(365, max(1, int(request.query_params.get("days", 30))))
        except ValueError:
            days = 30
        since = timezone.now() - timedelta(days=days)
        all_rows = Referral.objects.all()
        recent = all_rows.filter(created_at__gte=since)
        by_status = dict(all_rows.values_list("status").annotate(n=Count("id")))
        money = {}
        for status, key in ((ReferralStatus.REWARDED, "paid"), (ReferralStatus.QUALIFIED, "onHold"), (ReferralStatus.REVIEW, "inReview")):
            for row in all_rows.filter(status=status).values("currency").annotate(a=Sum("referrer_amount"), b=Sum("referee_amount")):
                money.setdefault(row["currency"], {"paid": "0", "onHold": "0", "inReview": "0"})
                money[row["currency"]][key] = _amount((row["a"] or Decimal("0")) + (row["b"] or Decimal("0")))
        joined = recent.count()
        converted = recent.filter(qualified_at__isnull=False).exclude(status=ReferralStatus.REJECTED).count()
        daily = [
            {"day": r["day"].isoformat(), "joined": r["n"]}
            for r in recent.annotate(day=TruncDate("created_at")).values("day").annotate(n=Count("id")).order_by("day")
        ]
        top = (
            all_rows.values("referrer")
            .annotate(
                invited=Count("id"),
                rewarded=Count("id", filter=Q(status=ReferralStatus.REWARDED)),
                earned=Sum("referrer_amount", filter=Q(status=ReferralStatus.REWARDED)),
            )
            .order_by("-rewarded", "-invited")[:10]
        )
        users = {str(u.id): u for u in User.objects.filter(id__in=[t["referrer"] for t in top])}
        codes = dict(ReferralCode.objects.filter(user_id__in=users.keys()).values_list("user_id", "code"))
        default = services.default_program()
        running = services.current_program()
        return Response({
            "byStatus": {s: by_status.get(s, 0) for s in ReferralStatus.values},
            "money": money,
            "period": {"days": days, "joined": joined, "converted": converted,
                       "conversion": round(converted * 100 / joined, 1) if joined else 0},
            "daily": daily,
            "top": [
                {**_person(users.get(str(t["referrer"]))), "code": codes.get(t["referrer"], ""),
                 "invited": t["invited"], "rewarded": t["rewarded"], "earned": _amount(t["earned"])}
                for t in top if str(t["referrer"]) in users
            ],
            "codes": ReferralCode.objects.count(),
            "defaultProgramId": str(default.id),
            "runningProgram": services.serialize_program(running) if running else None,
        })


# ── Superuser: programs ──────────────────────────────────────────────────────


class ProgramsView(APIView):
    permission_classes = [IsPlatformSuperuser]

    def get(self, request):
        services.default_program()
        return Response({"results": [services.serialize_program(p) for p in ReferralProgram.objects.all()]})

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        program = services.save_program(None, data, actor=request.user, reason=str(data.get("reason") or ""))
        return Response(services.serialize_program(program), status=201)


class ProgramDetailView(APIView):
    permission_classes = [IsPlatformSuperuser]

    def get(self, request, program_id):
        return Response(services.serialize_program(get_object_or_404(ReferralProgram, pk=program_id)))

    def patch(self, request, program_id):
        program = get_object_or_404(ReferralProgram, pk=program_id)
        data = request.data if isinstance(request.data, dict) else {}
        program = services.save_program(program, data, actor=request.user, reason=str(data.get("reason") or ""))
        return Response(services.serialize_program(program))

    def delete(self, request, program_id):
        services.delete_program(get_object_or_404(ReferralProgram, pk=program_id), actor=request.user)
        return Response(status=204)


class ProgramHistoryView(APIView):
    permission_classes = [IsPlatformSuperuser]

    def get(self, request, program_id):
        from platform_settings.models import PlatformSettingChange

        rows = PlatformSettingChange.objects.filter(key=f"{services.SETTINGS_KEY}:{program_id}").select_related("changed_by")[:100]
        return Response({"results": [
            {
                "id": r.id,
                "before": r.previous_value,
                "after": r.new_value,
                "reason": r.reason,
                "by": _person(r.changed_by),
                "at": r.changed_at.isoformat(),
            }
            for r in rows
        ]})


# ── Superuser: referrals ─────────────────────────────────────────────────────


def _referral(r: Referral, *, events: bool = False) -> dict:
    out = {
        "id": str(r.id),
        "referrer": _person(r.referrer),
        "referee": _person(r.referee),
        "code": r.code,
        "programId": str(r.program_id) if r.program_id else None,
        "programName": r.rules.get("program_name", ""),
        "status": r.status,
        "source": r.source,
        "flags": r.flags or [],
        "signupIp": r.signup_ip,
        "createdAt": r.created_at.isoformat(),
        "qualifyDeadline": r.qualify_deadline.isoformat(),
        "qualifiedAt": r.qualified_at.isoformat() if r.qualified_at else None,
        "releaseAt": r.release_at.isoformat() if r.release_at else None,
        "rewardedAt": r.rewarded_at.isoformat() if r.rewarded_at else None,
        "orderId": str(r.order_id) if r.order_id else None,
        "orderNumber": r.order.order_number if r.order_id else None,
        "appointmentId": str(r.appointment_id) if r.appointment_id else None,
        "orderAmount": str(r.order_amount) if r.order_amount is not None else None,
        "currency": r.currency,
        "referrerAmount": str(r.referrer_amount),
        "refereeAmount": str(r.referee_amount),
        "reason": r.reason,
    }
    if events:
        out["rules"] = r.rules
        out["deviceId"] = r.device_id
        out["events"] = [
            {"action": e.action, "note": e.note, "by": _person(e.actor), "at": e.created_at.isoformat()}
            for e in r.events.select_related("actor")
        ]
    return out


class ReferralsView(APIView):
    permission_classes = [IsPlatformSuperuser]

    def get(self, request):
        p = request.query_params
        qs = Referral.objects.select_related("referrer", "referee", "order")
        if p.get("status"):
            qs = qs.filter(status__in=[s for s in p["status"].split(",") if s])
        if p.get("flag"):
            qs = qs.filter(flags__contains=[p["flag"]]) if _json_contains() else qs.filter(flags__icontains=p["flag"])
        if p.get("program"):
            qs = qs.filter(program_id=p["program"])
        if p.get("referrer"):
            qs = qs.filter(referrer_id=p["referrer"])
        q = (p.get("search") or "").strip()
        if q:
            match = (
                Q(code__iexact=services.normalize(q))
                | Q(referrer__phone_number__icontains=q) | Q(referee__phone_number__icontains=q)
                | Q(referrer__email__icontains=q) | Q(referee__email__icontains=q)
                | Q(referrer__first_name__icontains=q) | Q(referee__first_name__icontains=q)
            )
            if _looks_ip(q):
                match |= Q(signup_ip=q)
            qs = qs.filter(match)
        page, size = _paging(p)
        count = qs.count()
        rows = qs[(page - 1) * size: page * size]
        return Response({"results": [_referral(r) for r in rows], "count": count, "page": page, "pageSize": size})

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        referee = get_object_or_404(User, pk=data.get("refereeId"))
        referral = services.add_manually(
            referee=referee, code=str(data.get("code") or ""), actor=request.user, reason=str(data.get("reason") or "")
        )
        return Response(_referral(referral, events=True), status=201)


def _looks_ip(value: str) -> bool:
    from ipaddress import ip_address

    try:
        ip_address(value)
        return True
    except ValueError:
        return False


def _json_contains() -> bool:
    from django.db import connection

    return connection.vendor == "postgresql"


class ReferralDetailView(APIView):
    permission_classes = [IsPlatformSuperuser]

    def get(self, request, referral_id):
        r = get_object_or_404(Referral.objects.select_related("referrer", "referee", "order"), pk=referral_id)
        return Response(_referral(r, events=True))


class ReferralActionView(APIView):
    permission_classes = [IsPlatformSuperuser]
    action = ""

    def post(self, request, referral_id):
        get_object_or_404(Referral, pk=referral_id)
        data = request.data if isinstance(request.data, dict) else {}
        reason = str(data.get("reason") or "")
        if self.action == "approve":
            services.approve(referral_id, actor=request.user, reason=reason, pay_now=bool(data.get("payNow")))
        elif self.action == "reject":
            services.reject(referral_id, actor=request.user, reason=reason)
        elif self.action == "reverse":
            services.reverse(referral_id, actor=request.user, reason=reason)
        else:
            raise ValidationError({"action": "Unknown action."})
        r = Referral.objects.select_related("referrer", "referee", "order").get(pk=referral_id)
        return Response(_referral(r, events=True))


# ── Superuser: codes ─────────────────────────────────────────────────────────


def _code(c: ReferralCode) -> dict:
    return {
        "user": _person(c.user),
        "code": c.code,
        "active": c.active,
        "programId": str(c.program_id) if c.program_id else None,
        "programName": c.program.name if c.program_id else None,
        "note": c.note,
        "invited": getattr(c, "invited", None),
        "rewarded": getattr(c, "rewarded", None),
        "createdAt": c.created_at.isoformat(),
    }


class CodesView(APIView):
    permission_classes = [IsPlatformSuperuser]

    def get(self, request):
        q = (request.query_params.get("search") or "").strip()
        qs = ReferralCode.objects.select_related("user", "program").annotate(
            invited=Count("user__referrals_made", distinct=True),
            rewarded=Count("user__referrals_made", filter=Q(user__referrals_made__status=ReferralStatus.REWARDED), distinct=True),
        )
        if q:
            qs = qs.filter(
                Q(code__icontains=services.normalize(q)) | Q(user__phone_number__icontains=q)
                | Q(user__email__icontains=q) | Q(user__first_name__icontains=q) | Q(user__last_name__icontains=q)
            )
        if request.query_params.get("custom") == "1":
            qs = qs.filter(Q(program__isnull=False) | Q(active=False))
        page, size = _paging(request.query_params)
        count = qs.count()
        rows = qs.order_by("-invited", "-created_at")[(page - 1) * size: page * size]
        return Response({"results": [_code(c) for c in rows], "count": count, "page": page, "pageSize": size})


class CodeDetailView(APIView):
    permission_classes = [IsPlatformSuperuser]

    def patch(self, request, user_id):
        user = get_object_or_404(User, pk=user_id)
        row = services.code_for(user)
        data = request.data if isinstance(request.data, dict) else {}
        if "code" in data and data["code"] != row.code:
            services.set_code(row, str(data["code"] or ""))
        if "active" in data:
            row.active = bool(data["active"])
        if "programId" in data:
            pid = data["programId"]
            row.program = get_object_or_404(ReferralProgram, pk=pid) if pid else None
        if "note" in data:
            row.note = str(data["note"] or "")[:300]
        row.save()
        row = ReferralCode.objects.select_related("user", "program").get(pk=row.pk)
        return Response(_code(row))
