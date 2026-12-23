"""Run every backend test on PostgreSQL 17 and fail only on NEW failures.

    python scripts/run_tests.py                 # everything, in parallel
    python scripts/run_tests.py inventory       # some apps
    python scripts/run_tests.py --save-known    # rewrite the list of known failures

Needs a PostgreSQL 17 server on this machine that may be thrown away
(TEST_PG_HOST / TEST_PG_PORT / TEST_PG_USER / TEST_PG_PASSWORD). The migrations
run once into a template database; each group of apps then gets its own copy, so
groups run side by side without seeing each other.

``scripts/known_test_failures.txt`` lists tests that failed before this runner
existed. They still run and are reported; they are not hidden or skipped. A
test that fails and is not in the list fails the run.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
KNOWN = ROOT / "scripts" / "known_test_failures.txt"
MANAGE = [sys.executable, "manage.py"]
SETTINGS = "--settings=SmartRestaurant.pg_test_settings"
HOSTS = ("127.0.0.1", "localhost", "::1")
# The slowest apps get a process of their own; the rest share one.
GROUPS = (
    ("tenants",),
    ("access", "platform_settings", "monitoring"),
    ("menu", "orders", "analytics", "wallet", "settlement", "loyalty"),
    ("inventory", "bizcore", "accounts", "reservations", "floorplans", "appointments", "notifications", "referrals", "search_history", "geo"),
)
# Fails only at some hours of the day (it books for "today" near midnight).
CLOCK = {"orders.tests.test_live_board.LiveBoardTests.test_todays_reservations_and_waitlist"}
BAD = re.compile(r"^(?:ERROR|FAIL): (\S+) \((\S+?)\)", re.M)
RAN = re.compile(r"^Ran (\d+) tests? in", re.M)


def test_apps() -> list[str]:
    """Apps that have tests, found on disk so that a new app is never forgotten."""
    return sorted({p.parent.name for p in ROOT.glob("*/tests*") if p.name in ("tests", "tests.py")
                   and (p.parent / "apps.py").exists()})


def groups(apps: list[str]) -> list[list[str]]:
    made = [[a for a in g if a in apps] for g in GROUPS]
    known = {a for g in GROUPS for a in g}
    made.append([a for a in apps if a not in known])
    return [g for g in made if g]


def server() -> psycopg.Connection:
    host = os.environ.get("TEST_PG_HOST", "127.0.0.1")
    if host not in HOSTS:
        sys.exit("Refusing: tests only run against a PostgreSQL server on this machine.")
    con = psycopg.connect(
        host=host, port=os.environ.get("TEST_PG_PORT", "5432"), dbname="postgres",
        user=os.environ.get("TEST_PG_USER", "postgres"), password=os.environ.get("TEST_PG_PASSWORD") or None,
        autocommit=True,
    )
    major = con.info.server_version // 10000
    if major != 17:
        sys.exit(f"Refusing: production runs PostgreSQL 17, this server is {major}.")
    return con


def child(name: str) -> dict:
    # Some tests start "python" themselves; it must be this one.
    path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"
    return {**os.environ, "PATH": path, "TEST_PG_NAME": name, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    save = "--save-known" in sys.argv
    if save and args:
        sys.exit("--save-known needs the whole suite.")
    started, prefix, con = time.time(), f"test_run{os.getpid()}", server()
    template, logs = f"{prefix}_tpl", Path(tempfile.mkdtemp(prefix="samoon-tests-"))
    parts = groups(args or test_apps())
    names = [f"{prefix}_{i}" for i in range(len(parts))]
    try:
        con.execute(f'create database "{template}"')
        made = subprocess.run(
            # One small test: Django then prepares the database exactly as for every
            # test run (the city data, for example, is only loaded outside tests).
            [*MANAGE, "test", "access.tests.test_rbac_seed", SETTINGS, "--keepdb", "--noinput"],
            cwd=ROOT, env=child(template), capture_output=True, text=True, encoding="utf-8",
        )
        if made.returncode:
            print(made.stdout[-3000:], made.stderr[-6000:])
            print("An empty database could not be prepared (migrations, or the role list test).")
            return 1
        print(f"migrated an empty database in {time.time() - started:.0f}s; logs in {logs}", flush=True)
        for name in names:
            con.execute(f'create database "{name}" template "{template}"')
        running = []
        for name, apps in zip(names, parts):
            log = open(logs / f"{name}.log", "w", encoding="utf-8")
            running.append((apps, log, subprocess.Popen(
                [*MANAGE, "test", *apps, SETTINGS, "--keepdb", "--noinput"],
                cwd=ROOT, env=child(name), stdout=log, stderr=subprocess.STDOUT)))
        bad, total, broken = set(), 0, []
        for apps, log, proc in running:
            code = proc.wait()
            log.close()
            text = Path(log.name).read_text(encoding="utf-8", errors="replace")
            found, ran = {m[1] if m[1].endswith(m[0]) else f"{m[1]}.{m[0]}" for m in BAD.findall(text)}, RAN.search(text)
            bad |= found
            total += int(ran[1]) if ran else 0
            print(f"  {' '.join(apps)}: {ran[1] if ran else '?'} tests, {len(found)} failed")
            # Finished badly without naming a test (crash, import error): never a pass.
            if not ran or (code and not found):
                broken.append(log.name)
    finally:
        for name in (*names, template):
            con.execute(f'drop database if exists "{name}" with (force)')
    if save:
        old = KNOWN.read_text(encoding="utf-8").splitlines() if KNOWN.exists() else []
        notes = [line for line in old if line.startswith("#")]
        KNOWN.write_text("".join(f"{t}\n" for t in [*notes, *sorted(bad - CLOCK)]), encoding="utf-8")
    if not KNOWN.exists():
        sys.exit(f"{KNOWN} is missing.")
    known = {line.partition("#")[0].strip() for line in KNOWN.read_text(encoding="utf-8").splitlines()} - {""}
    known_clock = CLOCK - known
    known |= CLOCK
    new = sorted(bad - known)
    print(f"{total} tests in {time.time() - started:.0f}s: {total - len(bad)} not failing, "
          f"{len(bad & known)} known failures, {len(new)} new failures")
    for test in new:
        print("  NEW", test)
    if not args:
        for test in sorted(known - known_clock - bad):
            print("  no longer fails (take it off the list):", test)
    for log in broken:
        print("  did not finish:", log)
    return 1 if new or broken else 0


if __name__ == "__main__":
    sys.exit(main())
