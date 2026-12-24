"""What was asked for and answered can no longer be rewritten in the database:

* a request keeps its content, starts as waiting, and moves only forward:
  waiting > approved, rejected or withdrawn; approved > used or withdrawn;
* it is approved only with enough approvals, rejected only with a rejection;
* a decision is only added to a waiting request, and says openly when it is
  the asker's own;
* requests are not deleted; a request key gets its result once.
"""
from django.db import migrations

from bizcore.db import postgres

FORWARD = """
create function biz_refuse(why text) returns void language plpgsql as $$
begin raise exception '%', why using errcode = 'restrict_violation'; end $$;

create function biz_approval_request_check() returns trigger language plpgsql as $$
begin
  if tg_op = 'DELETE' then perform biz_refuse('an approval request is never deleted'); end if;
  if tg_op = 'INSERT' then
    if new.status <> 'pending' then perform biz_refuse('an approval request starts as waiting'); end if;
    return new;
  end if;
  if (to_jsonb(new) - 'status' - 'closed_at') is distinct from (to_jsonb(old) - 'status' - 'closed_at') then
    perform biz_refuse('what was asked for never changes'); end if;
  if new.status = old.status then
    if new.closed_at is distinct from old.closed_at then perform biz_refuse('a closed request stays closed'); end if;
    return new;
  end if;
  if not ((old.status = 'pending' and new.status in ('approved', 'rejected', 'cancelled'))
       or (old.status = 'approved' and new.status in ('used', 'cancelled'))) then
    perform biz_refuse('an approval request only moves forward'); end if;
  if new.status = 'approved' and new.required_count > (
     select count(*) from biz_approval_decision where request_id = new.id and approved) then
    perform biz_refuse('approved needs enough approvals'); end if;
  if new.status = 'rejected' and not exists (
     select 1 from biz_approval_decision where request_id = new.id and not approved) then
    perform biz_refuse('rejected needs a rejection'); end if;
  return new;
end $$;
create trigger biz_approval_request_check before insert or update or delete on biz_approval_request
  for each row execute function biz_approval_request_check();

create function biz_approval_decision_check() returns trigger language plpgsql as $$
declare r record;
begin
  select status, requested_by_id into r from biz_approval_request where id = new.request_id for share;
  if r.status <> 'pending' then perform biz_refuse('a decided request takes no more answers'); end if;
  if new.own_request <> (new.user_id = r.requested_by_id) then
    perform biz_refuse('an answer to one''s own request says so'); end if;
  return new;
end $$;
create trigger biz_approval_decision_check before insert on biz_approval_decision
  for each row execute function biz_approval_decision_check();

create function biz_request_key_check() returns trigger language plpgsql as $$
begin
  if old.result_id <> '' or (to_jsonb(new) - 'result_id') is distinct from (to_jsonb(old) - 'result_id') then
    perform biz_refuse('a request key keeps its result'); end if;
  return new;
end $$;
create trigger biz_request_key_check before update on biz_request_key
  for each row execute function biz_request_key_check();
"""

BACKWARD = """
drop trigger biz_request_key_check on biz_request_key;
drop trigger biz_approval_decision_check on biz_approval_decision;
drop trigger biz_approval_request_check on biz_approval_request;
drop function biz_request_key_check(); drop function biz_approval_decision_check();
drop function biz_approval_request_check(); drop function biz_refuse(text);
"""


class Migration(migrations.Migration):
    dependencies = [("bizcore", "0002_database_rules")]

    operations = [postgres(FORWARD, BACKWARD)]
