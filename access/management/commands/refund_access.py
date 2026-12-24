"""List who can give refunds or cancel orders, at which branch and why; record a
decision about refunds. Needs the table of migration 0023.

    manage.py refund_access [--tenant ID] [--json]          reads only
    manage.py refund_access --allow MEMBER/BRANCH ... --refuse MEMBER ... --by EMAIL_OR_PHONE
    manage.py refund_access --rest refuse --by EMAIL_OR_PHONE

A person with several open branches is decided in one go: what is not allowed for
them has to be refused (MEMBER/BRANCH, or MEMBER for all the rest of theirs)."""
from dataclasses import asdict
import json

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from rest_framework.exceptions import APIException

from access.models import Permission, PermissionAuditAction, PermissionOverride, StaffMembership
from access.services import branch_permission_bll, grant_scope, refund_access
from access.services.permission_audit_bll import permission_audit_bll
from access.services.permission_override_bll import permission_override_bll
from accounts.models import User


class Command(BaseCommand):
    help = "List who can give refunds or cancel orders, where and why. Changes nothing without --allow, --refuse or --rest."

    def add_arguments(self, parser):
        parser.add_argument("--tenant", help="Only this business (id).")
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--allow", nargs="+", default=[], metavar="MEMBER/BRANCH")
        parser.add_argument("--refuse", nargs="+", default=[], metavar="MEMBER[/BRANCH]")
        parser.add_argument("--rest", choices=["refuse"], help="Everyone still undecided.")
        parser.add_argument("--by", help="Email or phone number of the owner or superuser who decided.")

    def handle(self, *args, **o):
        rows = refund_access.people(o["tenant"])
        if o["allow"] or o["refuse"] or o["rest"]:
            self.decide([r for r in rows if r.undecided], o)
            rows = refund_access.people(o["tenant"])
        if o["json"]:
            self.stdout.write(json.dumps([asdict(r) for r in rows], ensure_ascii=False, indent=2))
            return
        self.stdout.write("refund | cancel | business | person | branch | source | role | role status | member | given by | "
                          "given on | ends on | reason | notes | id for a decision")
        for r in rows:
            notes = " ".join(n for n, on in (("INDIRECT", r.indirect), ("UNDECIDED", r.undecided)) if on) or "-"
            key = "/".join(x for x in (r.membership_id, r.branch_id) if x) or "-"
            cancel = "-" if r.can_cancel is None else "yes" if r.can_cancel else "no"
            self.stdout.write(" | ".join(x or "-" for x in (
                "yes" if r.can_refund else "no", cancel, r.business, r.person, r.branch, r.source, r.role, r.role_status,
                r.member_status, r.given_by, r.given_on, r.ends_on, r.reason, notes, key)))
        able = {(r.membership_id or r.person, r.branch) for r in rows if r.can_refund}
        only = {(r.membership_id, r.branch) for r in rows if r.can_cancel and not r.can_refund} - able
        indirect = sum(r.indirect for r in rows if r.source != "cancel_only")
        self.stdout.write(f"{len(able)} can give refunds (person and branch); {indirect} not given by an "
                          f"owner or superuser; {len({r.membership_id for r in rows if r.undecided})} people undecided.")
        self.stdout.write(f"{len(only)} can cancel orders but not give refunds (person and branch): until migration 0024 and "
                          "the version that goes with it, cancelling gives wallet money back all the same.")

    @transaction.atomic
    def decide(self, rows, o):
        who = User.objects.filter(Q(email__iexact=o["by"]) | Q(phone_number=o["by"])).first() if o["by"] else None
        if who is None:
            raise CommandError("--by: the email or phone number of the owner or superuser who decided.")
        places: dict[str, set] = {}
        for r in rows:
            places.setdefault(r.membership_id, set()).add(r.branch_id)
        allowed, refused = self.read(o["allow"], places, True), self.read(o["refuse"], places, False)
        members = set(places) if o["rest"] else set(allowed) | set(refused)
        names = {r.membership_id: r.person for r in rows}
        for m in StaffMembership.objects.filter(pk__in=members).order_by("created_at"):
            key = str(m.pk)
            yes, no = allowed.get(key, set()), refused.get(key, set())
            if yes & no:
                raise CommandError(f"The same branch is in --allow and --refuse: {names[key]}")
            left = set() if o["rest"] or None in no else places[key] - yes - no
            if left:
                raise CommandError(f"{names[key]} ({key}) can also refund at: {', '.join(map(str, left))}. Allow or refuse that too.")
            if not grant_scope.is_at_the_top(who.pk, m.tenant_id):
                raise CommandError(f"{o['by']} is neither the owner of that business nor a superuser.")
            try:
                self.record(m, yes, places[key] - yes, who)
            except (APIException, ValidationError) as exc:
                raise CommandError(f"{names[key]} ({key}): {getattr(exc, 'detail', exc)}") from exc

    @staticmethod
    def read(keys, places, needs_branch) -> dict[str, set]:
        chosen: dict[str, set] = {}
        for key in keys:
            member, _, branch = key.partition("/")
            if member not in places or (branch and branch not in places[member]):
                raise CommandError(f"Not waiting for a decision: {key}")
            if needs_branch and not branch:
                raise CommandError(f"--allow needs the branch: {key}/BRANCH")
            chosen.setdefault(member, set()).add(branch or None)
        return chosen

    @staticmethod
    def record(m, branches, others, who):
        """Branches by name, or a refusal when none is left."""
        for branch_id in sorted(branches):
            branch_permission_bll.give(tenant_id=m.tenant_id, membership_id=m.pk, branch_id=branch_id,
                                       slug=refund_access.REFUND, actor_id=who.pk)
        if branches:
            for branch_id in sorted(others):
                permission_audit_bll.record(
                    action=PermissionAuditAction.BRANCH_PERMISSION_ENDED, tenant_id=m.tenant_id, actor_id=who.pk,
                    membership_id=m.pk, metadata={"permission_slug": refund_access.REFUND, "branch_id": branch_id,
                                                  "target_user": str(m.user_id), "reason": "not kept at this branch"})
            return
        old = PermissionOverride.objects.filter(membership=m, permission__slug=refund_access.REFUND).first()
        if old is not None:
            permission_override_bll.update_override(
                tenant_id=m.tenant_id, override_id=old.pk, effect="deny", actor_id=who.pk)
        else:
            permission_override_bll.create_override(
                tenant_id=m.tenant_id, membership_id=m.pk, effect="deny", created_by_id=who.pk,
                permission_id=Permission.objects.get(slug=refund_access.REFUND).pk)
