"""The suite's runner (tests/run.py): the times it keeps and the order they
give the next run."""

import contextlib
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests import run


def finished(module, seconds):
    """A unit's result, as a worker answers it."""
    return {
        "module": module,
        "import": 0.5,
        "seconds": seconds,
        "background": False,
        "dots": ".",
        "run": 1,
        "problems": [],
        "skipped": 0,
        "durations": [],
    }


class RunnerTests(unittest.TestCase):
    def test_a_failed_run_keeps_the_times_that_start_its_slow_module_first(self):
        # A new checkout's first run, with no times saved: a slow module left
        # until last ran past the deadline. The next run starts it first and
        # splits the others by the times this one kept.
        with TemporaryDirectory() as folder:
            store = Path(folder, "times.json")
            stacks = Path(folder, "stacks")
            stacks.write_text("Timeout!", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                status = run.report(
                    [
                        finished("tests.test_a", 1.0),
                        finished("tests.test_a", 2.0),
                        finished("tests.test_b", 4.0),
                    ],
                    [("tests.test_slow", stacks)],
                    [],
                    store,
                    {},
                    14.0,
                )
            self.assertEqual(status, 1)
            saved = json.loads(store.read_text(encoding="utf-8"))
        self.assertEqual(
            {name: row["seconds"] for name, row in saved.items()},
            {"tests.test_a": 3.5, "tests.test_b": 4.5},
        )
        order = run.plan(["tests.test_a", "tests.test_b", "tests.test_slow"], saved, 2)
        self.assertEqual(order[0]["module"], "tests.test_slow")


if __name__ == "__main__":
    unittest.main()
