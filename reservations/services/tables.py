"""Floor plan tables for reservations: which are free, and which one a party gets.

A branch with bookable tables on its floor plan is booked by table. A time is
offered only when a table that suits the party (``min_party``..``max_party``)
is free for the whole stay, and the booking holds that table. Staff may give a
reservation other tables, several for a large party, including tables that are
not offered online (``bookable`` off).

A reservation made before the branch had a floor plan holds no table. While it
runs it still needs one, so it is counted as sitting at the best free table
that suits it; that keeps the branch from being booked past its tables.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from floorplans.models import Table
from reservations.models import Reservation


def plan_tables(branch) -> list[Table]:
    """Every table of the branch's floor plan, in the plan's own order."""
    return list(
        Table.objects.filter(plan__branch=branch)
        .select_related("floor", "area")
        .order_by("floor__sort_order", "floor__level", "sort_order", "code")
    )


def suits(table: Table, guests: int) -> bool:
    return table.min_party <= guests <= table.max_party


@dataclass(frozen=True)
class Held:
    """An active reservation as table availability sees it."""

    id: object
    start: datetime
    end: datetime
    guests: int
    tables: frozenset


class TableBook:
    """The branch's tables and the reservations holding them between two moments."""

    def __init__(self, branch, start: datetime, end: datetime, *, exclude_id=None, tables: list[Table] | None = None):
        # Late import: slots imports this module.
        from reservations.services.slots import ACTIVE_STATUSES

        self.tables = plan_tables(branch) if tables is None else tables
        self.rank = {t.id: i for i, t in enumerate(self.tables)}
        self.by_id = {t.id: t for t in self.tables}
        # Booking goes by table only when guests can be offered one.
        self.enabled = any(t.bookable for t in self.tables)
        self.rows: list[Held] = []
        if not self.tables:
            return
        qs = Reservation.objects.filter(
            branch=branch, status__in=ACTIVE_STATUSES, reserved_at__lt=end, ends_at__gt=start
        )
        if exclude_id:
            qs = qs.exclude(id=exclude_id)
        rows = list(qs.values_list("id", "reserved_at", "ends_at", "party_size"))
        links = defaultdict(set)
        for rid, tid in Reservation.tables.through.objects.filter(
            reservation_id__in=[r[0] for r in rows]
        ).values_list("reservation_id", "table_id"):
            links[rid].add(tid)
        self.rows = [Held(rid, s, e, guests, frozenset(links[rid])) for rid, s, e, guests in rows]

    def best_first(self, tables, guests: int) -> list[Table]:
        """The fewest empty chairs first (a table with too few chairs, offered
        through its max_party, last), then the plan's order."""
        return sorted(tables, key=lambda t: (t.seats < guests, abs(t.seats - guests), self.rank[t.id]))

    def _loose_places(self, start: datetime, end: datetime, taken: set) -> set:
        """More tables the reservations without one are counted at, at some
        moment from ``start`` to ``end``. Each sits at a ``taken`` table (one
        that is out of reach anyway) when one suits it, else at the best free
        one."""
        loose = [r for r in self.rows if not r.tables and r.start < end and r.end > start]
        if not loose:
            return set()
        placed: set = set()
        # Who is there only changes when someone arrives.
        for moment in sorted({start, *(r.start for r in loose if start < r.start < end)}):
            used = {
                tid for r in self.rows if r.tables and r.start <= moment < r.end for tid in r.tables
            }
            here = sorted((r for r in loose if r.start <= moment < r.end), key=lambda r: -r.guests)
            for row in here:
                pool = [t for t in self.tables if t.bookable and suits(t, row.guests) and t.id not in used]
                if not pool:
                    continue
                spare = [t for t in pool if t.id in taken]
                table = self.best_first(spare or pool, row.guests)[0]
                used.add(table.id)
                if not spare:
                    placed.add(table.id)
        return placed

    def held_between(self, start: datetime, end: datetime) -> set:
        """Tables some other reservation holds at some moment from ``start`` to ``end``."""
        return {tid for r in self.rows if r.tables and r.start < end and r.end > start for tid in r.tables}

    def free(self, start: datetime, end: datetime, guests: int, *, online: bool = True) -> list[Table]:
        """Tables that suit ``guests`` and are free from ``start`` to ``end``,
        best first. ``online``: only the ones guests may be offered."""
        held = self.held_between(start, end)
        held |= self._loose_places(start, end, held)
        return self.best_first(
            [t for t in self.tables if (t.bookable or not online) and suits(t, guests) and t.id not in held],
            guests,
        )

    def all_free(self, table_ids, start: datetime, end: datetime) -> bool:
        """Whether none of these tables is held from ``start`` to ``end``."""
        held = self.held_between(start, end)
        held |= self._loose_places(start, end, held)
        return not set(table_ids) & held

    def pick(self, start: datetime, end: datetime, guests: int, *, prefer=None, online: bool = True) -> Table | None:
        """The table a party gets: ``prefer`` when it is free and suits them,
        else the best free one; None when there is none."""
        free = self.free(start, end, guests, online=online)
        if prefer is not None:
            return next((t for t in free if t.id == prefer), None)
        return free[0] if free else None

    def free_until(self, table_ids, start: datetime, limit: datetime) -> datetime:
        """The latest end (up to ``limit``) these tables stay free from ``start``."""
        ids = set(table_ids)
        ends = [limit]
        for r in self.rows:
            if r.tables & ids and r.end > start:
                ends.append(max(r.start, start))
        return min(ends)


def table_rows(reservation) -> list[dict]:
    """The tables a reservation holds, for the API."""
    return [
        {
            "id": t.id,
            "code": t.code,
            "name": t.name,
            "seats": t.seats,
            "floor_name": t.floor.name,
            "area_name": t.area.name if t.area_id else "",
        }
        for t in sorted(reservation.tables.all(), key=lambda t: t.code.lower())
    ]


def reseat(reservation_ids) -> None:
    """Give these reservations (whose table was removed from the floor plan)
    another free table that suits them, when there is one."""
    from reservations.services.slots import ACTIVE_STATUSES

    rows = (
        Reservation.objects.filter(id__in=list(reservation_ids), status__in=ACTIVE_STATUSES)
        .select_related("branch")
        .order_by("reserved_at")
    )
    for reservation in rows:
        if reservation.tables.exists():
            continue
        book = TableBook(reservation.branch, reservation.reserved_at, reservation.ends_at, exclude_id=reservation.id)
        table = book.pick(reservation.reserved_at, reservation.ends_at, reservation.party_size)
        if table is not None:
            reservation.tables.set([table])
