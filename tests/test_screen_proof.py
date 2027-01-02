"""Screen proof (translation/screen_proof): its copies change nothing of the
game, its deletions reach only what it made, and its budgets, pictures and
saves rule hold. Each look here stands in for game_launch's with a driver
that writes its files into the copy; RealLookTests start the stand-in game
on a hidden display or desktop, where this system offers one."""

import hashlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from dazedtl import game_launch
from dazedtl.compatibility import original_files
from dazedtl.translation import screen_proof
from dazedtl.translation.screen_proof import KEPT, LOCK, OUTPUT, RECORD

PROJECT = "a" * 32
OTHER = "b" * 32
PATHS = ["data/Map001.json"]
PNG = b"\x89PNG\r\n\x1a\n" + bytes(16)
BOX = {
    "box": "message",
    "font": "Main",
    "scale": "1",
    "width": "800",
    "rows": "4",
    "line": "A long line",
    "line_width": "700",
    "pictured": "yes",
    "why": "",
}
RAN = {
    "outcome": "seen",
    "summary": "Game.exe showed a window.",
    "screen": "hidden display",
    "start": {"ran": True, "seconds": 3.0, "ended": "asked"},
}


def tsv(columns, rows):
    """A driver's file of *rows*, each a dict of *columns*, its text escaped
    as the driver's contract says."""

    def escaped(text):
        return text.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n")

    return (
        "\t".join(columns)
        + "\n"
        + "".join(
            "\t".join(escaped(row[column]) for column in columns) + "\n" for row in rows
        )
    )


def snapshot(folder, skip=()):
    """Every file under *folder* with its content's hash, but *skip*."""
    found = {}
    for path in sorted(Path(folder).rglob("*")):
        relative = path.relative_to(folder).as_posix()
        if path.is_file() and not relative.startswith(tuple(skip)):
            found[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


class Proofs(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(os.path.realpath(scratch.name))
        self.workspace, self.game = self.scratch / "profile", self.scratch / "game"
        self.workspace.mkdir()
        (self.game / "data").mkdir(parents=True)
        (self.game / "Game.exe").write_bytes(b"MZ" + bytes(126))
        (self.game / "data/Map001.json").write_text('"原文"', encoding="utf-8")
        (self.game / "data/Big.bin").write_bytes(bytes(4096))
        self.apart = False
        for patched in (
            # Whether a look keeps the copy's saves in a home of its own,
            # which game_launch and the system decide (`_apart`).
            mock.patch.object(screen_proof, "_apart", lambda _program: self.apart),
            mock.patch.object(game_launch, "running", lambda _root: False),
        ):
            patched.start()
            self.addCleanup(patched.stop)
        self.started = []

    def begin(self, kind="build", executable=None):
        return screen_proof.begin(
            self.workspace, PROJECT, self.game, kind, executable, PATHS
        )

    def place(self, kind="build"):
        return self.workspace / screen_proof.COPIES / PROJECT / kind

    def look(self, point="measure", kind="build", answer=RAN, **files):
        """A look whose driver writes *files*, each a name in the output and
        its text or bytes, as the game runs."""

        def fake(program, root, capture, **options):
            self.started.append((Path(program), Path(root), options))
            output = Path(root) / OUTPUT
            for name, content in files.items():
                path = output / name
                if isinstance(content, bytes):
                    path.write_bytes(content)
                else:
                    path.write_text(content, encoding="utf-8")
            return dict(answer)

        with mock.patch.object(game_launch, "look", fake):
            return screen_proof.look(self.workspace, PROJECT, self.game, kind, point)

    def state(self, saves="inside"):
        return screen_proof.status(self.game, saves=saves, why="The engine says so.")

    def boxes(self, *rows):
        return tsv(screen_proof.FILES["boxes.tsv"], [{**BOX, **row} for row in rows])

    def pictures(self, *pairs):
        return tsv(
            screen_proof.FILES["pictures.tsv"],
            [{"file": name, "box": box} for name, box in pairs],
        )

    def measured(self, **extra):
        """What a driver that measured one message box writes, with *extra*."""
        return {"boxes.tsv": self.boxes({}), **extra}


class CopyTests(Proofs):
    def test_begin_and_a_look_change_nothing_of_the_game_but_the_record_and_driver(
        self,
    ):
        steps = self.workspace / "translation/projects" / PROJECT / "launch-steps.json"
        steps.parent.mkdir(parents=True)
        steps.write_text('{"steps": {}}', encoding="utf-8")
        (self.game / ".dazedtl/launch-check").mkdir(parents=True)
        (self.game / ".dazedtl/launch-check/record.json").write_text(
            "{}", encoding="utf-8"
        )
        (self.game / ".git").mkdir()
        (self.game / ".git/HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        ours = (RECORD, LOCK, KEPT)
        before = snapshot(self.game, ours), steps.read_bytes()
        self.state()
        copied = self.begin()
        copy = Path(copied["path"])
        # The copy leaves out the game's Git and DazedTL's records.
        self.assertEqual(
            sorted(path.name for path in copy.iterdir()),
            ["Game.exe", "data", OUTPUT],
        )
        (copy / "driver.js").write_text("drive()", encoding="utf-8")
        screen_proof.save(self.workspace, PROJECT, self.game, "build", ["driver.js"])
        facts = self.look(**self.measured())
        self.assertTrue(facts["started"])
        # The look ran the copy, held to the hidden ways, with its own home.
        program, root, options = self.started[0]
        self.assertEqual((program, root), (copy / "Game.exe", copy))
        self.assertEqual(options["ways"], game_launch.HIDDEN_WAYS)
        self.assertTrue(str(options["home"]).startswith(str(self.place())))
        screen_proof.end(self.workspace, PROJECT, self.game)
        self.assertEqual((snapshot(self.game, ours), steps.read_bytes()), before)
        self.assertFalse(self.place().exists())

    def test_begin_refuses_what_it_cannot_copy_and_says_why(self):
        def gone():
            self.game.rename(self.scratch / "moved")

        def another():
            marker = self.game / ".git/dazedtl/project.json"
            marker.parent.mkdir(parents=True)
            marker.write_text(json.dumps({"projectId": OTHER}), encoding="utf-8")
            patched = mock.patch(
                "dazedtl.projects.store.saved", lambda _workspace: [{"id": OTHER}]
            )
            patched.start()
            self.addCleanup(patched.stop)

        def missing():
            (self.game / "Game.exe").unlink()

        def full():
            patched = mock.patch.object(
                screen_proof.shutil, "disk_usage", lambda _path: mock.Mock(free=10)
            )
            patched.start()
            self.addCleanup(patched.stop)

        def open_game():
            patched = mock.patch.object(game_launch, "running", lambda _root: True)
            patched.start()
            self.addCleanup(patched.stop)

        cases = [
            (gone, "is gone"),
            (another, "another project"),
            (missing, "The program to start is missing"),
            (full, "free some room"),
            (open_game, "The game is open"),
        ]
        for setup, said in cases:
            with self.subTest(said):
                self.setUp()
                setup()
                with self.assertRaisesRegex(ValueError, said) as caught:
                    self.begin()
                self.assertIn("nothing was copied", str(caught.exception))
                self.assertFalse(self.place().exists())

    def test_a_driver_saved_before_end_is_in_the_next_copy_and_read_by_another_process(
        self,
    ):
        self.state()
        copy = Path(self.begin()["path"])
        (copy / "tools").mkdir()
        (copy / "tools/driver.js").write_text("drive()", encoding="utf-8")
        screen_proof.save(
            self.workspace, PROJECT, self.game, "build", ["tools/driver.js"]
        )
        screen_proof.status(self.game, driver="works", why="It measured every box.")
        screen_proof.end(self.workspace, PROJECT, self.game)
        # A later session, or DazedTL after a restart, reads the same record.
        read = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import json, sys; sys.path[:0] = sys.argv[2:]; "
                    "from dazedtl.translation import screen_proof; "
                    "print(json.dumps(screen_proof.status(sys.argv[1])))"
                ),
                str(self.game),
                *sys.path,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertEqual(json.loads(read.stdout), screen_proof.status(self.game))
        self.assertEqual(json.loads(read.stdout)["kept"], ["tools/driver.js"])
        self.assertEqual(json.loads(read.stdout)["driver"]["state"], "works")
        laid = self.begin()
        self.assertEqual(laid["driver"], ["tools/driver.js"])
        self.assertEqual(
            (Path(laid["path"]) / "tools/driver.js").read_text(encoding="utf-8"),
            "drive()",
        )

    def test_the_original_copy_is_the_recorded_version_file_by_file(self):
        original_files.ensure_found(self.game)
        # Preparation formats the data, which the prepared record keeps.
        (self.game / "data/Map001.json").write_text('"原文"\n', encoding="utf-8")
        commit = original_files.record(self.game, original_files.PREPARED, "")
        # The translation changes a file and its patch adds one.
        (self.game / "data/Map001.json").write_text('"Text"\n', encoding="utf-8")
        (self.game / "js/plugins").mkdir(parents=True)
        (self.game / "js/plugins/Added.js").write_text("added()", encoding="utf-8")
        copy = Path(self.begin("original")["path"])
        recorded = original_files.files(self.game, commit)
        found = {
            path.relative_to(copy).as_posix(): path
            for path in copy.rglob("*")
            if path.is_file()
        }
        self.assertEqual(sorted(found), sorted(recorded))
        for name, path in found.items():
            raw = path.read_bytes()
            blob = hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()
            self.assertEqual(blob, recorded[name][1], name)
        # The game itself keeps its translation and the added file.
        self.assertEqual(
            (self.game / "data/Map001.json").read_text(encoding="utf-8"), '"Text"\n'
        )
        self.assertTrue((self.game / "js/plugins/Added.js").is_file())


class RemovalTests(Proofs):
    """A copy is deleted only where screen-proof made it, holding its mark;
    a record naming any other folder, or a link on the way, deletes
    nothing, by end, a stop, the next begin or DazedTL's start."""

    def removals(self):
        """end, a stop, the next begin and the sweep at DazedTL's start,
        each with what it said of what stayed."""
        said = {}
        said["end"] = screen_proof.end(self.workspace, PROJECT, self.game)["kept"]
        said["stop"] = screen_proof.stopped(
            self.workspace, PROJECT, self.game, "yielded"
        ).get("kept", [])
        try:
            said["begin"] = self.begin().get("kept", [])
        except ValueError as error:
            said["begin"] = [str(error)]
        said["sweep"] = screen_proof.sweep(self.workspace)
        return said

    def named(self, path):
        with screen_proof._changing(self.game) as record:
            record["copies"]["build"] = {
                "path": str(path),
                "token": "0" * 16,
                "build": "build:x",
                "program": "Game.exe",
            }

    def test_a_record_naming_the_game_or_a_folder_outside_deletes_nothing(self):
        outside = self.scratch / "outside"
        (outside / "keep").mkdir(parents=True)
        (outside / "keep/file.txt").write_text("mine", encoding="utf-8")
        for target in (self.game, outside):
            with self.subTest(target.name):
                before = snapshot(self.game, (RECORD, LOCK)), snapshot(outside)
                self.named(target)
                said = screen_proof.end(self.workspace, PROJECT, self.game)
                self.assertEqual(said["removed"], [])
                self.assertIn(f"names {target}", " ".join(said["kept"]))
                self.named(target)
                begun = self.begin()
                self.assertIn(f"names {target}", " ".join(begun["kept"]))
                screen_proof.stopped(self.workspace, PROJECT, self.game, "asked")
                self.named(target)
                screen_proof.sweep(self.workspace)
                after = snapshot(self.game, (RECORD, LOCK)), snapshot(outside)
                self.assertEqual(after, before)

    def test_a_link_where_a_copy_would_be_deletes_nothing_and_says_why(self):
        outside = self.scratch / "outside"
        outside.mkdir()
        (outside / screen_proof.MARK).write_text(
            json.dumps({"project_id": PROJECT, "kind": "build"}), encoding="utf-8"
        )
        for target in (self.game, outside):
            with self.subTest(target.name):
                self.place().parent.mkdir(parents=True, exist_ok=True)
                self.place().unlink(missing_ok=True)
                self.place().symlink_to(target, target_is_directory=True)
                self.named(self.place() / "game")
                before = snapshot(self.game, (RECORD, LOCK)), snapshot(outside)
                for step, said in self.removals().items():
                    self.assertTrue(
                        any("is a link" in line for line in said), (step, said)
                    )
                after = snapshot(self.game, (RECORD, LOCK)), snapshot(outside)
                self.assertEqual(after, before)
                self.assertTrue(self.place().is_symlink())
                # Why it stayed at DazedTL's start is the project's to read.
                left = screen_proof.status(
                    self.game, workspace=self.workspace, project_id=PROJECT
                )["left_at_start"]
                self.assertTrue(any("is a link" in line for line in left), left)

    def test_a_look_or_save_never_follows_a_link_from_its_copy(self):
        """Swapped for a link to the game after begin, the copy, or the
        folders above it, is neither emptied, started nor read."""
        self.apart = True
        (self.game / OUTPUT).mkdir()
        (self.game / OUTPUT / "mine.txt").write_text("the user's", encoding="utf-8")
        for linked in ("game", "project"):
            with self.subTest(linked):
                self.begin()
                place = self.place()
                if linked == "game":
                    screen_proof.system.remove_tree(place / "game")
                    (place / "game").symlink_to(self.game, target_is_directory=True)
                else:
                    moved = self.scratch / "moved"
                    place.parent.rename(moved)
                    place.parent.symlink_to(moved, target_is_directory=True)
                    screen_proof.system.remove_tree(moved / "build" / "game")
                    (moved / "build" / "game").symlink_to(
                        self.game, target_is_directory=True
                    )
                before = snapshot(self.game, (RECORD, LOCK))
                with self.assertRaisesRegex(ValueError, "is a link"):
                    self.look("measure", **self.measured())
                with self.assertRaisesRegex(ValueError, "is a link"):
                    screen_proof.save(
                        self.workspace, PROJECT, self.game, "build", ["Game.exe"]
                    )
                self.assertEqual(snapshot(self.game, (RECORD, LOCK)), before)
                self.assertEqual(self.started, [])
                # Unlink what the test swapped in, never what it leads to.
                (place.parent if linked == "project" else place / "game").unlink()
                if linked == "project":
                    screen_proof.system.remove_tree(moved)
                else:
                    screen_proof.system.remove_tree(place)

    def test_a_look_writes_its_picture_home_and_hold_through_no_link(self):
        """Links put in the copy's folder where a look keeps its picture and
        its run's home, or where its hold is, lead into the game and the
        user's folders: the look writes through none of them."""
        self.apart = True
        victim = self.game / "victim.dat"
        victim.write_text("a file of the game", encoding="utf-8")
        users = self.scratch / "users-home"
        users.mkdir()
        self.begin()
        place = self.place()
        (place / "look.png").symlink_to(victim)
        (place / "look.0.png").symlink_to(victim)
        (place / "home").symlink_to(users, target_is_directory=True)

        def fake(_program, _root, capture, **options):
            # As game_launch does: the picture, and the game's saves in the
            # home it was given (game_launch `home`).
            Path(capture).write_bytes(PNG)
            saves = Path(options["home"]) / "data/Stand-in game/save01.dat"
            saves.parent.mkdir(parents=True)
            saves.write_text("saved", encoding="utf-8")
            return dict(RAN)

        with mock.patch.object(game_launch, "look", fake):
            facts = screen_proof.look(
                self.workspace, PROJECT, self.game, "build", "measure"
            )
        self.assertTrue(facts["started"])
        self.assertEqual(victim.read_text(encoding="utf-8"), "a file of the game")
        self.assertEqual(list(users.iterdir()), [])
        # The look's own folder went with it.
        self.assertEqual(
            sorted(path.name for path in place.iterdir()),
            ["game", "home", "look.0.png", "look.png", screen_proof.MARK],
        )
        # A hold swapped for a link into the game is left alone.
        made = self.game / "data/made-by-lock"
        (place.parent / ".build.lock").unlink(missing_ok=True)
        (place.parent / ".build.lock").symlink_to(made)
        with self.assertRaisesRegex(ValueError, "not the hold"):
            self.look()
        self.assertFalse(os.path.lexists(made))
        # Nor are notes kept through a link where the workspace keeps them.
        notes = self.workspace / screen_proof.NOTES
        notes.symlink_to(self.game, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "is a link"):
            screen_proof.notes(self.workspace, "Bakin", "A draft.")
        self.assertFalse((self.game / "bakin.md").exists())

    def test_a_folder_without_its_mark_stays_and_a_copy_a_crash_left_goes(self):
        self.place().mkdir(parents=True)
        (self.place() / "save.dat").write_text("someone's", encoding="utf-8")
        said = self.removals()
        self.assertTrue(
            all(any("no mark" in line for line in lines) for lines in said.values()),
            said,
        )
        self.assertTrue((self.place() / "save.dat").is_file())
        (self.place() / "save.dat").unlink()
        self.place().rmdir()
        self.begin()
        self.begin("build")
        # What a crash left goes as DazedTL starts.
        self.assertEqual(screen_proof.sweep(self.workspace), [])
        self.assertFalse(self.place().exists())

    def test_a_stopped_look_removes_its_copies(self):
        self.state()
        self.begin()

        def stopped(*_arguments, **_options):
            raise InterruptedError("Stopped.")

        with (
            mock.patch.object(game_launch, "look", stopped),
            self.assertRaises(InterruptedError),
        ):
            screen_proof.look(self.workspace, PROJECT, self.game, "build", "measure")
        said = screen_proof.stopped(self.workspace, PROJECT, self.game, "yielded")
        self.assertIn("The game it started was closed", said["summary"])
        self.assertFalse(self.place().exists())
        self.assertEqual(screen_proof.status(self.game)["copies"], {})
        # A begin starts no game, and says only that its copies went.
        self.begin()
        said = screen_proof.stopped(
            self.workspace, PROJECT, self.game, "asked", "begin"
        )
        self.assertIn("Its copies were removed", said["summary"])
        self.assertFalse(self.place().exists())

    def test_a_damaged_record_reads_its_sound_parts(self):
        self.apart = True
        self.begin()
        with screen_proof._changing(self.game) as record:
            build = record["copies"]["build"]["build"]
            record["looks"][build] = []
            record["pictured"][""] = []
            record["boxes"] = {"list": ["not a box", 3]}
        facts = self.look(**self.measured())
        self.assertTrue(facts["started"])
        with screen_proof._changing(self.game) as record:
            del record["copies"]["build"]["program"]
        with self.assertRaisesRegex(ValueError, "no build copy"):
            self.look()


class BudgetTests(Proofs):
    def setUp(self):
        super().setUp()
        # A program run with a home of its own, so no saves rule holds.
        self.apart = True
        self.begin()
        copy = Path(screen_proof.read(self.game)["copies"]["build"]["path"])
        (copy / "driver.js").write_text("drive()", encoding="utf-8")
        screen_proof.save(self.workspace, PROJECT, self.game, "build", ["driver.js"])

    def new_build(self, text):
        (self.game / "data/Map001.json").write_text(text, encoding="utf-8")
        return self.begin()["build"]

    def test_a_points_looks_end_in_a_named_skip_and_a_new_build_starts_them_again(
        self,
    ):
        for _look in range(2):
            self.assertTrue(self.look("check", **self.measured())["started"])
        skipped = self.look("check", **self.measured())
        self.assertTrue(skipped["skipped"])
        # The skip names the boxes of the last full list as not looked at.
        self.assertEqual(
            skipped["said"],
            "Not looked at: message, because the check point has made its 2 looks "
            "at this build; a new build or Start over gives it more.",
        )
        self.assertEqual(len(self.started), 2)
        self.new_build('"Text"')
        self.assertTrue(self.look("check", **self.measured())["started"])

    def test_a_build_no_look_measured_gets_one_measuring_look_whatever_is_spent(
        self,
    ):
        build = screen_proof.read(self.game)["copies"]["build"]["build"]
        with screen_proof._changing(self.game) as record:
            record["looks"][build] = {"prove": 6, "measured": False}
            entry = record["pictured"].setdefault("", {})
            entry["pictures"] = [{"file": f"first/{n}.png"} for n in range(50)]
        facts = self.look("prove", **self.measured())
        self.assertTrue(facts["started"])
        self.assertTrue(facts["measuring"])
        self.assertEqual(facts["pictures"]["left"], 0)
        self.assertTrue(self.look("prove")["skipped"])
        self.assertEqual(len(self.started), 1)

    def test_the_scan_finds_a_label_past_the_screen_on_its_picture(self):
        # A Bakin menu whose English label runs off the right edge: the
        # driver measured it against no room, so only the picture shows it.
        import cv2
        import numpy as np

        screen = np.full((624, 816, 3), 40, np.uint8)
        picture = cv2.imencode(".png", screen)[1].tobytes()
        label = {"screen": "menu", "box": "item", "y": "50", "height": "28"}
        size = {"screen_width": "816", "screen_height": "624"}
        labels = tsv(
            screen_proof.FILES["labels.tsv"],
            [
                {**label, **size, "text": "Recover all HP", "x": "700", "width": "160"},
                {**label, **size, "text": "Items", "x": "100", "width": "60"},
                # Half-size screen units: the same label, scaled to the picture.
                {
                    **label,
                    "screen": "half",
                    "text": "Skills",
                    "x": "350",
                    "y": "25",
                    "width": "80",
                    "height": "14",
                    "screen_width": "408",
                    "screen_height": "312",
                },
                {
                    **label,
                    **size,
                    "screen": "@check",
                    "text": "Unpictured",
                    "x": "900",
                    "width": "60",
                },
            ],
        )
        facts = self.look(
            **{
                "boxes.tsv": self.boxes({"box": "item"}),
                "pictures.tsv": self.pictures(("menu.png", "item")),
                "labels.tsv": labels,
                "menu.png": picture,
                "half.png": picture,
            }
        )
        self.assertEqual(
            [
                (f["fact"], f["text"], f["screen"], f.get("picture"))
                for f in facts["scan"]
            ],
            [
                ("past-screen", "Recover all HP", "menu", facts["pictures"]["kept"][0]),
                ("past-screen", "Skills", "half", None),
            ],
        )

    def test_only_one_picture_of_each_instance_and_fifty_for_a_version(self):
        tight = {"box": "item", "line": "Tight", "line_width": "790"}
        facts = self.look(
            **{
                "boxes.tsv": self.boxes({}, tight),
                "pictures.tsv": self.pictures(
                    ("a.png", "message"), ("b.png", "message"), ("c.png", "item")
                ),
                "a.png": PNG,
                "b.png": PNG,
                "c.png": PNG,
            }
        )
        # The tightest first; a second picture of an instance is dropped.
        self.assertEqual(
            [Path(path).name for path in facts["pictures"]["kept"]],
            ["01-c.png", "02-a.png"],
        )
        self.assertEqual(
            facts["pictures"]["dropped"],
            [
                {
                    "file": "b.png",
                    "why": "every box it shows is pictured on this version",
                }
            ],
        )
        for path in facts["pictures"]["kept"]:
            self.assertEqual((self.game / path).read_bytes(), PNG)
        # A new build with the same room and line pictures nothing again; a
        # changed tightest line is pictured.
        self.new_build('"Text"')
        again = self.look(
            **{
                "boxes.tsv": self.boxes({"line": "Shorter"}, tight),
                "pictures.tsv": self.pictures(("d.png", "message"), ("e.png", "item")),
                "d.png": PNG,
                "e.png": PNG,
            }
        )
        self.assertEqual(
            [Path(path).name for path in again["pictures"]["kept"]], ["03-d.png"]
        )
        # The 51st picture of the version is refused, and a build renews none.
        with screen_proof._changing(self.game) as record:
            pictures = record["pictured"][""]["pictures"]
            pictures += [{"file": f"first/x{n}.png"} for n in range(50 - len(pictures))]
        self.new_build('"Other"')
        over = self.look(
            **{
                "boxes.tsv": self.boxes({"line": "New"}),
                "pictures.tsv": self.pictures(("f.png", "message")),
                "f.png": PNG,
            }
        )
        self.assertEqual(over["pictures"]["kept"], [])
        self.assertIn("50 pictures are spent", over["pictures"]["dropped"][0]["why"])
        self.assertIn(
            "message (over this version's pictures)", over["boxes"]["not_pictured"]
        )

    def test_start_over_resets_the_counts_and_pictures_and_keeps_the_driver(self):
        for _look in range(2):
            self.look(
                "measure",
                **{
                    "boxes.tsv": self.boxes({}),
                    "pictures.tsv": self.pictures(("a.png", "message")),
                    "a.png": PNG,
                },
            )
        self.assertTrue(self.look("measure")["skipped"])
        archive = self.scratch / "archive"
        screen_proof.start_over(self.game, archive)
        status = screen_proof.status(self.game)
        self.assertEqual(status["pictures"]["left"], 50)
        self.assertEqual(status["kept"], ["driver.js"])
        self.assertTrue((archive / "screen-proof-pictures").is_dir())
        facts = self.look(
            "measure",
            **{
                "boxes.tsv": self.boxes({}),
                "pictures.tsv": self.pictures(("a.png", "message")),
                "a.png": PNG,
            },
        )
        self.assertEqual(len(facts["pictures"]["kept"]), 1)

    def test_a_picture_that_cannot_be_kept_is_dropped_and_the_look_counts(self):
        elsewhere = self.scratch / "elsewhere"
        elsewhere.mkdir()
        kept = self.game / screen_proof.PICTURES
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.symlink_to(elsewhere, target_is_directory=True)
        facts = self.look(
            **{
                "boxes.tsv": self.boxes({}),
                "pictures.tsv": self.pictures(("a.png", "message")),
                "a.png": PNG,
            }
        )
        self.assertEqual(facts["looks"]["made"], 1)
        self.assertIn("could not be kept", facts["pictures"]["dropped"][0]["why"])
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_points_after_measuring_skip_at_once_without_a_working_driver(self):
        screen_proof.status(self.game, driver="skipped", why="It cannot get in.")
        skipped = self.look("prove")
        self.assertIn("the driver was set aside: It cannot get in.", skipped["said"])
        self.assertTrue(self.look("measure")["started"])


class SavesTests(Proofs):
    def look(self, point="prove", **files):
        return super().look(point, **files)

    def test_a_copy_without_a_home_of_its_own_looks_only_for_an_inside_engine(self):
        copy = Path(self.begin()["path"])
        (copy / "driver.js").write_text("drive()", encoding="utf-8")
        screen_proof.save(self.workspace, PROJECT, self.game, "build", ["driver.js"])
        refused = self.look()
        self.assertIn("this game may save outside the copy", refused["said"])
        self.state("outside")
        self.assertIn("stated to save outside", self.look()["said"])
        self.state("inside")
        # The game saved in the copy's own save folder.
        (copy / "save").mkdir()
        listed = tsv(
            screen_proof.FILES["saves.tsv"],
            [{"place": "save/file1.rpgsave", "before": "-", "after": "12:3"}],
        )
        facts = self.look(**self.measured(**{"saves.tsv": listed}))
        self.assertIn("only inside the copy", facts["saves"])
        # A look whose driver lists nothing proves nothing: the next waits.
        self.assertIn("Not proven", self.look()["saves"])
        self.assertIn("did not prove", self.look()["said"])
        self.state("inside")
        written = str(self.scratch / "home/.config/game/save.dat")
        outside = tsv(
            screen_proof.FILES["saves.tsv"],
            [{"place": written, "before": "-", "after": "12:3"}],
        )
        self.assertIn(written, self.look(**{"saves.tsv": outside})["saves"])
        self.assertIn(f"saw it write {written}", self.look()["said"])
        self.assertEqual(len(self.started), 3)

    def test_a_place_counts_as_inside_only_where_it_provably_is(self):
        """A driver inside a Windows game under Wine names its saves as
        Windows paths; any place that may lie outside the copy is outside."""
        copy = Path(self.begin()["path"])
        (copy / "save").mkdir()
        outside = [
            "C:\\users\\steamuser\\AppData\\Roaming\\Game\\save.dat",
            "C:\\users\\steamuser\\Documents\\My Games\\Game\\config.ini",
            "Z:\\home\\someone\\.config\\game\\save.dat",
            "../../../../elsewhere/save.dat",
            "save/../../save.dat",
            "~/.config/game/save.dat",
            "%APPDATA%\\Game\\save.dat",
            "$HOME/.config/game/save.dat",
            "Software\\Company\\Game",
            "HKCU\\Software\\Company\\Game",
            "HKEY_CURRENT_USER\\Software\\Company\\Game",
            str(self.scratch / "home/.config/game/save.dat"),
            "",
            # A URL, a key under another top key, and the user's folders
            # named from the profile, none of them the copy's.
            "file:///home/someone/.config/game/save.dat",
            "Wow6432Node\\Company\\Game",
            "AppData\\Roaming\\Game\\save.dat",
            "Documents/My Games/Game/save.dat",
        ]
        inside = [
            "save/file1.rpgsave",
            "save\\file1.rpgsave",
            # A Windows game names its folders in any case.
            "Save\\file1.rpgsave",
            str(copy / "save"),
        ]
        if os.name != "nt":
            inside.append("Z:" + str(copy / "save").replace("/", "\\"))
        for place in outside:
            self.assertTrue(screen_proof._outside(place, copy), place)
        for place in inside:
            self.assertFalse(screen_proof._outside(place, copy), place)
        # A link inside the copy that leads out of it is outside too.
        (copy / "away").symlink_to(self.scratch, target_is_directory=True)
        self.assertTrue(screen_proof._outside("away/save.dat", copy))

    def test_a_driver_states_its_state_and_an_engine_where_it_saves_with_why(self):
        self.assertEqual(
            screen_proof.status(self.game, driver="works")["driver"]["state"], "works"
        )
        for given in ({"driver": "skipped"}, {"saves": "inside"}):
            with self.assertRaisesRegex(ValueError, "Say why"):
                screen_proof.status(self.game, **given)
        # A picture's name names a file of the output, nothing else.
        output = self.scratch / "output"
        output.mkdir()
        (output / "a.png").write_bytes(PNG)
        for name in ("a.png", "a\0.png", "..\\a.png", "C:a.png", "../a.png", ".."):
            self.assertEqual(screen_proof._png(output, name), name == "a.png", name)

    def test_a_program_run_with_a_home_of_its_own_needs_no_statement(self):
        self.apart = True
        self.begin()
        self.assertTrue(self.look("measure")["started"])


FAULTS = (
    Path(__file__).resolve().parents[1]
    / "backend/dazedtl/engine/data/skills/game-translation/tools/Screen Proof/faults.py"
)


class FaultsTests(unittest.TestCase):
    """The skill's faults.py reads a driver's files as the contract writes
    them, so a contract or script change that drifts apart shows here."""

    def test_reports_each_fault_and_nothing_on_a_clean_run(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("faults", FAULTS)
        assert spec and spec.loader
        faults = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(faults)
        screen = {"screen_width": "1280", "screen_height": "720"}

        def label(box, text, x, y, width=200):
            return {
                "screen": "menu",
                "box": box,
                "text": text,
                "x": str(x),
                "y": str(y),
                "width": str(width),
                "height": "30",
                **screen,
            }

        def message(width):
            return {
                "kind": "dialogue",
                "key": "map1:4",
                "box": "Dialogue/Text",
                "text": "Long\tline\nsecond",
                "width": str(width),
                "room": "900",
            }

        runs = {
            "clean": (
                [
                    label("Menu/Name", "Sword", 10, 10),
                    label("Menu/Count", "x3", 300, 10),
                    label("Menu/Help", "Cuts", 10, 680),
                ],
                [message(899)],
            ),
            "faulty": (
                [
                    label("Menu/Name", "Sword of the Sun", 10, 10, 330),
                    label("Menu/Count", "x3", 300, 12),
                    label("Menu/Help", "Cuts", 10, 700),
                ],
                [message(934)],
            ),
        }
        with TemporaryDirectory() as folder:
            found = {}
            for name, (labels, messages) in runs.items():
                output = Path(folder, name)
                output.mkdir()
                for file, rows in (("labels.tsv", labels), ("messages.tsv", messages)):
                    columns = screen_proof.FILES[file]
                    (output / file).write_text(tsv(columns, rows), encoding="utf-8")
                found[name] = faults.faults(output)
        self.assertEqual(found["clean"], [])
        self.assertEqual(
            [line.split("\t")[:3] for line in found["faulty"]],
            [
                ["overlap", "menu", "Menu/Name / Menu/Count"],
                ["below the screen", "menu", "Menu/Help"],
                ["wide", "Dialogue/Text", "map1:4"],
            ],
        )
        self.assertIn("'Long\\tline\\nsecond'", found["faulty"][2])


STANDIN = Path(__file__).resolve().parents[1] / "scripts/testkit/standin_game.py"


@unittest.skipUnless(
    os.name == "nt"
    or (sys.platform.startswith("linux") and os.environ.get("DAZEDTL_TEST_KWIN")),
    "Needs a hidden desktop (Windows) or DAZEDTL_TEST_KWIN with KWin (Linux).",
)
class RealLookTests(unittest.TestCase):
    """The stand-in game started on a hidden way, writing its saves: the
    user's home, data and settings folders hold none of them afterwards, a
    finished look and `end` or a stopped look leave no copy, no game and no
    run files, and the saves a run kept in its own home went with it."""

    def setUp(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("standin_game", STANDIN)
        assert spec and spec.loader
        self.standin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.standin)
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(os.path.realpath(scratch.name))
        self.workspace, self.game = self.scratch / "profile", self.scratch / "game"
        self.workspace.mkdir()
        self.game.mkdir()
        if sys.platform.startswith("linux"):
            from tests.test_hidden_display import KWinTests

            # The stand-in session of the hidden display tests, and its home.
            self.kwin = KWinTests("run")
            self.kwin.setUp()
            self.addCleanup(self.kwin.doCleanups)
            home = self.kwin.scratch
            self.places = [home / "home", home / "share", home / "config"]
        else:
            from tests.test_launch_check import QUICK

            quick = mock.patch.multiple(game_launch, **QUICK)
            quick.start()
            self.addCleanup(quick.stop)
            self.places = [
                Path(os.environ["APPDATA"]) / self.standin.NAME,
                Path(os.environ["LOCALAPPDATA"]) / self.standin.NAME,
            ]

    def listed(self):
        """Every file of the stand-in's own name in the user's folders."""
        found = []
        for place in self.places:
            if place.is_dir():
                found += [
                    str(path)
                    for path in place.rglob("*")
                    if self.standin.NAME in str(path)
                ]
            elif place.exists():
                found.append(str(place))
        return sorted(found)

    def test_a_copy_look_keeps_the_games_saves_away_from_the_user(self):
        self.standin.install(self.game)
        # A program of this system on Linux runs with a home of the copy's
        # own and saves there; on Windows the engine saves inside its folder.
        where = "home" if sys.platform.startswith("linux") else "inside"
        (self.game / "standin-window.json").write_text(
            json.dumps({"saves": where}), encoding="utf-8"
        )
        if where == "inside":
            screen_proof.status(self.game, saves="inside", why="It saves inside.")
        before = self.listed()
        copied = screen_proof.begin(
            self.workspace, PROJECT, self.game, "build", "Game.exe", []
        )
        facts = screen_proof.look(
            self.workspace, PROJECT, self.game, "build", "measure"
        )
        self.assertTrue(facts["started"], facts)
        self.assertEqual(facts["outcome"], "seen", facts)
        self.assertEqual(self.listed(), before)
        screen_proof.end(self.workspace, PROJECT, self.game)
        self.assertFalse(Path(copied["path"]).exists())
        self.assertEqual(self.listed(), before)
        # A look stopped once the game's window came leaves nothing either.
        if where == "inside":
            # That look's driver listed no saves, so it is stated anew.
            screen_proof.status(self.game, saves="inside", why="It saves inside.")
        screen_proof.begin(self.workspace, PROJECT, self.game, "build", "Game.exe", [])
        came = []
        with self.assertRaises(InterruptedError):
            screen_proof.look(
                self.workspace,
                PROJECT,
                self.game,
                "build",
                "measure",
                # A file the stand-in never writes keeps the look going.
                until=f"{screen_proof.OUTPUT}/never.txt",
                stopped=lambda: bool(came),
                progress=lambda said: (
                    came.append(said) if said.startswith("Found the window") else None
                ),
            )
        screen_proof.stopped(self.workspace, PROJECT, self.game, "yielded")
        self.assertFalse((self.workspace / screen_proof.COPIES / PROJECT).exists())
        self.assertEqual(self.listed(), before)
        if sys.platform.startswith("linux"):
            self.kwin.assertLeftNothing()
