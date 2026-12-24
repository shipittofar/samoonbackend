"""Writes down what every test did, for ``scripts/run_tests.py``.

One JSON line per event in the file named by ``TEST_RESULTS_FILE``: outcome,
the exact error with everything that led to it, and where it happened. The text
Django prints is for people; nothing is read back out of it.
"""
import json
import os
import shutil
import sys
import time
import traceback
import unittest
from pathlib import Path

from django.test.runner import DiscoverRunner

ROOT = Path(__file__).resolve().parent.parent


def _name(error) -> str:
    kind = type(error)
    return kind.__qualname__ if kind.__module__ == "builtins" else f"{kind.__module__}.{kind.__qualname__}"


def describe(error: BaseException) -> dict:
    """The error, the errors it came from (an assertion that failed first must not
    be hidden behind a later error in the cleaning up), and the last place in
    this project's own code."""
    chain, todo, seen = [], [error], set()
    while todo:
        e = todo.pop(0)
        if e is None or id(e) in seen:
            continue
        seen.add(id(e))
        chain.append(_name(e))
        todo += [e.__cause__, e.__context__]
    at = ""
    for frame in traceback.extract_tb(error.__traceback__):
        path = Path(frame.filename)
        if path.is_relative_to(ROOT) and ".venv" not in path.parts:
            at = f"{path.relative_to(ROOT).as_posix()}:{frame.name}"
    return {"chain": chain, "message": str(error), "at": at,
            "traceback": "".join(traceback.format_exception(error))[-6000:]}


class RecordingResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._file = open(os.environ["TEST_RESULTS_FILE"], "a", encoding="utf-8")

    def _write(self, **row):
        self._file.write(json.dumps(row, ensure_ascii=False) + "\n")
        self._file.flush()

    def _bad(self, test, err, outcome):
        disk = shutil.disk_usage("/")
        self._write(test=test.id(), outcome=outcome, at_time=time.time(),
                    disk_percent=round(100 * disk.used / (disk.used + disk.free), 1), **describe(err[1]))

    def addSuccess(self, test):
        super().addSuccess(test)
        self._write(test=test.id(), outcome="passed", at_time=time.time())

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._bad(test, err, "failed")

    def addError(self, test, err):
        super().addError(test, err)
        self._bad(test, err, "error")

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            self._bad(test, err, "failed")

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self._write(test=test.id(), outcome="skipped", reason=reason, at_time=time.time())

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self._write(test=test.id(), outcome="expected_failure", at_time=time.time())

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self._write(test=test.id(), outcome="unexpected_success", at_time=time.time())

    def stopTestRun(self):
        super().stopTestRun()
        self._write(finished=True, run=self.testsRun, python=sys.version.split()[0])
        self._file.close()


class RecordingRunner(DiscoverRunner):
    def get_resultclass(self):
        return RecordingResult if os.environ.get("TEST_RESULTS_FILE") else super().get_resultclass()
