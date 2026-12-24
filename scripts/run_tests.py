"""Run every backend test on PostgreSQL 17.2 and fail on anything unexpected.

    python scripts/run_tests.py                     # everything, in parallel
    python scripts/run_tests.py inventory           # some apps
    python scripts/run_tests.py --report DIR        # keep the report and logs there
    python scripts/run_tests.py --without-inventory # as released: inventory base not installed

Needs a PostgreSQL server of exactly production's version on this machine that
may be thrown away (TEST_PG_HOST / TEST_PG_PORT / TEST_PG_USER /
TEST_PG_PASSWORD). The migrations run once into a template database; each group
of apps then gets its own copy, so groups run side by side without seeing each
other.

``scripts/known_test_failures.json`` lists tests that failed before this runner
existed, with the cause and the exact error. They still run and are reported. A
listed test that fails in any other way is a new failure, like any other test.
Two tests depend on the clock and on the disk of the machine: they are always
named in the report, and their failure is accepted only while that condition
really holds.

Exit code: 0 = nothing unexpected, 1 = something is, 2 = could not run.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg

ROOT = Path(__file__).resolve().parent.parent
LIST = ROOT / "scripts" / "known_test_failures.json"
MANAGE = [sys.executable, "manage.py"]
SETTINGS = "--settings=SmartRestaurant.pg_test_settings"
HOSTS = ("127.0.0.1", "localhost", "::1")
# The same as docker-compose.yml and the workflow; a test compares the three.
POSTGRES = "17.2"
DISK_LIMIT = 85  # percent, monitoring.alerts
# The slowest apps get a process of their own; the rest share one.
GROUPS = (
    ("tenants",),
    ("access", "platform_settings", "monitoring"),
    ("menu", "orders", "analytics", "wallet", "settlement", "loyalty"),
    ("inventory", "bizcore"),
    ("accounts", "reservations", "floorplans", "appointments", "notifications", "referrals", "search_history", "geo"),
)
# Not installed in a release for now (settings.INVENTORY_INSTALLED).
INVENTORY = ("inventory", "bizcore")
GOOD = {"passed", "expected_failure"}


def test_apps() -> list[str]:
    """Apps that have tests, found on disk so that a new app is never forgotten."""
    return sorted({p.parent.name for p in ROOT.glob("*/tests*") if p.name in ("tests", "tests.py")
                   and (p.parent / "apps.py").exists()})


def groups(apps: list[str]) -> list[list[str]]:
    made = [[a for a in g if a in apps] for g in GROUPS]
    known = {a for g in GROUPS for a in g}
    made.append([a for a in apps if a not in known])
    return [g for g in made if g]


# ── Judging ──────────────────────────────────────────────────────────────────


def fits(entry: dict, row: dict) -> bool:
    """Exactly this error, from exactly these errors, at exactly this place."""
    message = row["message"].strip()
    same = (re.fullmatch(entry["message"], message, re.S) is not None if entry.get("regex")
            else entry["message"] == message)
    return same and entry["chain"] == row["chain"] and entry["at"] == row["at"]


def condition_holds(depends_on: str, row: dict) -> bool:
    """Was the clock or the disk really what the test cannot cope with?"""
    if depends_on == "disk":
        return row["disk_percent"] >= DISK_LIMIT
    if depends_on == "clock":
        now = datetime.fromtimestamp(row["at_time"], ZoneInfo("Asia/Tehran"))
        # A minute more on each side: the failure is noted after the bookings.
        return (now - timedelta(minutes=91)).date() != (now + timedelta(minutes=21)).date()
    return False


def judge(rows: list[dict], listed: dict, platform: str = sys.platform) -> dict:
    """Sort every test into one of: passed, skipped, known, surroundings, new."""
    known = {t: e for e in listed["known"] if e.get("only_on", platform) == platform for t in e["tests"]}
    around = {e["test"]: e for e in listed["depends_on_surroundings"]}
    by_test: dict[str, list[dict]] = {}
    for row in rows:
        by_test.setdefault(row["test"], []).append(row)
    out = {k: [] for k in ("passed", "skipped", "known", "surroundings", "new")}
    for test, found in sorted(by_test.items()):
        bad = [r for r in found if r["outcome"] in ("failed", "error")]
        if bad:
            entry = known.get(test) or around.get(test)
            ok = bool(entry) and all(fits(entry, r) for r in bad)
            if ok and test in around:
                ok = all(condition_holds(entry["depends_on"], r) for r in bad)
            kind = "new" if not ok else "surroundings" if test in around else "known"
            why = entry["cause"] if ok else (
                "Listed as known, but this is a different error." if test in known else
                "Depends on its surroundings, but these do not explain this error." if test in around else "")
            out[kind].append({**bad[0], "why": why})
        elif any(r["outcome"] == "unexpected_success" for r in found):
            out["new"].append({**found[0], "why": "Marked as expected to fail, but it passed."})
        elif any(r["outcome"] == "skipped" for r in found):
            row = next(r for r in found if r["outcome"] == "skipped")
            if any(fnmatch.fnmatchcase(test, p) and row["reason"] == reason for p, reason in listed["skips"].items()):
                out["skipped"].append(row)
            else:
                out["new"].append({**row, "why": f"Skipped without being on the list: {row['reason']}"})
        else:
            out["passed"].append(found[0])
    ran = set(by_test)
    out["repaired"] = sorted(t for t in known if t in ran and t not in {r["test"] for r in out["known"] + out["new"]})
    out["watched"] = [{"test": t, "depends_on": e["depends_on"],
                       "result": next((k for k in ("passed", "surroundings", "new", "skipped")
                                       if any(r["test"] == t for r in out[k])), "not run")} for t, e in around.items()]
    return out


def read(path: Path) -> tuple[list[dict], dict | None]:
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    return [x for x in lines if "test" in x], next((x for x in lines if x.get("finished")), None)


def trouble(code: int, rows: list[dict], end: dict | None) -> str:
    """Why this group's results cannot be trusted; empty when they can."""
    if end is None:
        return f"stopped before the end (exit code {code})"
    bad = any(r["outcome"] not in GOOD | {"skipped"} for r in rows)
    if bool(code) != bad:
        return f"exit code {code} does not match its results"
    # A class or module that could not start is not counted as a test by unittest.
    if end["run"] != len({r["test"] for r in rows if not r["test"].startswith(("setUp", "tearDown"))}):
        return f"{end['run']} tests ran, but the results name another number"
    if not end["run"]:
        return "no tests were found"
    return ""


# ── Report ───────────────────────────────────────────────────────────────────


def markdown(r: dict) -> str:
    n = r["counts"]
    out = [f"# Tests on PostgreSQL {r['postgres']}: {'nothing unexpected' if not r['exit_code'] else 'FAILED'}", "",
           "| ran | passed | failed: known cause | failed: clock or disk | failed: NEW | skipped | exit code |",
           "|---|---|---|---|---|---|---|",
           f"| {n['ran']} | {n['passed']} | {n['known']} | {n['surroundings']} | {n['new']} | {n['skipped']} | {r['exit_code']} |", ""]
    if r.get("not_installed"):
        out += [f"**Not installed, so not tested here:** {', '.join(r['not_installed'])}. The run without "
                "--without-inventory tests them.", ""]
    for text in r["troubles"]:
        out += [f"**Group not trusted:** {text}", ""]

    def section(title, rows, full):
        if not rows:
            return
        out.extend([f"## {title}", ""])
        for x in rows:
            out.append(f"- `{x['test']}`")
            if x.get("why"):
                out.append(f"  - why: {x['why']}")
            if "chain" in x:
                out.append(f"  - error: `{x['chain'][0]}: {' '.join(x['message'].split())[:300]}`")
                out.append(f"  - at: `{x['at']}`")
            if full and x.get("traceback"):
                out.extend(["", "```text", x["traceback"].strip().replace("```", "'''"), "```", ""])
        out.append("")

    section("New failures", r["new"], True)
    section("Failures with a known cause (still failing, not repaired)", r["known"], False)
    section("Failures from the clock or the disk of this machine", r["surroundings"], False)
    out += ["## Tests that depend on the clock or the disk", ""]
    out += [f"- `{x['test']}` ({x['depends_on']}): {x['result']}" for x in r["watched"]] + [""]
    out += ["## Skipped", ""] + ([f"- `{x['test']}`: {x['reason']}" for x in r["skipped"]] or ["- none"]) + [""]
    if r["repaired"]:
        out += ["## Listed as failing, but passed (take them off the list if this lasts)", ""]
        out += [f"- `{t}`" for t in r["repaired"]] + [""]
    return "\n".join(out)


def finish(report: dict, folder: Path) -> int:
    (folder / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    text = markdown(report)
    (folder / "report.md").write_text(text, encoding="utf-8")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    print("\n" + text)
    print(f"report and logs: {folder}\nexit code: {report['exit_code']}")
    return report["exit_code"]


# ── Running ──────────────────────────────────────────────────────────────────


def server() -> psycopg.Connection:
    host = os.environ.get("TEST_PG_HOST", "127.0.0.1")
    if host not in HOSTS:
        sys.exit("Refusing: tests only run against a PostgreSQL server on this machine.")
    con = psycopg.connect(
        host=host, port=os.environ.get("TEST_PG_PORT", "5432"), dbname="postgres",
        user=os.environ.get("TEST_PG_USER", "postgres"), password=os.environ.get("TEST_PG_PASSWORD") or None,
        autocommit=True,
    )
    check_version(con.info.server_version)
    return con


def check_version(number: int) -> None:
    found = f"{number // 10000}.{number % 10000}"
    if found != POSTGRES:
        print(f"Refusing: production runs PostgreSQL {POSTGRES}, this server is {found}.", file=sys.stderr)
        sys.exit(2)


def child(name: str, results: Path | None = None, *, inventory: bool = True) -> dict:
    # Some tests start "python" themselves; it must be this one.
    path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"
    env = {**os.environ, "PATH": path, "TEST_PG_NAME": name, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
           "INVENTORY_INSTALLED": "1" if inventory else "0"}  # said openly, whatever the shell or .env has
    env.pop("TEST_RESULTS_FILE", None)
    return env | ({"TEST_RESULTS_FILE": str(results)} if results else {})


def main() -> int:
    parser = argparse.ArgumentParser(description="Every backend test on PostgreSQL " + POSTGRES)
    parser.add_argument("apps", nargs="*")
    parser.add_argument("--report", type=Path, help="folder for the report and the logs (default: a temporary one)")
    parser.add_argument("--without-inventory", action="store_true",
                        help="as released: bizcore and inventory are not installed, their own tests do not run")
    args = parser.parse_args()
    inventory = not args.without_inventory
    left_out = [] if inventory else list(INVENTORY)
    if wrong := set(args.apps) & set(left_out):
        parser.error(f"not installed with --without-inventory: {', '.join(sorted(wrong))}")
    listed = json.loads(LIST.read_text(encoding="utf-8"))
    folder = args.report.resolve() if args.report else Path(tempfile.mkdtemp(prefix="samoon-tests-"))
    folder.mkdir(parents=True, exist_ok=True)
    started, prefix, con = time.time(), f"test_run{os.getpid()}", server()
    template = f"{prefix}_tpl"
    parts = groups(args.apps or [a for a in test_apps() if a not in left_out])
    names = [f"{prefix}_{i}" for i in range(len(parts))]
    rows, troubles, running = [], [], []
    try:
        con.execute(f'create database "{template}"')
        with open(folder / "0-migrations.log", "w", encoding="utf-8") as log:
            # One small test: Django then prepares the database exactly as for every
            # test run (the city data, for example, is only loaded outside tests).
            made = subprocess.run(
                [*MANAGE, "test", "access.tests.test_rbac_seed", SETTINGS, "--keepdb", "--noinput"],
                cwd=ROOT, env=child(template, inventory=inventory), stdout=log, stderr=subprocess.STDOUT)
        if made.returncode:
            troubles.append("An empty database could not be prepared (migrations, or the role list test): "
                            + (folder / "0-migrations.log").read_text(encoding="utf-8")[-3000:])
        else:
            print(f"migrated an empty database in {time.time() - started:.0f}s", flush=True)
            for name in names:
                con.execute(f'create database "{name}" template "{template}"')
            for i, (name, apps) in enumerate(zip(names, parts), 1):
                results = folder / f"{i}-{apps[0]}.jsonl"
                results.unlink(missing_ok=True)
                log = open(folder / f"{i}-{apps[0]}.log", "w", encoding="utf-8")
                running.append((apps, results, log, subprocess.Popen(
                    [*MANAGE, "test", *apps, SETTINGS, "--keepdb", "--noinput"],
                    cwd=ROOT, env=child(name, results, inventory=inventory), stdout=log, stderr=subprocess.STDOUT)))
        for apps, results, log, process in running:
            code = process.wait()
            log.close()
            found, end = read(results)
            rows += found
            if why := trouble(code, found, end):
                troubles.append(f"{' '.join(apps)}: {why}\n\n```text\n"
                                + Path(log.name).read_text(encoding="utf-8", errors="replace")[-2000:] + "\n```")
            print(f"  {' '.join(apps)}: {len(found)} results, exit code {code}", flush=True)
    finally:
        for *_, process in running:
            if process.poll() is None:
                process.kill()
                process.wait()
        for name in [*names, template]:
            con.execute(f'drop database if exists "{name}" with (force)')
        con.close()
    judged = judge(rows, listed)
    counts = {k: len(judged[k]) for k in ("passed", "known", "surroundings", "new", "skipped")}
    return finish({
        "postgres": POSTGRES, "not_installed": left_out, "seconds": round(time.time() - started), "counts": {"ran": sum(counts.values()), **counts},
        "exit_code": int(bool(judged["new"] or troubles)), "troubles": troubles, **judged,
        "passed": [r["test"] for r in judged["passed"]],
    }, folder)


if __name__ == "__main__":
    sys.exit(main())
