"""What PostgreSQL itself refuses, whatever the code does:

* changing or deleting a move, a lot link or a finding;
* changing or deleting a posted document, or adding a move to it;
* leaving a move whose document was never posted;
* a transfer that does not add up to nothing, in quantity and in value;
* a reversal that is not the exact opposite of its document;
* rows that mix two businesses, or a lot with another item;
* changing the unit, currency, company or pool under existing moves.
"""
from django.db import migrations

from bizcore.db import append_only, postgres

TABLES = ("stock_move", "stock_lot_link", "stock_discrepancy_finding")

FORWARD = "".join(append_only(t) for t in TABLES) + """
create function stock_refuse(why text) returns void language plpgsql as $$
begin raise exception '%', why using errcode = 'restrict_violation'; end $$;

create function stock_move_check() returns trigger language plpgsql as $$
declare d record; s record; i record;
begin
  select tenant_id, status into d from stock_document where id = new.document_id;
  if d.status <> 'draft' then perform stock_refuse('a posted document takes no more moves'); end if;
  select tenant_id, pool_id into s from stock_site where id = new.site_id;
  select tenant_id into i from stock_item where id = new.item_id;
  if s.tenant_id <> d.tenant_id or i.tenant_id <> d.tenant_id then
    perform stock_refuse('a move cannot mix two businesses'); end if;
  if s.pool_id <> new.pool_id then perform stock_refuse('the site is valued in another pool'); end if;
  if not exists (select 1 from stock_location where id = new.location_id and site_id = new.site_id) then
    perform stock_refuse('the location is at another site'); end if;
  if new.lot_id is not null and not exists (select 1 from stock_lot where id = new.lot_id and item_id = new.item_id) then
    perform stock_refuse('the lot is of another item'); end if;
  return new;
end $$;
create trigger stock_move_check before insert on stock_move for each row execute function stock_move_check();

create function stock_move_posted() returns trigger language plpgsql as $$
begin
  if not exists (select 1 from stock_document where id = new.document_id and status = 'posted') then
    perform stock_refuse('moves belong to a posted document'); end if;
  return null;
end $$;
create constraint trigger stock_move_posted after insert on stock_move
  deferrable initially deferred for each row execute function stock_move_posted();

create function stock_document_check() returns trigger language plpgsql as $$
begin
  if tg_op = 'INSERT' then
    if new.status <> 'draft' then perform stock_refuse('a document starts as a draft'); end if;
    if not exists (select 1 from stock_site where id = new.site_id and tenant_id = new.tenant_id) then
      perform stock_refuse('the site is of another business'); end if;
    if new.reverses_id is not null and not exists (
      select 1 from stock_document where id = new.reverses_id and tenant_id = new.tenant_id
        and site_id = new.site_id and status = 'posted' and type <> 'reversal') then
      perform stock_refuse('only a posted document can be reversed'); end if;
    return new;
  end if;
  if old.status = 'posted' then perform stock_refuse('a posted document is never changed or deleted'); end if;
  if tg_op = 'DELETE' then return old; end if;
  if (new.tenant_id, new.site_id, new.type) is distinct from (old.tenant_id, old.site_id, old.type)
     or new.reverses_id is distinct from old.reverses_id then
    perform stock_refuse('a document stays what it was started as'); end if;
  if new.status = 'posted' then
    if not exists (select 1 from stock_move where document_id = new.id) then
      perform stock_refuse('a posted document has moves'); end if;
    if new.type = 'internal_transfer' and exists (
      select 1 from stock_move where document_id = new.id group by pool_id, item_id, lot_id
      having sum(qty) <> 0 or sum(value) <> 0) then
      perform stock_refuse('a transfer adds up to nothing'); end if;
    if new.type = 'reversal' and exists (
      select 1 from (select * from stock_move where document_id = new.id) r
      full join (select * from stock_move where document_id = new.reverses_id) o on r.reverses_id = o.id
      where r.id is null or o.id is null or r.qty <> -o.qty or r.value <> -o.value or r.kind <> o.kind
        or r.item_id <> o.item_id or r.location_id <> o.location_id or r.lot_id is distinct from o.lot_id) then
      perform stock_refuse('a reversal undoes its document exactly'); end if;
  end if;
  return new;
end $$;
create trigger stock_document_check before insert or update or delete on stock_document
  for each row execute function stock_document_check();

create function stock_scope_check() returns trigger language plpgsql as $$
begin
  if tg_table_name = 'stock_valuation_pool' then
    if not exists (select 1 from biz_legal_entity where id = new.legal_entity_id and tenant_id = new.tenant_id) then
      perform stock_refuse('the company is of another business'); end if;
    if tg_op = 'UPDATE' and (new.tenant_id, new.legal_entity_id, new.currency, new.method)
       is distinct from (old.tenant_id, old.legal_entity_id, old.currency, old.method)
       and exists (select 1 from stock_move where pool_id = old.id) then
      perform stock_refuse('a pool with moves keeps its company, currency and method'); end if;
  elsif tg_table_name = 'stock_site' then
    if not exists (select 1 from stock_valuation_pool where id = new.pool_id and tenant_id = new.tenant_id)
       or (new.branch_id is not null
           and not exists (select 1 from branch where id = new.branch_id and tenant_id = new.tenant_id)) then
      perform stock_refuse('the pool or branch is of another business'); end if;
    if tg_op = 'UPDATE' and ((new.tenant_id, new.pool_id, new.kind) is distinct from (old.tenant_id, old.pool_id, old.kind)
       or new.branch_id is distinct from old.branch_id)
       and exists (select 1 from stock_move where site_id = old.id) then
      perform stock_refuse('a site with moves keeps its pool and branch'); end if;
  elsif tg_table_name = 'stock_location' then
    if tg_op = 'UPDATE' and new.site_id <> old.site_id then perform stock_refuse('a location stays at its site'); end if;
    if new.parent_id is not null and (new.parent_id = new.id or not exists (
       select 1 from stock_location where id = new.parent_id and site_id = new.site_id)) then
      perform stock_refuse('the parent location is at another site'); end if;
  elsif tg_table_name = 'stock_item' then
    if (new.tenant_id, new.base_unit) is distinct from (old.tenant_id, old.base_unit)
       and exists (select 1 from stock_move where item_id = old.id) then
      perform stock_refuse('an item with moves keeps its unit'); end if;
  elsif tg_table_name = 'stock_lot' then
    if new.item_id <> old.item_id then perform stock_refuse('a lot stays with its item'); end if;
  elsif tg_table_name = 'stock_site_access' then
    if not exists (
      select 1 from stock_site s join staff_assignment a on a.id = new.assignment_id
      join staff_membership m on m.id = a.membership_id
      where s.id = new.site_id and s.kind = 'central' and m.tenant_id = s.tenant_id) then
      perform stock_refuse('access is given to the same business''s staff, at a central store'); end if;
  elsif tg_table_name = 'stock_lot_link' then
    if (select count(distinct i.tenant_id) from stock_lot l join stock_item i on i.id = l.item_id
        where l.id in (new.parent_id, new.child_id)) <> 1
       or not exists (select 1 from stock_document d join stock_lot l on l.id = new.child_id
                      join stock_item i on i.id = l.item_id
                      where d.id = new.document_id and d.tenant_id = i.tenant_id) then
      perform stock_refuse('linked lots are of one business'); end if;
  end if;
  return new;
end $$;
create trigger stock_scope before insert or update on stock_valuation_pool for each row execute function stock_scope_check();
create trigger stock_scope before insert or update on stock_site for each row execute function stock_scope_check();
create trigger stock_scope before insert or update on stock_location for each row execute function stock_scope_check();
create trigger stock_scope before update on stock_item for each row execute function stock_scope_check();
create trigger stock_scope before update on stock_lot for each row execute function stock_scope_check();
create trigger stock_scope before insert or update on stock_site_access for each row execute function stock_scope_check();
create trigger stock_scope before insert on stock_lot_link for each row execute function stock_scope_check();
"""

BACKWARD = "".join(
    f"drop trigger stock_scope on {t};" for t in (
        "stock_valuation_pool", "stock_site", "stock_location", "stock_item", "stock_lot", "stock_site_access",
        "stock_lot_link")
) + """
drop trigger stock_document_check on stock_document;
drop trigger stock_move_posted on stock_move;
drop trigger stock_move_check on stock_move;
drop function stock_scope_check(); drop function stock_document_check();
drop function stock_move_posted(); drop function stock_move_check(); drop function stock_refuse(text);
""" + "".join(f"drop trigger {t}_append_only on {t};" for t in TABLES)


class Migration(migrations.Migration):
    dependencies = [("inventory", "0001_initial"), ("bizcore", "0002_database_rules"),
                    ("tenants", "0037_branch_address_lines"), ("access", "0022_inventory_roles")]

    operations = [postgres(FORWARD, BACKWARD)]
