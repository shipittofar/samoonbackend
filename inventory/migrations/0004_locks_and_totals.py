"""More that PostgreSQL itself refuses:

* a move and a change of its unit, pool, currency or company at the same moment:
  one waits for the other, and the later one sees what the first did;
* a move slipped into a document that is being posted right now;
* a total that does not follow from the moves. A change must equal the moves of
  the document being posted, or bring the total to the sum of all moves
  (rebuilding);
* a difference that is rewritten, deleted, or does not match its findings;
* a review of something that does not wait for one, or a second review.
"""
from importlib import import_module

from django.db import migrations

from bizcore.db import append_only, function_of, postgres

EARLIER = import_module("inventory.migrations.0002_database_rules").FORWARD
MOVE_CHECK = function_of(EARLIER, "stock_move_check")


def with_locks(sql: str) -> str:
    """The same check, reading its rows under a shared lock."""
    for old, new in (
        ("from stock_document where id = new.document_id;", "from stock_document where id = new.document_id for share;"),
        ("from stock_site where id = new.site_id;", "from stock_site where id = new.site_id for share;"),
        ("from stock_item where id = new.item_id;", "from stock_item where id = new.item_id for share;\n"
         "  perform 1 from stock_valuation_pool where id = new.pool_id for share;"),
    ):
        if sql.count(old) != 1:
            raise RuntimeError(f"stock_move_check is not as expected: {old}")
        sql = sql.replace(old, new)
    return sql


FORWARD = with_locks(MOVE_CHECK) + append_only("stock_review") + """
create function stock_review_check() returns trigger language plpgsql as $$
declare d record;
begin
  select status, needs_review, posted_by_id into d from stock_document where id = new.document_id;
  if d.status <> 'posted' or not d.needs_review then perform stock_refuse('this document waits for no review'); end if;
  if new.own_document <> (new.reviewed_by_id = d.posted_by_id) then
    perform stock_refuse('a review of one''s own document says so'); end if;
  return new;
end $$;
create trigger stock_review_check before insert on stock_review for each row execute function stock_review_check();

create function stock_cost_check() returns trigger language plpgsql as $$
declare q numeric; v numeric;
begin
  if tg_op = 'DELETE' then perform stock_refuse('a total is not deleted'); end if;
  if tg_op = 'INSERT' then
    q := 0; v := 0;
  else
    if (new.pool_id, new.item_id) is distinct from (old.pool_id, old.item_id) then
      perform stock_refuse('a total stays with its item'); end if;
    q := old.qty; v := old.value;
  end if;
  if (new.qty, new.value) = (q, v) then return new; end if;
  if (new.qty - q, new.value - v) = (
     select coalesce(sum(m.qty), 0), coalesce(sum(m.value), 0) from stock_document d
     join stock_move m on m.document_id = d.id
     where d.status = 'draft' and m.pool_id = new.pool_id and m.item_id = new.item_id) then return new; end if;
  if (new.qty, new.value) = (
     select coalesce(sum(qty), 0), coalesce(sum(value), 0) from stock_move
     where pool_id = new.pool_id and item_id = new.item_id) then return new; end if;
  perform stock_refuse('a total follows from the moves');
  return null;
end $$;
create trigger stock_cost_check before insert or update or delete on stock_cost
  for each row execute function stock_cost_check();

create function stock_balance_check() returns trigger language plpgsql as $$
declare q numeric := 0;
begin
  if tg_op = 'DELETE' then perform stock_refuse('a total is not deleted'); end if;
  if tg_op = 'UPDATE' then
    if (new.location_id, new.item_id) is distinct from (old.location_id, old.item_id)
       or new.lot_id is distinct from old.lot_id then
      perform stock_refuse('a total stays with its item'); end if;
    q := old.qty;
  end if;
  if new.qty = q then return new; end if;
  if new.qty - q = (
     select coalesce(sum(m.qty), 0) from stock_document d join stock_move m on m.document_id = d.id
     where d.status = 'draft' and m.location_id = new.location_id and m.item_id = new.item_id
       and m.lot_id is not distinct from new.lot_id) then return new; end if;
  if new.qty = (
     select coalesce(sum(qty), 0) from stock_move where location_id = new.location_id and item_id = new.item_id
       and lot_id is not distinct from new.lot_id) then return new; end if;
  perform stock_refuse('a total follows from the moves');
  return null;
end $$;
create trigger stock_balance_check before insert or update or delete on stock_balance
  for each row execute function stock_balance_check();

create function stock_discrepancy_left(which uuid) returns numeric language sql stable as $$
  select d.qty - coalesce((
    select sum(f.qty) from stock_discrepancy_finding f where f.discrepancy_id = d.id and f.finding <> 'withdrawn'
      and not exists (select 1 from stock_discrepancy_finding w where w.withdraws_id = f.id)), 0)
  from stock_discrepancy d where d.id = which $$;

create function stock_discrepancy_check() returns trigger language plpgsql as $$
begin
  if tg_op = 'DELETE' then perform stock_refuse('a difference is never deleted'); end if;
  if tg_op = 'INSERT' then
    if new.unexplained_qty <> new.qty or new.status <> 'open' or not exists (
       select 1 from stock_move where id = new.move_id and site_id = new.site_id and qty = new.qty
         and kind = 'count_difference') then
      perform stock_refuse('a difference starts unexplained, as the count found it'); end if;
    return new;
  end if;
  if (to_jsonb(new) - 'status' - 'unexplained_qty') is distinct from (to_jsonb(old) - 'status' - 'unexplained_qty') then
    perform stock_refuse('a difference stays as the count found it'); end if;
  if new.unexplained_qty <> stock_discrepancy_left(new.id)
     or (new.status = 'open') <> (new.unexplained_qty <> 0) then
    perform stock_refuse('only findings explain a difference'); end if;
  return new;
end $$;
create trigger stock_discrepancy_check before insert or update or delete on stock_discrepancy
  for each row execute function stock_discrepancy_check();

create function stock_finding_counted() returns trigger language plpgsql as $$
begin
  if (select unexplained_qty from stock_discrepancy where id = new.discrepancy_id)
     <> stock_discrepancy_left(new.discrepancy_id) then
    perform stock_refuse('a finding changes what is left unexplained'); end if;
  return null;
end $$;
create constraint trigger stock_finding_counted after insert on stock_discrepancy_finding
  deferrable initially deferred for each row execute function stock_finding_counted();
"""

BACKWARD = """
drop trigger stock_finding_counted on stock_discrepancy_finding;
drop trigger stock_discrepancy_check on stock_discrepancy;
drop trigger stock_balance_check on stock_balance;
drop trigger stock_cost_check on stock_cost;
drop trigger stock_review_check on stock_review;
drop trigger stock_review_append_only on stock_review;
drop function stock_finding_counted(); drop function stock_discrepancy_check();
drop function stock_discrepancy_left(uuid); drop function stock_balance_check();
drop function stock_cost_check(); drop function stock_review_check();
""" + MOVE_CHECK


class Migration(migrations.Migration):
    dependencies = [("inventory", "0003_reviews_and_drafts"), ("bizcore", "0003_approval_rules")]

    operations = [postgres(FORWARD, BACKWARD)]
