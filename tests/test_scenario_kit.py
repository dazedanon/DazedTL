"""The scenario kit's scripted assistant reading the helper's printed lines
(scripts/testkit/assistant.py)."""

import importlib.util
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from dazedtl import system
from dazedtl.translation import claims
from dazedtl.translation.assistant_tasks import AssistantTasks

KIT = Path(__file__).resolve().parents[1] / "scripts/testkit/assistant.py"


def kit():
    spec = importlib.util.spec_from_file_location("scripted_assistant", KIT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PrintedLines(unittest.TestCase):
    def test_a_worker_line_reads_the_same_in_its_windows_and_posix_forms(self):
        """Catches the scripted assistant finding no brief command in a
        worker's line on Windows, where the line opens with the PowerShell
        note's fenced block, as CI's Windows scenarios did."""
        assistant = kit().Assistant
        arguments = [
            "C:\\DazedTL\\python.exe",
            "-X",
            "utf8",
            "C:\\DazedTL\\scripts\\project.py",
            "--workspace",
            "C:\\Users\\me\\ゲーム",
            "--project",
            "abc",
        ]
        lines = [
            # On Windows the helper's commands are PowerShell's, and a line
            # opens with the note that says how to run one.
            system.shell_note(windows=True)
            + claims.worker_prompt(
                system.shell_command(arguments, windows=True), "r1", "w-1"
            ),
            claims.worker_prompt(
                system.shell_command(arguments, windows=False), "r1", "w-1"
            ),
        ]
        self.assertIn("```", lines[0])
        for line in lines:
            self.assertEqual(
                assistant.printed(None, line, "brief"),
                ["brief", "--run", "r1", "--worker", "w-1"],
            )
        # A phase's worker line, which the scripted orchestrator starts its
        # phase workers by, reads the same way.
        phase = system.shell_note(windows=True) + claims.prompt_line(
            system.shell_command(arguments, windows=True),
            "checks-1",
            "brief --phase checks --worker checks-1",
        )
        self.assertEqual(
            assistant.printed(None, phase, "brief"),
            ["brief", "--phase", "checks", "--worker", "checks-1"],
        )

    def test_a_copied_tasks_lines_read_the_same_in_windows_and_posix_forms(self):
        """Catches the scripted worker of a Guided task finding no task
        command in the lines its Copy hands out, or none that finishes the
        task in what the reply to it says next, on Windows, where the
        commands are PowerShell's and a worker's line opens with the note's
        fenced block."""
        printed = kit().printed
        for windows in (True, False):
            with (
                TemporaryDirectory() as folder,
                patch.object(
                    system,
                    "_windows",
                    lambda value, windows=windows: windows if value is None else value,
                ),
            ):
                tasks = AssistantTasks(folder)
                lines = tasks.copied(
                    "0123456789abcdef0123456789abcdef",
                    {"kind": "plugins", "requestId": "r", "expects": []},
                    "The task's text.",
                    by_user=True,
                )
                self.assertEqual("```" in lines, windows)
                self.assertEqual(
                    printed(lines, "task"),
                    ["task", "--kind", "plugins", "--worker", "plugins-1"],
                )
                reply = tasks.task(
                    "0123456789abcdef0123456789abcdef", "plugins", worker="plugins-1"
                )
                self.assertEqual(
                    printed(reply["next"], "task"),
                    ["task", "--kind", "plugins", "--worker", "plugins-1", "--finish"],
                )


if __name__ == "__main__":
    unittest.main()
