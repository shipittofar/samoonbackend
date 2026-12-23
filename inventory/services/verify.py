"""Do the totals still equal the moves? Reads only; changes nothing."""
from django.db.models import Sum

from inventory.models import StockBalance, StockCost, StockMove


def problems(tenant_id=None) -> list[str]:
    moves, balances, costs = StockMove.objects.order_by(), StockBalance.objects.all(), StockCost.objects.all()
    if tenant_id:
        moves = moves.filter(pool__tenant_id=tenant_id)
        balances = balances.filter(location__site__tenant_id=tenant_id)
        costs = costs.filter(pool__tenant_id=tenant_id)
    found = []

    def compare(what, wanted, have):
        for key in sorted(set(wanted) | set(have), key=str):
            if wanted.get(key, 0) != have.get(key, 0):
                found.append(f"{what} {key}: moves say {wanted.get(key, 0)}, total says {have.get(key, 0)}")

    place = ("location_id", "item_id", "lot_id")
    compare("quantity", {tuple(r[k] for k in place): r["n"] for r in moves.values(*place).annotate(n=Sum("qty"))},
            {(b.location_id, b.item_id, b.lot_id): b.qty for b in balances.iterator()})
    in_pool = moves.values("pool_id", "item_id").annotate(n=Sum("qty"), v=Sum("value"))
    compare("pool quantity", {(r["pool_id"], r["item_id"]): r["n"] for r in in_pool},
            {(c.pool_id, c.item_id): c.qty for c in costs.iterator()})
    compare("pool value", {(r["pool_id"], r["item_id"]): r["v"] for r in in_pool},
            {(c.pool_id, c.item_id): c.value for c in costs.iterator()})
    return found
