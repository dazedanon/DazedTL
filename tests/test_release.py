"""A stopped or stale release must not overwrite a previous archive or game."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from dazedtl import system
from dazedtl.compatibility import game_write, original_files
from dazedtl.compatibility.translation import (
    TranslationEngine,
    gameupdate_offered,
    gameupdate_refusal,
)
from dazedtl.projects.store import UNRECOGNIZED
from dazedtl.storage import write_json
from dazedtl.translation.assistant_release import AssistantRelease, PackageRefusal
from dazedtl.translation.files import digest, evidence, read_json, size
from dazedtl.translation.game_update import ABSENT, GameUpdate
from dazedtl.translation.git_status_cache import RepositoryStatusCache
from dazedtl.translation.operations import (
    execute,
    lifecycle,
    lifecycle_path,
    outdate_patch,
)
from dazedtl.translation.originals import game_names
from dazedtl.translation.release import (
    applied_assets,
    archive_stem,
    available,
    build_game,
    current,
    destination,
    exclusion,
    game_folder,
    game_scope,
    git_identity,
    inventory,
    output_hash,
    packing_inputs,
    packing_state,
    publish,
    runtime_asset,
    write_archive,
)
from dazedtl.translation.service import lifecycle_view

from tests.asar_archives import asar


class ReleaseTests(unittest.TestCase):
    def test_actual_clean_archive_preserves_player_docs_and_excludes_private_local_material(
        self,
    ):
        with TemporaryDirectory() as folder:
            root = Path(folder) / "generated-game"
            root.mkdir()
            included = {
                "Game.exe",
                "README.md",
                "PlayerManual.pdf",
                "docs/controls.md",
                "LICENSE.txt",
                # MV's layout, as Windows has one folder for data and Ace's Data.
                "www/data/Items.json",
                # A game's own folders can share a save folder's name.
                "www/img/newUi/save/button.png",
                "img/system/cache/frame.png",
            }
            private = {
                ".api_key",
                "api_keys.json",
                "provider_key.txt",
                ".env.local",
                "debug.log",
                ".venv/bin/python",
                "www/save/file.rpgsave",
                "save/file1.rmmzsave",
                "Save01.rvdata2",
                "logs/debug.txt",
                "www/data/Items.json.bak",
                "cache/scan.json",
                "AGENTS.md",
                ".dazedtl/backups/current.json",
                ".dazedtl/tool-feedback.md",
                "Data/backups/Actors.rvdata2",
                "gameupdate/previous_patch_sha.txt",
                "gameupdate/mingit/cmd/git.exe",
                "gameupdate/patch2.sh",
            }
            for name in included | private | {"gameupdate/patch-config.txt"}:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("synthetic fixture value", encoding="utf-8")
            # A temporary-file write leaves a game file owner-only; players
            # still get ordinary permissions.
            (root / "www/data/Items.json").chmod(0o600)
            scope = inventory(root)
            self.assertEqual(set(scope["files"]), included)
            # Players get the archive's name as the game's folder, not the
            # source folder's: an Ace game won't start on English Windows from
            # a Japanese one, and extracting in Explorer adds a folder of the
            # archive's name.
            output = Path(folder) / "Orc's Revenge-game.zip"
            top = game_folder(output, "ACE")
            self.assertEqual(top, "Orc's Revenge-game")
            self.assertEqual(
                game_folder(Path("逆襲のオーク.zip"), "MVMZ"), "逆襲のオーク"
            )
            for name, engine in (("逆襲のオーク.zip", "ACE"), ("game..zip", "MVMZ")):
                with self.assertRaises(ValueError):
                    game_folder(Path(folder) / name, engine)
            # The default name is the game folder's wherever the check takes
            # it, else its ASCII form, else a plain one.
            for name, engine, stem in (
                ("逆襲のオーク", "MVMZ", "逆襲のオーク"),
                ("逆襲のオーク", "ACE", "translated"),
                ("Orcの逆襲 Ver.2 ～Revenge～", "ACE", "Orc Ver.2 ~Revenge~"),
                ("CON", "MVMZ", "translated"),
            ):
                self.assertEqual(archive_stem(name, engine), stem)
            write_archive(root, output, scope, lambda _: None, folder=top)
            with zipfile.ZipFile(output) as archive:
                self.assertEqual(
                    set(archive.namelist()),
                    {top + "/" + name for name in included},
                )
                items = archive.getinfo(top + "/www/data/Items.json")
                self.assertEqual(items.external_attr >> 16, 0o100644)
            # Stopping after the first entry never publishes a partial replacement.
            previous = output.read_bytes()
            staged = Path(folder) / "partial.zip"
            log = Mock()
            log.stopped.side_effect = [False, True]
            with self.assertRaises(InterruptedError):
                write_archive(root, staged, scope, log, folder=top)
            self.assertEqual(log.call_count, 1)
            self.assertEqual(output.read_bytes(), previous)
            # A reviewed public stamp retains its config and generates only the matching state.
            stamped = inventory(root, "a" * 40)
            write_archive(root, output, stamped, lambda _: None, folder=top)
            with zipfile.ZipFile(output) as archive:
                self.assertIn(top + "/gameupdate/patch-config.txt", archive.namelist())
                stamp = archive.getinfo(top + "/gameupdate/previous_patch_sha.txt")
                self.assertEqual(archive.read(stamp), ("a" * 40 + "\n").encode())
                self.assertEqual(stamp.external_attr >> 16, 0o100644)
            (root / "www/data/Items.json").write_text(
                "changed after inspection", encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                write_archive(root, output, scope, lambda _: None, folder=top)
            # Only the game, as its recorded original files have it, and the
            # translation's files ship; files added while working stay out,
            # and a folder of only such files is one entry. A spelling's case
            # doesn't matter.
            original_files.record(root, original_files.FOUND)
            for name in (
                "ci.html",
                "Dictionaries/en-US-9-0.bdic",
                "www/data/notes.txt",
                "www/data/Map001.json",
            ):
                (root / name).parent.mkdir(exist_ok=True)
                (root / name).write_text("added while translating", encoding="utf-8")
            known = game_names(None, None, root, {"version": 1})
            scope = inventory(root, None, known | {"www/data/map001.json"})
            self.assertLessEqual(
                {"ci.html", "Dictionaries/", "www/data/notes.txt"},
                {row["path"] for row in scope["exclusions"]},
            )
            write_archive(root, output, scope, lambda _: None, folder=top)
            with zipfile.ZipFile(output) as archive:
                self.assertEqual(
                    set(archive.namelist()),
                    {top + "/" + name for name in included | {"www/data/Map001.json"}},
                )
            # Windows can't extract these names, such as a pager's stray
            # "\x1bq" file, so they never ship; they can't be made on Windows.
            for name in ("\x1bq", "notes?.txt", "aux.json", "data/old./Map001.json"):
                self.assertIsNotNone(exclusion(name))
            self.assertIsNone(exclusion("img/pictures/メニュー画面_ロゴ.png"))

    def test_save_named_game_folders_ship_where_saves_never_live(self):
        # An MZ game's img/newUi/save was left out of its clean ZIP, as was
        # every folder named save, log or cache at any depth; patches and
        # game updates read the same rule.
        from util.len_patch_scope import _path
        from util.len_translation import _WORK_IGNORE_BLOCK
        from util.version_update.git_workflow import (
            GitWorkflowError,
            _is_local_only_asset,
        )

        game = (
            "img/newUi/save/button.png",
            "img/system/save_window.png",
            "www/img/logs/a.png",
        )
        local = (
            "save/file1.rmmzsave",
            "www/save/file1.rpgsave",
            "Save/SaveData01.sav",
            "game/cache/bytecode.rpyb",
            "logs/x.txt",
        )
        for name in game:
            self.assertIsNone(exclusion(name), name)
            self.assertEqual(_path(name), name)
            self.assertFalse(_is_local_only_asset(name), name)
        for name in local:
            self.assertIsNotNone(exclusion(name), name)
            with self.assertRaises(GitWorkflowError):
                _path(name)
            self.assertTrue(_is_local_only_asset(name), name)
        self.assertTrue(_is_local_only_asset("Save01.rvdata2"))
        # Git reads the Assistant-led work block the same way, so a patch's
        # rule can include an image under a game's own save folder.
        with TemporaryDirectory() as folder:
            subprocess.run(["git", "init", "-q", folder], check=True)
            Path(folder, ".gitignore").write_text(_WORK_IGNORE_BLOCK, encoding="utf-8")
            checked = subprocess.run(
                ["git", "-C", folder, "check-ignore", "--no-index", "--stdin"],
                # Bytes, since a text stdin writes "\r\n" on Windows.
                input=("\n".join(game + local) + "\n").encode(),
                capture_output=True,
                check=True,
            )
            self.assertEqual(set(checked.stdout.decode().split()), set(local))

    def test_a_game_update_left_pending_under_the_earlier_asset_rule_finishes(self):
        # A pending update's plan holds a digest of the assets the rule of its
        # time counted, which left out audio/se/Save.ogg; finishing it under
        # the current rule refused it for good as "The official folder
        # changed", so every game write stayed refused.
        from util.dazedformat import format_json_files
        from util.len_git import setup_git
        from util.len_translation import LenProject
        from util.version_update import (
            GitWorkflowError,
            apply_official_update,
            continue_with_official,
            git_workflow,
            inspect_repository,
            preview_official_update,
        )

        fixture = Path(__file__).parent / "fixtures/mz-game"
        with TemporaryDirectory() as folder:
            game, release = Path(folder, "game"), Path(folder, "release")
            for target, sound in ((game, b"v1"), (release, b"v2")):
                shutil.copytree(fixture, target)
                (target / "audio/se").mkdir(parents=True)
                for name in ("Save.ogg", "Cursor.ogg"):
                    (target / "audio/se" / name).write_bytes(sound)
                (target / ".gitignore").write_text("/audio/\n", encoding="utf-8")
            format_json_files(game / "data")
            setup_git(
                LenProject(game),
                version="1.0",
                current_is_untranslated=True,
                manifest=[f"data/{path.name}" for path in (game / "data").iterdir()],
            )
            preview = preview_official_update(game, release, "1.01")
            with (
                patch.object(
                    git_workflow, "_sync_external_assets", side_effect=OSError("locked")
                ),
                self.assertRaises(OSError),
            ):
                apply_official_update(
                    game,
                    release,
                    "1.01",
                    expected_tree=preview.proposed_tree,
                    expected_original_commit=preview.original_commit,
                    expected_translation_commit=preview.translation_commit,
                    expected_asset_manifest=preview.proposed_asset_manifest,
                    expected_baseline_asset_manifest=preview.baseline_asset_manifest,
                )
            status = inspect_repository(game)
            self.assertTrue(status.asset_sync_pending)
            path = git_workflow._asset_state_path(
                status.repo_root, status.game_prefix, "pending-assets"
            )
            plan = json.loads(path.read_text(encoding="utf-8"))
            # The same plan under the current rule still refuses a folder
            # that changed since.
            path.write_text(
                json.dumps({**plan, "manifest_digest": "0" * 64}), encoding="utf-8"
            )
            with self.assertRaises(GitWorkflowError):
                continue_with_official(game, release)
            plan.pop("asset_rule", None)
            path.write_text(
                json.dumps({**plan, "manifest_digest": "0" * 64}), encoding="utf-8"
            )
            self.assertTrue(continue_with_official(game, release).complete)
            self.assertFalse(inspect_repository(game).asset_sync_pending)
            self.assertEqual((game / "audio/se/Save.ogg").read_bytes(), b"v2")

    def test_every_git_setup_lets_only_the_patch_into_git(self):
        # The bundled git-setup command, which an assistant runs outside the
        # app, and a game folder that was its own repository set Git up
        # without the patch rules: Git held the whole game, and each
        # checkpoint took an assistant's new scratch files too.
        from util.len_git import setup_git
        from util.len_translation import LenProject

        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        command = (
            Path(__file__).parents[1]
            / "backend/dazedtl/engine/scripts/len_translation.py"
        )
        engine = TranslationEngine(root / "profile")

        def game(name):
            folder = root / name
            shutil.copytree(Path(__file__).parent / "fixtures/mz-game", folder)
            (folder / "Game.exe").write_bytes(b"engine")
            (folder / ".dazedtl-scan.py").write_text("scratch", encoding="utf-8")
            return folder

        def git(folder, *arguments):
            return subprocess.check_output(
                ["git", "-C", str(folder), *arguments], encoding="utf-8"
            )

        def holds_only_its_patch(folder):
            self.assertIn(
                "# BEGIN DazedTL Len patch files",
                (folder / ".gitignore").read_text(encoding="utf-8"),
            )
            (folder / ".dazedtl-poll.py").write_text("scratch", encoding="utf-8")
            engine.outside_edits(folder)
            tracked = git(folder, "ls-files").split()
            self.assertIn("data/Map001.json", tracked)
            for name in ("Game.exe", ".dazedtl-scan.py", ".dazedtl-poll.py"):
                self.assertNotIn(name, tracked)

        def run(folder, *arguments):
            return subprocess.run(
                [
                    sys.executable,
                    str(command),
                    "git-setup",
                    "--game-root",
                    str(folder),
                    "--version",
                    "1.0",
                    "--current-is-untranslated",
                    *arguments,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )

        # Without the patch's files the command refuses and sets nothing up.
        bundled = game("bundled")
        refused = run(bundled)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("--manifest", refused.stdout + refused.stderr)
        self.assertFalse((bundled / ".git").exists())
        manifest = root / "patch-files.json"
        write_json(
            manifest, [f"data/{path.name}" for path in (bundled / "data").iterdir()]
        )
        done = run(bundled, "--manifest", str(manifest))
        self.assertEqual(done.returncode, 0, done.stderr)
        holds_only_its_patch(bundled)

        # A game folder holding the user's own repository takes them too.
        own = game("own")
        git(own, "init", "-q", "-b", "main")
        (own / ".gitignore").write_text("/.dazedtl/\n", encoding="utf-8")
        git(own, "add", "-A")
        git(
            own,
            "-c",
            "user.name=u",
            "-c",
            "user.email=u@x.invalid",
            "commit",
            "-qm",
            "mine",
        )
        with game_write.write_game(own, pack=False):
            setup_git(
                LenProject(own),
                version="1.0",
                current_is_untranslated=True,
                manifest=json.loads(manifest.read_text(encoding="utf-8")),
            )
        holds_only_its_patch(own)

    def test_a_game_git_holds_whole_ships_only_its_translation(self):
        # A game whose Git was set up without its patch rules, as the bundled
        # git-setup command left it before it took the patch's files, holds
        # the whole game, and each build's checkpoint took an assistant's new
        # scratch files too: its Patch ZIP held the game's engine and those
        # files, which its review listed.
        from dazedtl.compatibility.guided import runtime_files
        from util.version_update import bootstrap_repository

        with TemporaryDirectory() as folder:
            game = Path(folder, "game")
            shutil.copytree(Path(__file__).parent / "fixtures/mz-game", game)
            for name in ("Game.exe", "nw.dll", "img/pictures/Title.png"):
                (game / name).write_bytes(b"engine " + name.encode())
            (game / ".dazedtl-scan.py").write_text("scratch", encoding="utf-8")
            bootstrap_repository(game, game, "1.0", preserve_game_files=True)
            self.assertIn(
                "Game.exe",
                subprocess.check_output(
                    ["git", "-C", str(game), "ls-files"], encoding="utf-8"
                ),
            )
            (game / "img/pictures/Title.png").write_bytes(b"translated title")
            (game / ".dazedtl-brief.txt").write_text("scratch", encoding="utf-8")
            map_file = game / "data/Map001.json"
            map_file.write_text(
                map_file.read_text(encoding="utf-8").replace("{", "{ ", 1),
                encoding="utf-8",
            )
            engine = TranslationEngine(Path(folder, "profile"))
            engine.outside_edits(game)

            names = runtime_files(game)
            # Unchanged data files stay in the standard patch; a changed image
            # stays as the translation's.
            self.assertIn("data/Items.json", names)
            self.assertIn("img/pictures/Title.png", names)
            for stray in (
                "Game.exe",
                "nw.dll",
                ".dazedtl-scan.py",
                ".dazedtl-brief.txt",
            ):
                self.assertNotIn(stray, names)
            manifest = {"files": {name: {} for name in names}}
            reviewed = engine.patch_files(game, manifest)["files"]
            self.assertEqual(reviewed, names)
            built = engine.package(game, {"mode": "api"}, manifest, Path(folder, "out"))
            with zipfile.ZipFile(built["path"]) as archive:
                files = [n for n in archive.namelist() if not n.endswith("/")]
            self.assertEqual(sorted(files), names)
            self.assertEqual(built["files"], len(names))

    def test_a_patch_left_out_of_git_keeps_the_rules_of_its_attributes(self):
        # The original branch held the same .gitattributes, so the patch's
        # tree left it out, and the ZIP shipped the assistant's decoded images
        # its export-ignore rule keeps out.
        from dazedtl.compatibility.guided import runtime_files
        from util.version_update import bootstrap_repository

        with TemporaryDirectory() as folder:
            game = Path(folder, "game")
            shutil.copytree(Path(__file__).parent / "fixtures/mz-game", game)
            (game / ".gitattributes").write_text(
                "* -text\n/decoded export-ignore dazedtl-decoded-images\n",
                encoding="utf-8",
            )
            # Git holds the whole game, as a game set up without its patch
            # rules does.
            bootstrap_repository(game, game, "1.0", preserve_game_files=True)
            (game / "decoded").mkdir()
            (game / "decoded/title.png").write_bytes(b"decoded title")
            map_file = game / "data/Map001.json"
            map_file.write_text(
                map_file.read_text(encoding="utf-8").replace("{", "{ ", 1),
                encoding="utf-8",
            )
            engine = TranslationEngine(Path(folder, "profile"))
            engine.outside_edits(game)

            manifest = {"files": {name: {} for name in runtime_files(game)}}
            built = engine.package(game, {"mode": "api"}, manifest, Path(folder, "out"))
            with zipfile.ZipFile(built["path"]) as archive:
                files = [n for n in archive.namelist() if not n.endswith("/")]
            self.assertNotIn("decoded/title.png", files)
            self.assertEqual(built["files"], len(files))

    def test_a_big_file_says_how_much_is_written_and_a_stop_ends_it_midway(self):
        # A build named a big file once and then went quiet until it was
        # written, 85 s for a 2.2 GB pack, and saw a stop only after it.
        with (
            TemporaryDirectory() as folder,
            patch.multiple(
                "dazedtl.translation.release",
                BIG_FILE=4000,
                _PIECE=1000,
                _SAY_SECONDS=0,
            ),
        ):
            root = Path(folder)
            game = root / "Game"
            deep = "data/" + "とても長いフォルダの名前/" * 3 + "pack.bin"
            movie = "data/movies/Opening_Movie_Full_Resolution_With_Voice_0001.webm"
            (game / deep).parent.mkdir(parents=True)
            (game / movie).parent.mkdir(parents=True)
            (game / "data/Map001.json").write_text("{}", encoding="utf-8")
            pack = os.urandom(5000)
            (game / "data/data.rbpack").write_bytes(pack)
            (game / deep).write_bytes(pack)
            (game / movie).write_bytes(pack)
            output = root / "Game-game.zip"
            log = Mock()
            log.stopped.return_value = False
            write_archive(game, output, inventory(game), log, folder="Game")
            said = [call.args[0] for call in log.call_args_list]
            # A small file says only its name; a big one how much of it is
            # written, both numbers in its size's unit.
            self.assertEqual(
                said[:7],
                ["1/4 · data/Map001.json"]
                + [f"2/4 · data/data.rbpack · {n}.0 of 5.0 KB" for n in range(6)],
            )
            # A GB file's amount moved only every 100 MB, about 4 s, so the
            # strip looked stopped; it moves with each 10 MB, as an MB one does.
            self.assertNotEqual(
                size(1_230_000_000, of=2_200_000_000),
                size(1_240_000_000, of=2_200_000_000),
            )
            # A long path is cut at its start to 36 columns, a wide character
            # taking two and a capital one and a half, never its amount or
            # file name, so a name without spaces still leaves the amount on
            # the strip's second line.
            self.assertEqual(
                said[7:],
                [
                    f"3/4 · …l_Resolution_With_Voice_0001.webm · {n}.0 of 5.0 KB"
                    for n in range(6)
                ]
                + [
                    f"4/4 · …/とても長いフォルダの名前/pack.bin · {n}.0 of 5.0 KB"
                    for n in range(6)
                ],
            )
            with zipfile.ZipFile(output) as archive:
                self.assertEqual(archive.read("Game/data/data.rbpack"), pack)
            # A stop while a big file is written ends the build there, and the
            # previous ZIP and the game stay as they were.
            previous = output.read_bytes()
            log.reset_mock()
            log.stopped.side_effect = [False, False, False, False, True]
            with self.assertRaises(InterruptedError):
                build_game(
                    game,
                    output,
                    game_scope(game, None),
                    output_hash(output),
                    log,
                    engine="MVMZ",
                    inputs=list,
                )
            self.assertEqual(
                log.call_args_list[-1].args[0],
                "2/4 · data/data.rbpack · 1.0 of 5.0 KB",
            )
            self.assertEqual(output.read_bytes(), previous)
            self.assertEqual(
                sorted(path.name for path in root.iterdir()), ["Game", "Game-game.zip"]
            )
            self.assertEqual((game / "data/data.rbpack").read_bytes(), pack)

    def test_a_game_file_the_build_cannot_open_is_named_with_what_to_do(self):
        # A picture the user may not read, or on Windows one another program
        # holds, showed beside the button as "[Errno 13] Permission denied:
        # '<full path>'".
        with TemporaryDirectory() as folder:
            root = Path(folder)
            game = root / "Game"
            (game / "img/pictures").mkdir(parents=True)
            (game / "data").mkdir()
            (game / "data/Map001.json").write_text("{}", encoding="utf-8")
            picture = game / "img/pictures/sign.png"
            picture.write_bytes(b"png")
            output = root / "Game-game.zip"

            def build():
                build_game(
                    game,
                    output,
                    game_scope(game, None),
                    output_hash(output),
                    lambda _message: None,
                    engine="MVMZ",
                    inputs=list,
                )

            build()
            previous = output.read_bytes()
            with (
                system.held_open(picture, attempts=99),
                self.assertRaises(ValueError) as failed,
            ):
                build()
            # Both methods show a ValueError's message as it is.
            message = str(failed.exception)
            self.assertIn("img/pictures/sign.png", message)
            self.assertIn("build again", message)
            self.assertNotIn(folder, message)
            self.assertNotIn("Errno", message)
            self.assertEqual(output.read_bytes(), previous)
            self.assertEqual(
                sorted(path.name for path in root.iterdir()), ["Game", "Game-game.zip"]
            )

    def test_patch_asset_receipts_and_explicit_fonts_bind_exact_safe_runtime_paths(
        self,
    ):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            image = root / "www/img/pictures/Menu.png"
            image.parent.mkdir(parents=True)
            image.write_bytes(b"generated image bytes")
            font = root / "www/fonts/Translation.woff2"
            font.parent.mkdir(parents=True)
            font.write_bytes(b"generated font bytes")
            index = root / ".dazedtl/image_manager/guided/inventory.sqlite3"
            index.parent.mkdir(parents=True)
            row = {
                "runtime": image.relative_to(root).as_posix(),
                "applied": {"runtimeHash": digest(image.read_bytes())},
            }
            with closing(sqlite3.connect(index)) as db:
                db.execute("CREATE TABLE assets (data TEXT)")
                db.execute("INSERT INTO assets VALUES (?)", (json.dumps(row),))
                db.commit()
            self.assertEqual(applied_assets(root), ["www/img/pictures/Menu.png"])
            self.assertEqual(
                runtime_asset(root, "www/fonts/Translation.woff2"),
                "www/fonts/Translation.woff2",
            )
            # A VX Ace game's images are in Graphics, which refused its
            # applied images and so the whole patch.
            title = root / "Graphics/Titles1/title.png"
            title.parent.mkdir(parents=True)
            title.write_bytes(b"generated title")
            self.assertEqual(
                runtime_asset(root, "Graphics/Titles1/title.png"),
                "Graphics/Titles1/title.png",
            )
            for name in (
                ".dazedtl/image_manager/guided/inventory.sqlite3",
                "www/fonts/../fonts/Translation.woff2",
                "images/title.png",
            ):
                with self.assertRaises(ValueError):
                    runtime_asset(root, name)
            # An applied image ships wherever the game keeps it, which only a
            # typed path must name a player image folder for. One in a folder
            # decoded from the game's archives, or where no ZIP may hold a
            # file, never ships loose.
            (root / ".gitattributes").write_text(
                "/decoded export-ignore dazedtl-decoded-images\n", encoding="utf-8"
            )
            for name in ("images/title.png", "decoded/title.png", "save/title.png"):
                (root / name).parent.mkdir()
                (root / name).write_bytes(b"translated " + name.encode())
                row = {
                    "runtime": name,
                    "applied": {"runtimeHash": digest((root / name).read_bytes())},
                }
                with closing(sqlite3.connect(index)) as db:
                    db.execute("INSERT INTO assets VALUES (?)", (json.dumps(row),))
                    db.commit()
            self.assertEqual(
                applied_assets(root), ["images/title.png", "www/img/pictures/Menu.png"]
            )
            image.write_bytes(b"later image edit")
            with self.assertRaisesRegex(ValueError, "applied image changed"):
                applied_assets(root)

    def test_ace_release_requires_complete_receipt_matching_current_json_and_native_bytes(
        self,
    ):
        with TemporaryDirectory() as folder:
            root, work = Path(folder) / "game", Path(folder) / "work"
            write_json(
                root / "ace_json/Items.json", [{"name": "generated translation"}]
            )
            data = root / "Data/Items.rvdata2"
            data.parent.mkdir()
            data.write_bytes(b"\x04\x08generated native data")
            script = root / "ace_json/scripts/1_Main.rb"
            script.parent.mkdir()
            script.write_text("generated script", encoding="utf-8")
            (root / "Data/Scripts.rvdata2").write_bytes(b"\x04\x08generated scripts")
            native = {
                "source": str(root),
                "data": str(root / "ace_json"),
                "engine": "ACE",
            }
            self.assertFalse(packing_state(native, work)["current"])
            receipt = {
                "source": str(root),
                "inputs": packing_inputs(native),
                "outputs": evidence(
                    root, ["Data/Items.rvdata2", "Data/Scripts.rvdata2"]
                ),
            }
            # A receipt from before packing wrote Game.ini's title would ship
            # the original caption, and one from before packing wrote text
            # variables as Ruby strings a game that freezes at them.
            for version, current in ((None, False), (2, False), (3, True)):
                receipt["version"] = version
                write_json(work / "ace-packing.json", receipt)
                self.assertEqual(packing_state(native, work)["current"], current)
            # A script translated after packing needs packing again too.
            script.write_text("later script translation", encoding="utf-8")
            self.assertFalse(packing_state(native, work)["current"])
            receipt["inputs"] = packing_inputs(native)
            write_json(work / "ace-packing.json", receipt)
            self.assertTrue(packing_state(native, work)["current"])
            write_json(root / "ace_json/Items.json", [{"name": "later fitting edit"}])
            self.assertFalse(packing_state(native, work)["current"])
            receipt["inputs"] = packing_inputs(native)
            write_json(work / "ace-packing.json", receipt)
            data.write_bytes(b"\x04\x08later native edit")
            self.assertFalse(packing_state(native, work)["current"])
            write_json(root / "ace_json/Actors.json", [{"name": "new JSON export"}])
            receipt["inputs"] = packing_inputs(native)
            write_json(work / "ace-packing.json", receipt)
            self.assertFalse(packing_state(native, work)["current"])

    def test_patch_plan_binds_owner_git_sources_and_runtime_before_checkpointing(
        self,
    ):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            game, workspace = root / "game", root / "profile"
            write_json(game / "data.json", {"line": "translated"})
            manifest_path = ".dazedtl/guided/runtime-manifest.json"
            write_json(game / manifest_path, {"files": {"data.json": {}}})
            write_json(lifecycle_path(workspace, "owner"), {"version": 1})

            # Guided bound data.json's working copy to the original version
            # it came from; a game update then moved `original`. Releases
            # failed as if a new request plan were needed.
            def git(*arguments):
                return subprocess.run(
                    ["git", "-C", str(game), *arguments],
                    capture_output=True,
                    encoding="utf-8",
                    check=True,
                ).stdout.strip()

            git("init", "-q", "-b", "original")
            identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
            write_json(game / "data.json", {"line": "1.0"})
            git("add", "data.json")
            git(*identity, "commit", "-qm", "1.0")
            bound = git("rev-parse", "original:data.json")
            write_json(game / "data.json", {"line": "1.1"})
            git(*identity, "commit", "-qam", "1.1")
            write_json(game / "data.json", {"line": "translated"})
            real = TranslationEngine.__new__(TranslationEngine)
            real.original_trees = RepositoryStatusCache(stable=True)
            inputs = {
                "version": 1,
                "inputs": {
                    "data.json": {
                        "relative": "data.json",
                        "identity": {"original": bound},
                    }
                },
            }
            write_json(workspace / "inputs.json", inputs)
            status = {
                "repo_root": str(game),
                "configured": True,
                "original_version": "1.0",
                "translation_version": "1.0",
                "current_branch": "main",
                "translation_branch": "main",
                "original_commit": "original",
                "translation_commit": "before",
            }
            engine = SimpleNamespace(
                source=root / "engine",
                git_status=lambda *_: dict(status),
                verify_bindings=real.verify_bindings,
                runtime_paths=lambda manifest: list(manifest["files"]),
                outside_edits=Mock(),
                checkpoint=Mock(
                    side_effect=lambda *_: (
                        status.update(translation_commit="after") or "after"
                    )
                ),
            )
            payload = {
                "version": 1,
                "project_id": "owner",
                "source": str(game),
                "manifest": manifest_path,
                "evidence": evidence(game, [manifest_path, "data.json"]),
                "git": git_identity(status),
                "source_inputs": "inputs.json",
                "source_inputs_sha256": digest(inputs),
                "output": str(root / "release.zip"),
                "output_hash": None,
            }
            write_json(workspace / "release-plan.json", payload)
            plan = {
                "source": str(game),
                "options": {},
                "action": "release_patch",
                "arguments": {"plan": "release-plan.json", "sha256": digest(payload)},
            }

            def run():
                return execute(
                    engine,
                    workspace,
                    {"id": "job", "project_id": "owner"},
                    plan,
                    lambda: False,
                )

            for change in ("owner", "git", "inputs", "runtime"):
                with self.subTest(change=change):
                    changed = (
                        {**payload, "project_id": "other"}
                        if change == "owner"
                        else payload
                    )
                    write_json(workspace / "release-plan.json", changed)
                    plan["arguments"]["sha256"] = digest(changed)
                    status["original_commit"] = (
                        "changed" if change == "git" else "original"
                    )
                    write_json(
                        workspace / "inputs.json",
                        {**inputs, "retired_runs": ["old"]}
                        if change == "inputs"
                        else inputs,
                    )
                    write_json(
                        game / "data.json",
                        {"line": "changed" if change == "runtime" else "translated"},
                    )
                    with self.assertRaises(ValueError):
                        run()
                    engine.checkpoint.assert_not_called()
            write_json(game / "data.json", {"line": "translated"})

            def package(_source, _options, _manifest, target, original_names=()):
                path = target / "patch.zip"
                with zipfile.ZipFile(path, "w") as archive:
                    archive.write(game / "data.json", "data.json")
                return {"path": str(path), "commit": "after", "paths": ["data.json"]}

            engine.package = package
            result = run()
            self.assertTrue(available(result))
            # Edits made outside DazedTL go first, then the release's own
            # checkpoint takes the manifest's files into the patch.
            engine.outside_edits.assert_called_once()
            self.assertEqual(engine.checkpoint.call_args.args[2], ["data.json"])
            state = lifecycle(workspace, "owner")
            self.assertEqual(state["guided_release"]["path"], str(root / "release.zip"))
            self.assertEqual(read_json(game / "data.json"), {"line": "translated"})
            # The saved ZIP stays current until its runtime files change or
            # another image is applied; one saved before inputs were recorded
            # cannot be compared.
            release = state["guided_release"]
            self.assertTrue(current(release, game))
            legacy = {key: value for key, value in release.items() if key != "inputs"}
            self.assertIsNone(current(legacy, game))
            image = game / "img/pictures/Menu.png"
            image.parent.mkdir(parents=True)
            image.write_bytes(b"applied image")
            index = game / ".dazedtl/image_manager/guided/inventory.sqlite3"
            index.parent.mkdir(parents=True)
            row = {
                "runtime": "img/pictures/Menu.png",
                "applied": {"runtimeHash": digest(image.read_bytes())},
            }
            with closing(sqlite3.connect(index)) as db:
                db.execute("CREATE TABLE assets (data TEXT)")
                db.execute("INSERT INTO assets VALUES (?)", (json.dumps(row),))
                db.commit()
            self.assertFalse(current(release, game))
            index.unlink()
            self.assertTrue(current(release, game))
            # A checkpoint restore writes the bytes the archive holds again.
            data = game / "data.json"
            data.write_bytes(data.read_bytes())
            os.utime(data, ns=(1, 1))
            self.assertTrue(current(release, game))
            write_json(game / "data.json", {"line": "edited later"})
            self.assertFalse(current(release, game))

    def test_releases_wait_only_for_a_gameupdate_config_that_cannot_be_written(self):
        # Writing the config first means a repository origin just named is
        # used; a game whose GameUpdate is off, or whose file was edited by
        # hand, still builds.
        calls, current = [], {}
        engine = SimpleNamespace(
            game_update=lambda _root, _defaults, action=None, _repo=None: (
                calls.append(action) or current
            )
        )
        busy = {"value": False}
        update = GameUpdate(
            SimpleNamespace(
                project=lambda _: (None, SimpleNamespace(root=Path("game"))),
                jobs=SimpleNamespace(
                    running=lambda *_: busy["value"],
                    busy=lambda *_, **_options: busy["value"],
                ),
                projects=SimpleNamespace(data={"projects": []}),
                settings=SimpleNamespace(
                    game_update=dict,
                    adapter=SimpleNamespace(
                        running=lambda: False, operations=SimpleNamespace(jobs={})
                    ),
                ),
                engine=engine,
            )
        )
        for state in ("needs_repo", "pending"):
            current.update(ABSENT, state=state)
            with self.assertRaises(ValueError):
                update.require_ready("project")
        for state in ("absent", "unconfigured", "edited", "ready"):
            current.update(ABSENT, state=state)
            update.require_ready("project")
        self.assertEqual(calls.count("sync"), 6)
        # A running operation owns the game, so nothing writes beside it.
        busy["value"] = True
        update.sync("project")
        self.assertEqual(calls.count("sync"), 6)
        with self.assertRaises(ValueError):
            update.act("project", "save", "other")

    def test_destinations_and_atomic_publication_preserve_the_previous_release(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            game, workspace, engine = (
                root / name for name in ("game", "profile", "engine")
            )
            for protected in (game, workspace, engine):
                protected.mkdir()
                with self.assertRaises(ValueError):
                    destination(game, workspace, engine, str(protected / "release.zip"))
            output = destination(game, workspace, engine, str(root / "release.zip"))
            output.write_bytes(b"previous archive")
            expected = output_hash(output)
            staged = root / "staged.zip"
            with zipfile.ZipFile(staged, "w") as archive:
                archive.writestr("data/Items.json", "[]")
            with self.assertRaises(InterruptedError):
                publish(staged, output, expected, stopped=lambda: True)
            self.assertEqual(output.read_bytes(), b"previous archive")
            output.write_bytes(b"new user archive")
            with self.assertRaises(ValueError):
                publish(staged, output, expected)
            self.assertEqual(output.read_bytes(), b"new user archive")
            with (
                patch(
                    "dazedtl.translation.release.os.replace",
                    side_effect=OSError("generated replacement failure"),
                ),
                self.assertRaises(OSError),
            ):
                publish(staged, output, output_hash(output))
            self.assertEqual(output.read_bytes(), b"new user archive")
            self.assertTrue(staged.is_file())
            result = publish(staged, output, output_hash(output))
            self.assertTrue(available(result))
            self.assertFalse(staged.exists())
            output.write_bytes(b"replaced externally")
            self.assertFalse(available(result))
            output.unlink()
            self.assertFalse(available(result))

    def test_assistant_led_release_builds_what_its_review_read(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            game, workspace = root / "Game", root / "profile"
            for name in ("Game.exe", "Game_Data/resources.assets"):
                (game / name).parent.mkdir(parents=True, exist_ok=True)
                (game / name).write_text("original", encoding="utf-8")
            original_files.record(game, original_files.FOUND)
            # The translation's files ship beside the game's; notes added to
            # the folder while working stay out, whatever the engine.
            name = "BepInEx/plugins/GameTL.dll"
            plugin = game / name
            plugin.parent.mkdir(parents=True)
            plugin.write_text("plugin", encoding="utf-8")
            (game / "notes.txt").write_text("my notes", encoding="utf-8")
            # An image applied into a folder the assistant decoded, which
            # Guided's image folders don't hold, keeps the ZIPs current.
            image = "decoded/title.png"
            (game / "decoded").mkdir()
            (game / image).write_bytes(b"translated title")
            index = game / ".dazedtl/image_manager/guided/inventory.sqlite3"
            index.parent.mkdir(parents=True)
            applied = {"runtimeHash": digest((game / image).read_bytes())}
            row = {"runtime": image, "applied": applied}
            with closing(sqlite3.connect(index)) as db:
                db.execute("CREATE TABLE assets (data TEXT)")
                db.execute("INSERT INTO assets VALUES (?)", (json.dumps(row),))
                db.commit()
            write_json(
                lifecycle_path(workspace, "owner"),
                {"version": 1, "runtime_manifest": "patch-files.json"},
            )
            write_json(game / "patch-files.json", {"files": {}})
            status = {
                "repo_root": str(game.resolve()),
                "configured": True,
                "original_version": "1.0",
                "translation_version": "1.0",
                "current_branch": "main",
                "translation_branch": "main",
                "original_commit": "original",
                "translation_commit": "after",
            }

            def package(_source, _options, _manifest, target, original_names=()):
                path = Path(target) / "after.zip"
                with zipfile.ZipFile(path, "w") as archive:
                    archive.write(plugin, name)
                    archive.write(game / image, image)
                return {"path": str(path), "commit": "after", "paths": [name, image]}

            engine = SimpleNamespace(
                source=root / "engine",
                detect=lambda _root: "Unity",
                git_status=lambda *_: dict(status),
                patch_files=lambda *_args, **_kwargs: {
                    "files": [name, image],
                    "omitted": [],
                    "updater_stamp": None,
                },
                runtime_paths=lambda manifest: list(manifest["files"]),
                outside_edits=Mock(),
                checkpoint=Mock(return_value="after"),
                package=package,
            )
            ready = Mock(return_value=[])
            releases = AssistantRelease(
                SimpleNamespace(
                    workspace=workspace,
                    engine=engine,
                    project=lambda _id: (
                        {"method": "len"},
                        SimpleNamespace(root=game, read=lambda: {"options": {}}),
                    ),
                    game_update=SimpleNamespace(require_ready=Mock()),
                    window_titles=SimpleNamespace(sync=Mock()),
                    idle=Mock(),
                    unfinished_reasons=ready,
                )
            )
            self.assertEqual(releases.form("owner")["directory"], str(root))

            def build(kind, preview):
                job = {"id": "job-" + kind, "project_id": "owner"}
                plan = {
                    "source": str(game),
                    "options": {},
                    "action": "release" if kind == "game" else "package",
                    "arguments": {"plan": preview["plan"], "sha256": preview["sha256"]},
                }
                return execute(engine, workspace, job, plan, lambda: False)

            output = str(root / "Game-game.zip")
            preview = releases.preview("owner", "game", output)
            self.assertEqual(
                preview["paths"],
                [name, "Game.exe", "Game_Data/resources.assets", image],
            )
            self.assertIn(
                "notes.txt", [row["path"] for row in preview["package"]["exclusions"]]
            )
            # A build refuses a plan its review didn't save, and contents that
            # changed after the review.
            with self.assertRaisesRegex(ValueError, "plan changed"):
                build("game", {**preview, "sha256": "0" * 64})
            plugin.write_text("plugin, edited", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "contents"):
                build("game", preview)
            build("game", releases.preview("owner", "game", output))
            with zipfile.ZipFile(output) as archive:
                self.assertEqual(
                    sorted(archive.namelist()),
                    [
                        "Game-game/" + name,
                        "Game-game/Game.exe",
                        "Game-game/Game_Data/resources.assets",
                        "Game-game/" + image,
                    ],
                )
            # The patch is the assistant's package saved where the user
            # chose; a file that appeared there after the review is not
            # replaced.
            patch_output = str(root / "Game-patch.zip")
            # A patch that can't exist says why in the user's terms; the
            # helper keeps the assistant's.
            ready.side_effect = PackageRefusal(
                "Register the manifest first.", "Your assistant sets up first."
            )
            with self.assertRaisesRegex(ValueError, "^Your assistant sets up first.$"):
                releases.preview("owner", "patch", patch_output)
            ready.side_effect = None
            # One the assistant hasn't finished, with no QA recorded, is
            # built anyway: its review lists what's left. It waited for QA
            # however long the assistant took, and Guided's patch never does.
            ready.return_value = ["The patch waits for your assistant's QA."]
            preview = releases.preview("owner", "patch", patch_output)
            self.assertEqual(ready.call_count, 2)
            self.assertEqual(preview["paths"], [name, image])
            self.assertEqual(preview["unfinished"], ready.return_value)
            Path(patch_output).write_bytes(b"someone else's file")
            with self.assertRaisesRegex(ValueError, "destination changed"):
                build("patch", preview)
            Path(patch_output).unlink()
            build("patch", releases.preview("owner", "patch", patch_output))
            with zipfile.ZipFile(patch_output) as archive:
                self.assertEqual(archive.namelist(), [name, image])
            state = lifecycle(workspace, "owner")
            rows = releases.view("owner", game, state)["artifacts"]
            self.assertEqual(
                [(row["kind"], row["path"], row["current"]) for row in rows],
                [("game", output, True), ("patch", patch_output, True)],
            )
            # A patch 2.76.0 packaged kept what its build's look saw and the
            # user's answer, which nothing shows any more: it lists as any.
            state["delivery"]["launch"] = {
                "state": "seen",
                "at": "2026-11-30T09:00:00+00:00",
                "answer": {"choice": "without", "by": "user", "at": "2026-11-30"},
            }
            self.assertEqual(releases.view("owner", game, state)["artifacts"], rows)
            self.assertNotIn("launch", rows[1])
            # An undo, a game update or a new write outdates the patch,
            # which stays listed.
            outdate_patch(state)
            rows = releases.view("owner", game, state)["artifacts"]
            self.assertEqual([row["current"] for row in rows], [True, False])
            plugin.write_text("translated again", encoding="utf-8")
            rows = releases.view("owner", game, state)["artifacts"]
            self.assertEqual([row["current"] for row in rows], [False, False])
            # The renderer gets the patch's identity, not its file stamps.
            self.assertNotIn("inputs", lifecycle_view(state)["delivery"])
            self.assertNotIn("release", lifecycle_view(state))

    def test_a_clean_game_zip_reads_outdated_once_a_checkpoint_adds_a_file(self):
        # Its inputs are only the translation's files, so a game update that
        # adds a map changes none of them; the checkpoint it made does.
        with TemporaryDirectory() as folder:
            root = Path(folder)
            game = root / "Game"
            (game / "data").mkdir(parents=True)
            write_json(game / "data/Map001.json", {"line": "translated"})
            (game / "Game.exe").write_text("game", encoding="utf-8")

            def git(*arguments):
                subprocess.run(["git", "-C", str(game), *arguments], check=True)

            def checkpoint():
                git("add", "-A")
                identity = ("-c", "user.name=T", "-c", "user.email=t@example.invalid")
                git(*identity, "commit", "-qm", "checkpoint")

            (game / "img").mkdir()
            (game / "img/title.png").write_bytes(b"title")
            git("init", "-q", "-b", "main")
            checkpoint()
            # An edit made outside DazedTL ships as it is, and the
            # checkpoint that later takes it in changes nothing.
            (game / "Game.exe").write_text("edited", encoding="utf-8")
            output = root / "Game-game.zip"
            release = build_game(
                game,
                output,
                game_scope(game, None),
                output_hash(output),
                lambda *_: None,
                engine="MVMZ",
                inputs=lambda: ["data/Map001.json"],
            )
            checkpoint()
            self.assertTrue(current(release, game))
            write_json(game / "data/Map002.json", {"line": "new map"})
            checkpoint()
            self.assertFalse(current(release, game))
            # Undoing it puts the game back as the ZIP holds it.
            (game / "data/Map002.json").unlink()
            checkpoint()
            self.assertTrue(current(release, game))
            # DazedTL's own records never ship, so committing them changes
            # nothing; a record saved before checkpoints were kept reads by
            # its inputs.
            write_json(game / ".dazedtl/glossary.json", {})
            checkpoint()
            self.assertTrue(current(release, game))
            (game / "img/title.png").write_bytes(b"updated title")
            checkpoint()
            self.assertFalse(current(release, game))
            self.assertTrue(current({**release, "checkpoint": None}, game))

    def test_preparing_an_mz_game_installs_the_tools_its_options_choose(self):
        # Assistant-led's preparation installed GameUpdate whatever the
        # project chose and never TL Inspector; preparing again applies a
        # changed choice, and a patch waits until the game matches.
        with TemporaryDirectory() as folder:
            temporary = Path(folder)
            game = temporary / "game"
            shutil.copytree(Path(__file__).parent / "fixtures/mz-game", game)
            (temporary / "profile").mkdir()
            engine = TranslationEngine(temporary / "profile")
            plugins = game / "js/plugins"
            options = {
                "mode": "agent",
                "include_images": False,
                "instructions": "",
                "include_glossary_base": False,
                "install_forge": False,
                "install_gameupdate": False,
                "install_tl_inspector": True,
            }
            engine.rpgmaker_prepare(game, options)
            self.assertFalse((game / "GameUpdate.bat").exists())
            # The update check stays as TL Inspector's loader; without
            # GameUpdate's config it checks nothing.
            self.assertTrue((plugins / "TLInspector.js").is_file())
            self.assertTrue((plugins / "TranslationUpdateCheck.js").is_file())
            self.assertIsNone(engine.setup_mismatch(game, options))
            options.update(install_gameupdate=True, install_tl_inspector=False)
            self.assertIn("rpgmaker_prepare", engine.setup_mismatch(game, options)[0])
            engine.rpgmaker_prepare(game, options)
            self.assertTrue((game / "GameUpdate.bat").is_file())
            self.assertFalse((plugins / "TLInspector.js").exists())
            self.assertIsNone(engine.setup_mismatch(game, options))
            options.update(install_gameupdate=False)
            engine.rpgmaker_prepare(game, options)
            self.assertFalse((game / "gameupdate").exists())
            self.assertFalse((plugins / "TranslationUpdateCheck.js").exists())
            self.assertNotIn(
                "TranslationUpdateCheck",
                (game / "js/plugins.js").read_text(encoding="utf-8"),
            )
            self.assertIsNone(engine.setup_mismatch(game, options))

    def test_gameupdate_installs_only_where_it_updates_a_patch(self):
        # GameUpdate takes a WOLF game's Data.wolf out once it unpacks the
        # loose Data folder, a patch's repacked one too.
        self.assertIsNotNone(gameupdate_refusal("WOLF", ["Data.wolf", "Game.exe"]))
        self.assertIsNone(gameupdate_refusal("WOLF", ["Data/Picture.wolf"]))
        self.assertIsNone(gameupdate_refusal("Unity", ["Data.wolf"]))
        engine = TranslationEngine.__new__(TranslationEngine)
        on = {"mode": "agent", "install_gameupdate": True}
        off = {**on, "install_gameupdate": False}
        with TemporaryDirectory() as folder:
            game = Path(folder)
            for detected, refusal in (
                ("MVMZ", "rpgmaker_prepare"),
                ("Investigation pending", "recognizes"),
            ):
                engine.detect = lambda _root, name=detected: name
                with self.assertRaisesRegex(ValueError, refusal):
                    engine.gameupdate(game, on)
        del engine.detect
        # A KiriKiri game, which DazedTL knows by its xp3 archives, loads a
        # patch xp3 GameUpdate copies over it, and a Bakin game, known by its
        # pack, the files its patch's hook lays over what it unpacks. An
        # Electron TyranoScript game may keep tyrano/ packed in its app.asar.
        tyrano = asar({"index.html": b"", "tyrano/tyrano.js": b""})
        for engine_name, files, content in (
            ("KiriKiri", ["Data.xp3"], b""),
            ("Bakin", ["data", "data/data.rbpack"], b""),
            ("TyranoScript", ["resources", "resources/app.asar"], tyrano),
        ):
            with self.subTest(engine_name), TemporaryDirectory() as folder:
                game = Path(folder)
                (game / files[-1]).parent.mkdir(exist_ok=True)
                (game / files[-1]).write_bytes(content)
                self.assertEqual(engine.detect(game), engine_name)
                self.assertTrue(gameupdate_offered(engine_name))
                # The stand-in gateway's write is open, as the suite's write
                # check asks of a game.
                opened = game_write.writing.set(frozenset({str(game)}))
                self.addCleanup(game_write.writing.reset, opened)
                written = []
                with patch("dazedtl.compatibility.game_write.write_game") as write_game:
                    write_game.return_value.__enter__.return_value.wrote = (
                        lambda *names: written.extend(names)
                    )
                    self.assertIn("install", engine.setup_mismatch(game, on)[0])
                    engine.gameupdate(game, on)
                    self.assertIsNone(engine.setup_mismatch(game, on))
                    self.assertTrue((game / "gameupdate/patch.sh").is_file())
                    self.assertFalse((game / "UberWolfCli.exe").exists())
                    # The write names what it installed, so its checkpoint takes
                    # the files into the patch.
                    self.assertLessEqual(
                        {
                            "GameUpdate.bat",
                            "gameupdate/patch.sh",
                            "gameupdate/enigma/Unpacker.cs",
                            "README.md",
                        },
                        set(written),
                    )
                    # Options that leave GameUpdate out take it out again, and the
                    # patch waits until they do; the player README stays.
                    (game / "gameupdate/patch-config.txt").write_text(
                        "repo=x", encoding="utf-8"
                    )
                    # A Windows run's own Git goes too, and the copy of the
                    # script a closed window leaves.
                    (game / "gameupdate/mingit/cmd").mkdir(parents=True)
                    (game / "gameupdate/mingit/cmd/git.exe").write_bytes(b"")
                    (game / "gameupdate/patch2.ps1").write_bytes(b"")
                    self.assertIn("take it out", engine.setup_mismatch(game, off)[0])
                    written.clear()
                    engine.gameupdate(game, off)
                self.assertIsNone(engine.setup_mismatch(game, off))
                self.assertEqual(
                    sorted(
                        path.relative_to(game).as_posix() for path in game.rglob("*")
                    ),
                    sorted([*files, "README.md"]),
                )
                self.assertLessEqual(
                    {
                        "GameUpdate.bat",
                        "gameupdate/patch.sh",
                        "gameupdate/patch-config.txt",
                    },
                    set(written),
                )
        # Another Electron game's archive, or one that isn't an ASAR, is no
        # TyranoScript game.
        for content in (
            asar({"index.html": b"", "js/tyrano.js": b""}),
            b"\4\0\0\0junk",
        ):
            with TemporaryDirectory() as folder:
                game = Path(folder)
                (game / "resources").mkdir()
                (game / "resources/app.asar").write_bytes(content)
                self.assertEqual(engine.detect(game), UNRECOGNIZED)
