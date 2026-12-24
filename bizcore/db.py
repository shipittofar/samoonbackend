"""Rules kept by PostgreSQL itself, for the day the code has a mistake.

SQLite (some developers' quick runs) has no such triggers; there only the
models' own checks apply. Production and CI are PostgreSQL 17.
"""
from django.db import connection, migrations

APPEND_ONLY = """
create or replace function biz_append_only() returns trigger language plpgsql as $$
begin
  raise exception '% rows are never changed or deleted', tg_table_name using errcode = 'restrict_violation';
end $$;
"""


def append_only(table: str) -> str:
    return (
        f"create trigger {table}_append_only before update or delete on {table} "
        f"for each row execute function biz_append_only();"
    )


def postgres(forward: str, backward: str) -> migrations.RunPython:
    def run(sql):
        def inner(apps, schema_editor):
            if schema_editor.connection.vendor == "postgresql":
                with schema_editor.connection.cursor() as cursor:
                    cursor.execute(sql)

        return inner

    return migrations.RunPython(run(forward), run(backward))


def function_of(sql: str, name: str) -> str:
    """One function out of an earlier migration's SQL, to put it back as it was."""
    start = sql.index(f"create function {name}()")
    end = sql.index("end $$;", start) + len("end $$;")
    return sql[start:end].replace("create function", "create or replace function", 1)


def hold(table: str, ids) -> None:
    """Keep these rows as they are until the transaction ends. Many may hold a
    row at once; whoever wants to change it waits, and a change that is under way
    is waited for. Always in id order, so two callers cannot block each other."""
    ids = list(ids)
    if ids and connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(f"select 1 from {table} where id = any(%s) order by id for share", [ids])
