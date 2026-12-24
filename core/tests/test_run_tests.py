"""The test runner itself: a known failure must not be able to hide a new one."""
import copy
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase

from SmartRestaurant.recording_runner import describe
from monitoring import alerts
from scripts import run_tests as rt

LISTED = json.loads(rt.LIST.read_text(encoding="utf-8"))
INDEX, SOCKET, _, OPENAPI = LISTED["known"]
CLOCK, DISK = LISTED["depends_on_surroundings"]


def failure(entry, test=None, **changes):
    message = entry["message"] if not entry.get("regex") else {
        "win32": "1 != 0 : x ModuleNotFoundError: No module named 'django'\nImportError: Couldn't import Django. y",
    }.get(entry.get("only_on"), "2 != 6")
    return {"test": test or entry.get("test") or entry["tests"][0], "outcome": "error", "message": message,
            "chain": entry["chain"], "at": entry["at"], "at_time": 0, "disk_percent": 10, "traceback": "t"} | changes


def at(hour, minute):
    return datetime(2026, 12, 24, hour, minute, tzinfo=ZoneInfo("Asia/Tehran")).timestamp()


class JudgeTests(SimpleTestCase):
    def kind(self, *rows, platform="win32"):
        out = rt.judge(list(rows), LISTED, platform)
        return next(k for k in ("new", "known", "surroundings", "skipped", "passed") if out[k])

    def test_a_known_failure_with_its_known_cause(self):
        for entry in LISTED["known"]:
            for test in entry["tests"]:
                self.assertEqual(self.kind(failure(entry, test)), "known", test)

    def test_the_same_test_failing_in_another_way_is_new(self):
        for entry in LISTED["known"]:
            for change in ({"message": "something else"}, {"chain": ["KeyError"]}, {"at": "orders/models.py:save"},
                           {"chain": [*entry["chain"], "AssertionError"]}):
                self.assertEqual(self.kind(failure(entry, **change)), "new", change)
        self.assertEqual(self.kind(failure(INDEX), failure(INDEX, message="and another")), "new")

    def test_the_same_error_in_another_test_is_new(self):
        self.assertEqual(self.kind(failure(SOCKET, "orders.tests.test_x.X.test_new")), "new")

    def test_a_windows_cause_is_not_accepted_elsewhere(self):
        self.assertEqual(self.kind(failure(OPENAPI), platform="linux"), "new")

    def test_the_clock_and_the_disk_only_when_they_explain_it(self):
        self.assertEqual(self.kind(failure(CLOCK, at_time=at(0, 30))), "surroundings")
        self.assertEqual(self.kind(failure(CLOCK, at_time=at(23, 50))), "surroundings")
        self.assertEqual(self.kind(failure(CLOCK, at_time=at(12, 0))), "new")
        self.assertEqual(self.kind(failure(DISK, disk_percent=98)), "surroundings")
        self.assertEqual(self.kind(failure(DISK, disk_percent=60)), "new")
        self.assertEqual(self.kind(failure(DISK, disk_percent=98, message="0 != 1")), "new")

    def test_both_are_always_named(self):
        watched = rt.judge([{"test": DISK["test"], "outcome": "passed"}], LISTED)["watched"]
        self.assertEqual({w["depends_on"]: w["result"] for w in watched}, {"clock": "not run", "disk": "passed"})

    def test_skips(self):
        test, reason = next(iter(LISTED["skips"].items()))
        row = {"test": test, "outcome": "skipped", "reason": reason}
        self.assertEqual(self.kind(row), "skipped")
        self.assertEqual(self.kind(row | {"reason": "later"}), "new")
        self.assertEqual(self.kind(row | {"test": "a.b.C.test"}), "new")

    def test_an_expected_failure_that_passes(self):
        self.assertEqual(self.kind({"test": "a.b.C.test", "outcome": "unexpected_success"}), "new")

    def test_a_listed_test_that_passes_is_said(self):
        self.assertEqual(rt.judge([{"test": INDEX["tests"][0], "outcome": "passed"}], LISTED)["repaired"], INDEX["tests"][:1])


class TrustTests(SimpleTestCase):
    good = [{"test": "a", "outcome": "passed"}]
    bad = [{"test": "a", "outcome": "failed"}]

    def test_a_group_must_finish_and_agree_with_itself(self):
        self.assertEqual(rt.trouble(0, self.good, {"run": 1}), "")
        self.assertEqual(rt.trouble(1, self.bad, {"run": 1}), "")
        for case in ((0, self.good, None), (1, self.good, {"run": 1}), (0, self.bad, {"run": 1}),
                     (0, self.good, {"run": 2}), (0, [], {"run": 0})):
            self.assertTrue(rt.trouble(*case), case)


class ErrorTests(SimpleTestCase):
    def test_a_first_error_is_not_hidden_by_the_cleaning_up(self):
        def work(fail):
            try:
                if fail:
                    raise AssertionError("the real problem")
            finally:
                raise OSError("cleaning up")

        for fail, chain in ((False, ["OSError"]), (True, ["OSError", "AssertionError"])):
            try:
                work(fail)
            except OSError as exc:
                found = describe(exc)
            self.assertEqual((found["chain"], found["at"]), (chain, "core/tests/test_run_tests.py:work"))


class ReportTests(SimpleTestCase):
    def test_numbers_names_errors_and_exit_code(self):
        rows = [failure(INDEX), failure(INDEX, "a.b.C.test_new", message="broken <thing>"),
                {"test": "a.b.C.test_ok", "outcome": "passed"}]
        judged = rt.judge(rows, LISTED)
        counts = {k: len(judged[k]) for k in ("passed", "known", "surroundings", "new", "skipped")}
        text = rt.markdown({"postgres": rt.POSTGRES, "counts": {"ran": 3, **counts}, "exit_code": 1, "troubles": ["x: y"],
                            **copy.deepcopy(judged)})
        for part in ("| 3 | 1 | 1 | 0 | 1 | 0 | 1 |", "a.b.C.test_new", "broken <thing>", "FAILED", INDEX["cause"],
                     CLOCK["test"], DISK["test"], "x: y"):
            self.assertIn(part, text)


class VersionTests(SimpleTestCase):
    def test_exactly_this_version(self):
        rt.check_version(170002)
        for other in (170000, 170012, 160002, 180002):
            with self.assertRaises(SystemExit) as stop:
                rt.check_version(other)
            self.assertEqual(stop.exception.code, 2)

    def test_production_ci_and_runner_agree(self):
        for name in ("docker-compose.yml", ".github/workflows/tests.yml"):
            found = re.findall(r"^\s*image:\s*postgres:(\S+)", (rt.ROOT / name).read_text(encoding="utf-8"), re.M)
            self.assertEqual(set(found), {rt.POSTGRES}, name)

    def test_the_disk_limit_is_the_alerts_one(self):
        self.assertEqual(rt.DISK_LIMIT, alerts.LIMITS["disk"])
