"""Protect scoped handoff, stale reviews and all-or-nothing image application."""

import os
import shutil
import subprocess
import time
import unittest
import zipfile
from base64 import b64decode
from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
from io import BytesIO, StringIO
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from dazedtl import system
from dazedtl.api import views
from dazedtl.api.contracts.validation import check_response
from dazedtl.compatibility import original_files
from dazedtl.compatibility.images import ImageCompatibility
from dazedtl.foreign_work import ForeignWorkError
from dazedtl.images import ImageService, families, recipes, validation
from dazedtl.images import service as service_module
from dazedtl.images.inventory import png_metadata
from dazedtl.projects.store import Projects
from dazedtl.storage import write_bytes, write_json
from dazedtl.translation.files import digest, read_json
from dazedtl.translation.operations import lifecycle_path
from PIL import Image

from tests import budget_share
from tests.fixtures import old_backup
from tests.game_writes import game_write
from tests.test_image_families import TEXTS, backdrop, letter
from tests.test_image_families import png as rgba_png

# Background scans finish in milliseconds, but a slow Windows CI runner took
# over two seconds; like the probes, a stuck scan still fails within the
# suite's budget (scripts/test.mjs).
SCAN_SECONDS = budget_share(0.8)
RENDERER = ".dazedtl/image_translation_resources/scripts/render.py"
# Settings as Images reads them: a game without a recorded pair translates
# Japanese into their target.
SETTINGS = SimpleNamespace(
    language=lambda: "English", source_language=lambda: "Japanese"
)


def wait_until(finished, failure):
    """Polls `finished` until it is true, failing with `failure` after
    SCAN_SECONDS. The polls back off to 50 ms: each read of the Image
    Manager's state costs a Windows runner tens of milliseconds, so a tight
    loop spent the CPU and the lock the scan it waited on needed."""
    deadline = None if SCAN_SECONDS is None else time.monotonic() + SCAN_SECONDS
    delay = 0.001
    while not finished():
        if deadline is not None and time.monotonic() > deadline:
            raise AssertionError(failure)
        time.sleep(delay)
        delay = min(delay * 2, 0.05)


def png(color=(0, 0, 0, 0), size=(8, 8)):
    stream = BytesIO()
    Image.new("RGBA", size, color).save(stream, format="PNG")
    return stream.getvalue()


class FixtureImages:
    """A disk-only fixture boundary; no engine, provider or network imports."""

    def __init__(self):
        self.calls = []

    def profile(self, root, engine, image_root="", decoded=False):
        return {
            "id": "generic",
            "label": "Loose PNGs",
            "imageRoot": "img",
            "supported": True,
            "reason": "",
            "context": "",
        }

    def key(self, *_):
        return None

    def inventory(self, root, profile, stopped):
        for path in sorted((root / "img").rglob("*.png")):
            if stopped():
                return
            relative = path.relative_to(root).as_posix()
            yield {
                "id": relative,
                "path": relative,
                "runtime": relative,
                "destination": relative,
                "editable": ".dazedtl/images/" + relative,
                "profile": "generic",
                "encrypted": False,
            }

    def source_bytes(self, root, row, key):
        return (root / row["runtime"]).read_bytes()

    def original_bytes(self, root, row, key, runtime=None):
        return ImageCompatibility.original_bytes(self, root, row, key, runtime)

    def prepare(self, root, profile, rows, key, copies=None):
        completed, skipped = 0, 0
        for row in rows:
            target = root / row["editable"]
            if target.exists():
                skipped += 1
            else:
                write_bytes(target, (root / row["runtime"]).read_bytes())
                completed += 1
        return {"completed": completed, "skipped": skipped, "errors": []}

    def apply(self, root, profile, rows, key):
        self.calls.append([row["id"] for row in rows])
        for row in rows:
            write_bytes(root / row["runtime"], (root / row["editable"]).read_bytes())
        return {"completed": len(rows), "skipped": 0, "errors": []}

    def restore(self, root, rows, originals=None):
        for row in rows:
            write_bytes(
                root / row["runtime"],
                (root / row["runtimeBackup"]).read_bytes()
                if row.get("runtimeBackup")
                else (originals or {})[row["runtime"]],
            )
        return {"completed": len(rows), "errors": []}

    def output_hash(self, root, row, key):
        return digest((root / row["editable"]).read_bytes())

    def skill(self, *_):
        return "Review every PNG in the editable folder using original pixels."

    def census_reference(self):
        return "fixture-image-methodology.md"


class ImageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.game = self.root / "game"
        write_bytes(self.game / "img/A.png", png())
        write_bytes(self.game / "img/B.png", png((1, 2, 3, 100)))
        self.profile = self.root / "profile"
        self.projects = Projects(self.profile)
        self.project = self.projects.open({"source": str(self.game), "engine": "MVMZ"})
        self.identity = self.project["id"]
        self.adapter = FixtureImages()
        self.translation = SimpleNamespace(
            workspace=self.profile,
            idle=lambda *_: None,
            clean_drafts=lambda *_: None,
            writable=lambda _: None,
        )
        self.backend = SimpleNamespace(
            source=self.root / "engine", context=nullcontext, game_write=game_write
        )
        self.service = ImageService(
            self.projects,
            self.translation,
            SETTINGS,
            self.backend,
            adapter=self.adapter,
        )
        self.scan()
        # A project set up before original files were kept in Git reads its
        # backup.
        write_json(
            lifecycle_path(self.profile, self.identity),
            {"version": 1, "source_backup": old_backup.snapshot(self.game)},
        )

    def scan(self):
        self.service.action(self.identity, "scan")
        wait_until(
            lambda: self.service.state(self.identity)["job"]["status"] != "running",
            "Fixture scan did not finish.",
        )
        self.assertEqual(self.service.state(self.identity)["job"]["status"], "complete")

    def choose(self, identities):
        state = self.service.state(self.identity)
        return self.service.update(
            self.identity, state["revision"], {"selection": identities}
        )

    def request(self, action, identities=None):
        if identities is not None:
            self.choose(identities)
        result = self.service.action(self.identity, action, {"scope": "selected"})
        # A copied task's reply must match the contract the renderer validates.
        check_response("images_action", views.image_action(result))
        return read_json(Path(result["request"])), result

    def report(self, request, rows, complete=False):
        write_json(
            request["report"],
            {
                "version": 1,
                "kind": request["kind"],
                "projectId": self.identity,
                "requestId": request["id"],
                "inventoryRevision": request["inventoryRevision"],
                "complete": complete,
                "assets": rows,
            },
        )
        return self.service.action(
            self.identity,
            "refresh_findings" if request["kind"] == "discovery" else "refresh_results",
        )

    def recipe(self, asset, candidate, check=None, renderer=b"# fixture renderer"):
        """Saves the recipe an assistant leaves for an edited image."""
        write_bytes(self.game / RENDERER, renderer)
        path = self.game / ".dazedtl/image_translation_resources/manifest.json"
        manifest = read_json(path) if path.exists() else {"version": 1, "recipes": {}}
        manifest["recipes"][asset["id"]] = {
            "output": digest(candidate),
            "command": ["{python}", RENDERER, asset["id"], "{output}"],
            "inputs": {
                RENDERER: digest(renderer),
                asset["frozen"]: asset["frozenHash"],
            },
            "check": check or {"text": [[0, 0, 8, 8]]},
        }
        write_json(path, manifest)

    def reviewed_candidate(
        self, identity="img/A.png", color=(2, 3, 4, 100), candidate=None
    ):
        self.choose([identity])
        self.service.action(self.identity, "prepare")
        request, _ = self.request("edit_task")
        candidate = candidate or png(color)
        write_bytes(self.game / request["assets"][0]["editable"], candidate)
        self.recipe(request["assets"][0], candidate)
        self.report(
            request,
            [
                {
                    "id": identity,
                    "sourceHash": request["assets"][0]["sourceHash"],
                    "candidateHash": digest(candidate),
                    "status": "edited",
                    "reason": "",
                    "review": {
                        "version": 1,
                        "visual": True,
                        "alpha": True,
                        "protectedPixels": True,
                        "layout": True,
                        "evidence": "Compared original/candidate at native resolution.",
                    },
                }
            ],
            True,
        )
        return candidate

    def test_selection_and_scoped_handoff_survive_filters_and_restart(self):
        unselected = self.service.state(self.identity)["observationRevision"]
        self.choose(["img/A.png"])
        state = self.service.state(self.identity)
        self.scan()
        scanned = self.service.state(self.identity)
        self.assertEqual(state["revision"], scanned["revision"])
        # A scan reloads the images; the user's own choices never do.
        self.assertEqual(unselected, state["observationRevision"])
        self.assertNotEqual(
            state["observationRevision"], scanned["observationRevision"]
        )
        self.service.update(
            self.identity,
            state["revision"],
            {"view": {"query": "B", "workflowMode": "manual", "scroll": 230}},
        )
        self.assertEqual(
            scanned["observationRevision"],
            self.service.state(self.identity)["observationRevision"],
        )
        searched = self.service.list(self.identity, query="B")
        self.assertEqual(searched["selectedMatched"], 0)
        # The view switch counts each view within the same search.
        self.assertEqual(
            searched["views"],
            {
                "all": 1,
                "list": 0,
                "uncertain": 0,
                "backgroundLettering": 0,
                "ready": 0,
                "applied": 0,
                "noted": 0,
            },
        )
        self.assertEqual(self.service.list(self.identity)["views"]["list"], 1)
        reopened = ImageService(
            self.projects,
            self.translation,
            SETTINGS,
            self.backend,
            adapter=self.adapter,
        )
        state = reopened.state(self.identity)
        self.assertEqual(state["selection"], ["img/A.png"])
        self.assertEqual(state["view"]["scroll"], 230)
        request, result = self.request("discovery_task")
        self.assertEqual([row["id"] for row in request["assets"]], ["img/A.png"])
        self.assertIn("Copying this task did not start an agent", result["text"])
        # Refreshing before the assistant saves a report leaves the task waiting.
        early = reopened.action(self.identity, "refresh_findings")["state"]
        self.assertEqual(early["discovery"]["status"], "awaiting_results")
        self.assertEqual(early["discovery"]["errors"], [])
        with self.assertRaisesRegex(ValueError, "expired"):
            reopened.action(self.identity, "apply", {"token": "foreign"})
        # The copy says what it expects back, for the assistant task list.
        self.assertEqual(
            result["handoff"],
            {
                "kind": "image_discovery",
                "requestId": request["id"],
                "expects": [request["report"]],
            },
        )
        # Returning to the window picks up a saved report, validated as
        # Refresh results does; a rejected one is reported once, not retried.
        report = {
            "version": 1,
            "kind": "discovery",
            "projectId": "another-project",
            "requestId": request["id"],
            "inventoryRevision": request["inventoryRevision"],
            "complete": True,
            "assets": [
                {
                    "id": "img/A.png",
                    "sourceHash": request["assets"][0]["sourceHash"],
                    "classification": "recommended",
                    "method": "visual",
                    "examined": True,
                    "reason": "Japanese label",
                    "evidence": "contact sheet 1, cell 1",
                    "variants": [],
                }
            ],
        }
        write_json(request["report"], report)
        reopened.recheck(self.identity)
        rejected = reopened.state(self.identity)["discovery"]
        self.assertEqual(rejected["status"], "awaiting_results")
        self.assertIn("belongs to another", rejected["rejected"])
        with patch.object(
            reopened, "_refresh_report", side_effect=AssertionError("retried")
        ):
            reopened.recheck(self.identity)
        write_json(request["report"], {**report, "projectId": self.identity})
        reopened.recheck(self.identity)
        imported = reopened.state(self.identity)["discovery"]
        self.assertEqual(imported["status"], "complete")
        self.assertNotIn("rejected", imported)

    def test_investigation_ticks_recommendations_and_translation_makes_its_copies(
        self,
    ):
        # Protect the four steps: recommendations arrive ticked once, the
        # translation task needs no separate copy step, and Apply takes only
        # the list's translated images.
        result = self.service.action(
            self.identity, "discovery_task", {"scope": "remaining"}
        )
        request = read_json(Path(result["request"]))
        hashes = {row["id"]: row["sourceHash"] for row in request["assets"]}
        found = [
            {
                "id": identity,
                "sourceHash": hashes[identity],
                "classification": classification,
                "method": "visual",
                "examined": True,
                "reason": "",
                "evidence": "contact sheet 1",
                "variants": [],
            }
            for identity, classification in (
                ("img/A.png", "recommended"),
                # Scene sound effects are a finding of their own, never ticked.
                ("img/B.png", "sound_effects"),
            )
        ]
        # A report saved on the way holds the images still to come as not
        # examined, so the copied task keeps waiting for them.
        later = {**found[1], "classification": "not_examined", "examined": False}
        state = self.report(request, [found[0], later])["state"]
        self.assertEqual(state["discovery"]["status"], "partial")
        # Recommendations open the list in a view the user never chose.
        self.assertTrue(state["view"]["showSelected"])
        # A report that answers every image completes without its flag, and
        # leaves the view the user is browsing as it was.
        self.service.update(
            self.identity,
            state["revision"],
            {
                "view": {
                    "showSelected": False,
                    "status": "all",
                    "folder": "img",
                    "query": "B",
                    "scroll": 120,
                }
            },
        )
        state = self.report(request, found)["state"]
        self.assertEqual(state["discovery"]["status"], "complete")
        self.assertEqual(state["selection"], ["img/A.png"])
        self.assertEqual(
            {
                key: state["view"][key]
                for key in ("showSelected", "status", "folder", "query", "scroll")
            },
            {
                "showSelected": False,
                "status": "all",
                "folder": "img",
                "query": "B",
                "scroll": 120,
            },
        )
        # An image the user took out stays out when the report saves again.
        self.choose([])
        found[0]["reason"] = "Japanese title"
        write_json(request["report"], {**read_json(request["report"]), "assets": found})
        self.service.recheck(self.identity)
        self.assertEqual(self.service.state(self.identity)["selection"], [])
        with self.assertRaisesRegex(ValueError, "Every image has been investigated"):
            self.service.action(self.identity, "discovery_task", {"scope": "remaining"})
        self.choose(["img/A.png"])
        editing, _ = self.request("edit_task")
        self.assertTrue((self.game / ".dazedtl/images/img/A.png").is_file())
        # A list a click replaced in earlier versions gets the copied
        # translation task's images back once.
        saved = self.game / ".dazedtl/image_manager/guided/state.json"
        legacy = read_json(saved)
        del legacy["listVersion"]
        write_json(saved, {**legacy, "selection": ["img/B.png"]})
        self.assertEqual(
            ImageService(
                self.projects,
                self.translation,
                SETTINGS,
                self.backend,
                adapter=self.adapter,
            ).state(self.identity)["selection"],
            ["img/B.png", "img/A.png"],
        )
        self.reviewed_candidate()
        # Investigating all images again starts over instead of handing out or
        # resuming the finished investigation, and its findings replace the
        # list, except for images already translated.
        self.choose(["img/A.png", "img/B.png"])
        again = self.service.action(self.identity, "discovery_task", {"scope": "all"})
        redo = read_json(Path(again["request"]))
        self.assertNotEqual(redo["id"], request["id"])
        self.assertEqual(redo["resumeReport"], "")
        self.assertIn("starts over", again["text"])
        hashes = {row["id"]: row["sourceHash"] for row in redo["assets"]}
        state = self.report(
            redo,
            [
                {
                    **found[0],
                    "classification": "uncertain",
                    "sourceHash": hashes["img/A.png"],
                },
                # Set aside unexamined, it is settled rather than left to investigate.
                {
                    **found[1],
                    "classification": "excluded",
                    "examined": False,
                    "method": "",
                    "sourceHash": hashes["img/B.png"],
                },
            ],
        )["state"]
        self.assertEqual(
            (state["selection"], state["counts"]["notExamined"]), (["img/A.png"], 0)
        )
        self.choose(["img/A.png", "img/B.png"])
        preview = self.service.action(
            self.identity, "preview_apply", {"ready_only": True}
        )["preview"]
        self.assertEqual(
            ([row["id"] for row in preview["assets"]], preview["blocked"]),
            (["img/A.png"], []),
        )
        self.service.action(self.identity, "apply", {"token": preview["token"]})
        self.choose(["img/A.png"])
        with self.assertRaisesRegex(ValueError, "already in the game"):
            self.service.action(self.identity, "edit_task")
        # The applied image stays ticked but leaves the Recommended view, also
        # when an earlier version saved that view, and Unsure.
        write_json(
            saved, {**read_json(saved), "view": {"showSelected": True, "status": "all"}}
        )
        state = self.service.state(self.identity)
        listed = self.service.list(
            self.identity,
            filter=state["view"]["status"],
            selected_only=state["view"]["showSelected"],
        )
        self.assertEqual(
            (
                listed["total"],
                self.service.list(self.identity, filter="uncertain")["total"],
                listed["views"],
                state["counts"]["uncertain"],
            ),
            (
                0,
                0,
                {
                    "all": 2,
                    "list": 0,
                    "uncertain": 0,
                    "backgroundLettering": 0,
                    "ready": 0,
                    "applied": 1,
                    "noted": 0,
                },
                0,
            ),
        )
        self.assertEqual(editing["assets"][0]["id"], "img/A.png")

    def test_the_user_can_stop_an_investigation_and_choose_the_images(self):
        # Protect against a waiting investigation holding up translation: the
        # user stops it, keeps what it saved and their own ticks, and the
        # stopped request never reports or resumes again.
        result = self.service.action(
            self.identity, "discovery_task", {"scope": "remaining"}
        )
        request = read_json(Path(result["request"]))
        hashes = {row["id"]: row["sourceHash"] for row in request["assets"]}

        def finding(identity, classification):
            return {
                "id": identity,
                "sourceHash": hashes[identity],
                "classification": classification,
                "method": "visual",
                "examined": classification != "not_examined",
                "reason": "",
                "evidence": "contact sheet 1",
                "variants": [],
            }

        def save(*rows):
            write_json(
                request["report"],
                {
                    "version": 1,
                    "kind": "discovery",
                    "projectId": self.identity,
                    "requestId": request["id"],
                    "inventoryRevision": request["inventoryRevision"],
                    "complete": False,
                    "assets": list(rows),
                },
            )

        self.choose(["img/B.png"])
        save(
            finding("img/A.png", "recommended"),
            finding("img/B.png", "not_examined"),
        )
        state = self.service.action(self.identity, "stop_investigation")["state"]
        self.assertEqual(
            (
                state["discovery"]["status"],
                state["selection"],
                state["counts"]["examined"],
            ),
            ("stopped", ["img/B.png", "img/A.png"], 1),
        )
        # A later save is not read, and its assistant hears why.
        save(finding("img/A.png", "no_text"), finding("img/B.png", "no_text"))
        self.service.action(self.identity, "pickup")
        self.assertEqual(
            self.service.list(self.identity, filter="recommended")["total"], 1
        )
        with self.assertRaisesRegex(ValueError, "stopped to choose the images"):
            self.service.action(self.identity, "refresh_findings")
        for step in ("status", "investigate"):
            reply = self.service.assistant(self.identity, step)
            self.assertEqual((reply["next"], reply["task"]), ("translate", ""))
            self.assertIn(service_module.USER_CHOSE, reply["problems"])
        self.assertTrue(self.service.progress_units(self.identity)["complete"])
        # Copying the investigation again starts afresh.
        again = self.service.action(
            self.identity, "discovery_task", {"scope": "remaining"}
        )
        fresh = read_json(Path(again["request"]))
        self.assertNotEqual(fresh["id"], request["id"])
        self.assertEqual(
            ([row["id"] for row in fresh["assets"]], fresh["resumeReport"]),
            (["img/B.png"], ""),
        )

    def test_an_assistant_led_assistant_runs_the_steps_and_its_progress_completes(
        self,
    ):
        # Assistant-led packaging needs the image records to complete; before
        # these steps its assistant could not reach the Image Manager at all.
        write_bytes(self.game / "img/C.png", png((9, 9, 9, 255)))
        # The scan runs on; status names the next step once it finishes.
        self.service.assistant(self.identity, "scan")
        steps = []

        def scanned():
            steps.append(self.service.assistant(self.identity, "status"))
            return steps[-1]["next"] != "scan"

        wait_until(scanned, "The scan did not finish.")
        self.assertEqual(steps[-1]["next"], "investigate")
        self.assertEqual(
            self.service.progress_units(self.identity),
            {"complete": False, "units": []},
        )
        step = self.service.assistant(self.identity, "investigate")
        request = read_json(Path(step["task"]).with_suffix(".json"))
        # Its own task continues to the next step instead of stopping.
        text = Path(step["task"]).read_text(encoding="utf-8")
        self.assertIn("Investigate which requested images", text)
        self.assertNotIn("then stop", text)
        self.assertEqual(step["report"], request["report"])
        write_json(
            request["report"],
            {
                "version": 1,
                "kind": "discovery",
                "projectId": self.identity,
                "requestId": request["id"],
                "inventoryRevision": request["inventoryRevision"],
                "complete": True,
                "assets": [
                    {
                        "id": row["id"],
                        "sourceHash": row["sourceHash"],
                        "classification": "no_text"
                        if row["id"] == "img/B.png"
                        else "recommended",
                        "method": "visual",
                        "examined": True,
                        "reason": "",
                        "evidence": "contact sheet 1",
                        "variants": [],
                    }
                    for row in request["assets"]
                ],
            },
        )
        # The next step collects the report; recommendations become the list.
        step = self.service.assistant(self.identity, "translate")
        self.assertEqual((step["next"], step["counts"]["listed"]), ("translate", 2))
        request = read_json(Path(step["task"]).with_suffix(".json"))
        self.assertIn(
            "Review each requested PNG", Path(step["task"]).read_text(encoding="utf-8")
        )
        candidate = png((2, 3, 4, 100))
        write_bytes(self.game / ".dazedtl/images/img/A.png", candidate)
        self.recipe(request["assets"][0], candidate)
        hashes = {row["id"]: row["sourceHash"] for row in request["assets"]}
        review = {
            "version": 1,
            "visual": True,
            "alpha": True,
            "protectedPixels": True,
            "layout": True,
            "evidence": "Compared original/candidate at native resolution.",
        }
        write_json(
            request["report"],
            {
                "version": 1,
                "kind": "editing",
                "projectId": self.identity,
                "requestId": request["id"],
                "inventoryRevision": request["inventoryRevision"],
                "complete": True,
                "assets": [
                    {
                        "id": "img/A.png",
                        "sourceHash": hashes["img/A.png"],
                        "candidateHash": digest(candidate),
                        "status": "edited",
                        "reason": "",
                        "review": review,
                    },
                    {
                        "id": "img/C.png",
                        "sourceHash": hashes["img/C.png"],
                        "candidateHash": hashes["img/C.png"],
                        "status": "skipped",
                        "reason": "Text is part of the artwork.",
                        "review": review,
                    },
                ],
            },
        )
        self.assertEqual(
            self.service.assistant(self.identity, "status")["next"], "apply"
        )
        step = self.service.assistant(self.identity, "apply")
        self.assertEqual((step["next"], step["applied"]), ("done", []))
        self.assertEqual((self.game / "img/A.png").read_bytes(), candidate)
        # The skipped image stays out of the records; the applied one counts
        # from its preserved original.
        progress = self.service.progress_units(self.identity)
        self.assertEqual(
            (progress["complete"], [unit["id"] for unit in progress["units"]]),
            (True, ["img/A.png"]),
        )
        unit = progress["units"][0]
        self.assertEqual(
            unit["translated_from_sha256"],
            digest((self.game / unit["source"]).read_bytes()),
        )
        self.assertEqual((self.game / unit["translation"]).read_bytes(), candidate)

    def test_an_image_a_report_excludes_is_a_finding_the_user_can_translate(self):
        # Protect against a discovery report's exclusion reading as the
        # translation's skip: the image stays unticked, but once the user
        # ticks it, it is translated like any other.
        request, _ = self.request("discovery_task", ["img/A.png"])
        self.choose([])
        state = self.report(
            request,
            [
                {
                    "id": "img/A.png",
                    "sourceHash": request["assets"][0]["sourceHash"],
                    "classification": "excluded",
                    "method": "visual",
                    "examined": True,
                    "reason": "A video listing.",
                    "evidence": "contact sheet 1, cell 1",
                    "variants": [],
                }
            ],
            True,
        )["state"]
        self.assertEqual(state["selection"], [])
        item = self.service.list(self.identity, asset_id="img/A.png")["items"][0]
        self.assertEqual(
            (item["classification"], item["state"]), ("excluded", "not_prepared")
        )
        self.choose(["img/A.png"])
        counts = self.service.state(self.identity)["counts"]
        self.assertEqual(counts["selectedSkipped"], 0)
        editing, _ = self.request("edit_task")
        self.assertEqual([asset["id"] for asset in editing["assets"]], ["img/A.png"])

    def test_background_lettering_is_found_unticked_in_a_view_of_its_own(self):
        # Protect the Background lettering group: like sound effects, it
        # stays out of the list, also when ticked images are investigated
        # again, needs a real examination, and has a view that counts it
        # until it is in the game.
        request, _ = self.request("discovery_task", ["img/A.png", "img/B.png"])
        rows = [
            {
                "id": asset["id"],
                "sourceHash": asset["sourceHash"],
                "classification": "background_lettering",
                "method": method,
                "examined": True,
                "reason": "A shop sign behind the characters.",
                "evidence": "contact sheet 1",
                "variants": [],
            }
            for asset, method in zip(request["assets"], ("visual", "detector"))
        ]
        state = self.report(request, rows, True)["state"]
        self.assertEqual(state["selection"], [])
        self.assertEqual(state["counts"]["backgroundLettering"], 1)
        shown = self.service.list(self.identity, filter="background_lettering")
        self.assertEqual([item["id"] for item in shown["items"]], ["img/A.png"])
        self.assertEqual(shown["views"]["backgroundLettering"], 1)
        # A detector alone cannot certify it.
        item = self.service.list(self.identity, asset_id="img/B.png")["items"][0]
        self.assertEqual(item["classification"], "not_examined")

    def test_dont_translate_outlasts_investigations_until_the_image_is_ticked(self):
        # Protect the user's Don't translate: the image leaves the list as
        # Excluded, investigating all images or a folder again leaves it out,
        # and ticking it again restores what the investigation had found.
        self.choose(["img/A.png", "img/B.png"])
        state = self.service.action(
            self.identity, "decline", {"asset_ids": ["img/A.png"]}
        )["state"]
        self.assertEqual(state["selection"], ["img/B.png"])
        item = self.service.list(self.identity, asset_id="img/A.png")["items"][0]
        self.assertEqual(
            (item["classification"], item["reason"]),
            ("excluded", "You chose not to translate it."),
        )
        for options in ({"scope": "all"}, {"scope": "folders", "folders": ["img"]}):
            result = self.service.action(self.identity, "discovery_task", options)
            request = read_json(Path(result["request"]))
            self.assertEqual([row["id"] for row in request["assets"]], ["img/B.png"])
        revision = self.service.state(self.identity)["observationRevision"]
        self.choose(["img/A.png", "img/B.png"])
        # Ticking it again reloads the list, which shows it as before.
        self.assertNotEqual(
            self.service.state(self.identity)["observationRevision"], revision
        )
        item = self.service.list(self.identity, asset_id="img/A.png")["items"][0]
        self.assertEqual((item["classification"], item["reason"]), ("not_examined", ""))
        result = self.service.action(self.identity, "discovery_task", {"scope": "all"})
        request = read_json(Path(result["request"]))
        self.assertEqual(
            [row["id"] for row in request["assets"]], ["img/A.png", "img/B.png"]
        )

    def test_dont_translate_outlasts_a_report_of_an_investigation_already_waiting(
        self,
    ):
        result = self.service.action(self.identity, "discovery_task", {"scope": "all"})
        request = read_json(Path(result["request"]))
        self.service.action(self.identity, "decline", {"asset_ids": ["img/A.png"]})
        rows = [
            {
                "id": asset["id"],
                "sourceHash": asset["sourceHash"],
                "classification": "recommended",
                "method": "visual",
                "examined": True,
                "reason": "Japanese label",
                "evidence": "contact sheet 1",
                "variants": [],
            }
            for asset in request["assets"]
        ]
        state = self.report(request, rows, True)["state"]
        item = self.service.list(self.identity, asset_id="img/A.png")["items"][0]
        self.assertEqual(item["classification"], "excluded")
        self.assertNotIn("img/A.png", state["selection"])

    def test_copying_investigate_again_again_hands_out_the_same_task(self):
        # The footer copies the waiting task by its scope alone, without the
        # highlighted images Investigate again was asked for.
        self.choose(["img/B.png"])
        first = self.service.action(
            self.identity,
            "discovery_task",
            {"scope": "selected", "asset_ids": ["img/A.png"]},
        )
        again = self.service.action(
            self.identity,
            "discovery_task",
            {"scope": first["state"]["discovery"]["scope"]},
        )
        self.assertEqual(again["requestId"], first["requestId"])
        self.assertEqual(
            [row["id"] for row in read_json(Path(again["request"]))["assets"]],
            ["img/A.png"],
        )

    def test_partial_reports_do_not_certify_detector_misses(self):
        request, _ = self.request("discovery_task", ["img/A.png", "img/B.png"])
        assets = {row["id"]: row for row in request["assets"]}
        self.report(
            request,
            [
                {
                    "id": "img/A.png",
                    "sourceHash": assets["img/A.png"]["sourceHash"],
                    "classification": "no_text",
                    "method": "detector_no_ocr",
                    "examined": True,
                    "reason": "No CJK hit",
                    "evidence": "Detector returned zero hits",
                    "variants": [],
                }
            ],
            True,
        )
        state = self.service.state(self.identity)
        self.assertEqual(state["counts"]["examined"], 0)
        self.assertEqual(state["discovery"]["status"], "partial")
        self.assertEqual(
            self.service.list(self.identity, asset_id="img/A.png")["items"][0][
                "classification"
            ],
            "not_examined",
        )

    def test_changed_candidates_invalidate_review_and_batch_authorization_is_one_use(
        self,
    ):
        self.reviewed_candidate()
        item = self.service.list(self.identity)["items"][0]
        self.assertEqual(item["state"], "ready")
        self.assertTrue(item["aiReviewed"])
        self.assertFalse(item["userReviewed"])
        preview = self.service.action(self.identity, "preview_apply")["preview"]
        write_bytes(self.game / ".dazedtl/images/img/A.png", png((9, 8, 7, 100)))
        # Returning to the window notices an edit made in another editor.
        self.assertEqual(self.service.recheck(self.identity), 1)
        self.assertEqual(
            self.service.list(self.identity)["items"][0]["state"], "needs_review"
        )
        with self.assertRaisesRegex(ValueError, "changed after review"):
            self.service.action(self.identity, "apply", {"token": preview["token"]})
        self.assertEqual(self.adapter.calls, [])
        with self.assertRaisesRegex(ValueError, "expired"):
            self.service.action(self.identity, "apply", {"token": preview["token"]})
        item = self.service.list(self.identity)["items"][0]
        self.assertEqual(item["state"], "needs_review")
        self.assertFalse(item["aiReviewed"])

    def test_an_edit_counts_as_reviewed_only_with_a_current_recipe_and_valid_pixels(
        self,
    ):
        # Without a recipe the next sibling is reverse-engineered from pixels;
        # the validator command and the report reader must agree on it.
        self.choose(["img/A.png"])
        request, copied = self.request("edit_task")
        [asset] = request["assets"]
        candidate = png((2, 3, 4, 100))
        write_bytes(self.game / ".dazedtl/images/img/A.png", candidate)
        review = {
            "version": 1,
            "visual": True,
            "alpha": True,
            "protectedPixels": True,
            "layout": True,
            "evidence": "Compared original/candidate at native resolution.",
        }
        row = {
            "id": "img/A.png",
            "sourceHash": asset["sourceHash"],
            "candidateHash": digest(candidate),
            "status": "edited",
            "reason": "",
            "review": review,
        }

        def read(check=None):
            if check is not None:
                self.recipe(asset, candidate, check)
            self.report(request, [row], True)
            with redirect_stdout(StringIO()):
                exit_code = recipes.main(["request", copied["request"]])
            item = self.service.list(self.identity, asset_id="img/A.png")["items"][0]
            return item["state"], item["blockedReason"], exit_code

        state, reason, exit_code = read()
        self.assertEqual((state, exit_code), ("needs_review", 1))
        self.assertIn("No reusable recipe", reason)
        # A copied task again says what to fix instead of looking finished.
        again = self.service.action(self.identity, "edit_task")
        self.assertEqual(again["requestId"], request["id"])
        self.assertIn("img/A.png: No reusable recipe", again["text"])
        state, reason, exit_code = read({"text": [[0, 0, 4, 8]]})
        self.assertEqual((state, exit_code), ("needs_review", 1))
        self.assertIn("pixels changed outside the declared regions", reason)
        self.assertEqual(read({"text": [[0, 0, 8, 8]]}), ("ready", "", 0))
        # A shared renderer changed after the edit no longer reproduces it.
        write_bytes(self.game / RENDERER, b"# changed for another image")
        state, reason, _ = read()
        self.assertEqual(state, "needs_review")
        self.assertIn("recipe input scripts/render.py changed", reason)
        # The user's own review stays the explicit way past a held review.
        self.service.action(self.identity, "user_review", {"asset_ids": ["img/A.png"]})
        self.assertEqual(
            self.service.list(self.identity, asset_id="img/A.png")["items"][0]["state"],
            "ready",
        )

    def test_a_held_edit_is_checked_again_once_its_recipe_is_fixed(self):
        # The assistant widened a recipe's text box after the hold, and its
        # own validator passed, but the next report didn't name the image,
        # so it stayed Needs review on the old failure.
        self.choose(["img/A.png"])
        request, _copied = self.request("edit_task")
        [asset] = request["assets"]
        candidate = png((2, 3, 4, 100))
        write_bytes(self.game / ".dazedtl/images/img/A.png", candidate)
        self.recipe(asset, candidate, {"text": [[0, 0, 4, 8]]})
        self.report(
            request,
            [
                {
                    "id": "img/A.png",
                    "sourceHash": asset["sourceHash"],
                    "candidateHash": digest(candidate),
                    "status": "edited",
                    "reason": "",
                    "review": {
                        "version": 1,
                        "visual": True,
                        "alpha": True,
                        "protectedPixels": True,
                        "layout": True,
                        "evidence": "Compared original/candidate at native resolution.",
                    },
                }
            ],
            True,
        )

        def item():
            row = self.service.list(self.identity, asset_id="img/A.png")["items"][0]
            return row["state"], row["heldReason"]

        state, reason = item()
        self.assertEqual(state, "needs_review")
        self.assertIn("pixels changed outside the declared regions", reason)
        # Returning to the window reads the manifest again, and the reason
        # follows it.
        manifest = self.game / ".dazedtl/image_translation_resources/manifest.json"
        write_json(manifest, {"version": 1, "recipes": {}})
        self.service.recheck(self.identity)
        state, reason = item()
        self.assertEqual(state, "needs_review")
        self.assertIn("No reusable recipe", reason)
        # Looking for the assistant's results, as the open Images screen and
        # each Assistant-led image step do, reads the fixed recipe.
        self.recipe(asset, candidate, {"text": [[0, 0, 8, 8]]})
        self.service.action(self.identity, "pickup")
        self.assertEqual(item(), ("ready", ""))

    def test_an_image_drawing_a_line_text_qa_corrected_is_named(self):
        # Corrections to lines an image also drew gave no hint that the image
        # needed rendering again.
        self.choose(["img/A.png"])
        request, _copied = self.request("edit_task")
        [asset] = request["assets"]
        candidate = png((2, 3, 4, 100))
        write_bytes(self.game / ".dazedtl/images/img/A.png", candidate)
        drawn = [{"source": "レッスン①の時間", "translation": "Lesson① Time"}]
        row = {
            "id": "img/A.png",
            "sourceHash": asset["sourceHash"],
            "candidateHash": digest(candidate),
            "status": "edited",
            "reason": "",
            "texts": drawn,
        }
        self.report(request, [row], True)
        self.service.list(self.identity, asset_id="img/A.png")

        def named(source, correction):
            return self.service.pictures_drawing(self.identity, [(source, correction)])

        line = "今日は\\C[2]レッスン①の時間\\C[0]です。"
        self.assertEqual(named(line, "Today is Lesson① hour."), ["img/A.png"])
        # An image that already draws the correction, and a line sharing only
        # a short word, are not named.
        self.assertEqual(named("レッスン①の時間", "Lesson① time"), [])
        self.assertEqual(named("時間だ", "Time's up"), [])
        # Texts not listed as pairs are not saved, and that is reported.
        row["texts"] = ["レッスン①の時間"]
        self.report(request, [row], True)
        self.service.list(self.identity, asset_id="img/A.png")
        self.assertEqual(named(line, "Today is Lesson① hour."), [])
        errors = self.service.state(self.identity)["editing"]["errors"]
        self.assertTrue(any("texts lists" in error for error in errors), errors)

    def test_an_image_it_cannot_read_is_listed_with_why(self):
        # An animated image has no size, which once failed the whole list.
        frames = [Image.new("RGB", (4, 4), color) for color in ("red", "blue")]
        stream = BytesIO()
        frames[0].save(stream, format="PNG", save_all=True, append_images=frames[1:])
        write_bytes(self.game / "img/C.png", stream.getvalue())
        self.scan()
        listed = self.service.list(self.identity, asset_id="img/C.png")
        check_response("images_list", listed)
        self.assertIn("Animated", listed["items"][0]["sourceIssue"])

    def test_a_scan_hands_each_task_the_family_of_its_images(self):
        # Without its family, an assistant inpaints a backdrop the image's
        # siblings hold exactly.
        base = backdrop()
        for index, strokes in enumerate(TEXTS[:3]):
            write_bytes(
                self.game / f"img/Card{index}.png", rgba_png(letter(base, strokes))
            )
        self.scan()
        request, _ = self.request("discovery_task", ["img/Card0.png"])
        family = request["assets"][0]["family"]
        self.assertEqual(
            [member["id"] for member in family["members"]],
            ["img/Card0.png", "img/Card1.png", "img/Card2.png"],
        )

    def test_validation_catches_metadata_loss_hidden_colour_and_stray_changes(self):
        # A compositor rewrote colour under alpha 0 across a whole canvas and
        # Pillow dropped the original's colour chunks; neither is visible.
        pixels = Image.new("RGBA", (8, 8), (10, 20, 30, 0))
        pixels.paste((90, 90, 90, 255), (4, 0, 8, 8))
        stream = BytesIO()
        pixels.save(stream, format="PNG", dpi=(72, 72), icc_profile=b"profile")
        original = stream.getvalue()

        def encoded(image):
            stream = BytesIO()
            image.save(stream, format="PNG")
            return stream.getvalue()

        lettered = pixels.copy()
        lettered.paste((250, 250, 250, 255), (5, 1, 7, 3))
        text = validation.region([[4, 0, 4, 4]], (8, 8), None)
        lost = validation.check(original, encoded(lettered), text=text)
        self.assertEqual(lost["failures"], ["chunks"])
        self.assertIn("(iCCP, pHYs)", validation.summary(lost))
        kept = validation.encode_like(encoded(lettered), original)
        self.assertTrue(validation.check(original, kept, text=text)["ok"])
        # Lettering over the transparent half may change its alpha, never the
        # colour of pixels it leaves fully transparent.
        composited = lettered.copy()
        composited.paste((0, 0, 0, 0), (0, 0, 4, 8))
        composited.paste((255, 255, 255, 255), (1, 1, 3, 2))
        result = validation.check(
            original,
            validation.encode_like(encoded(composited), original),
            intermediate=original,
            text=validation.region([[0, 0, 8, 8]], (8, 8), None),
        )
        self.assertEqual(result["failures"], ["hidden_rgb"])
        stray = validation.check(
            original,
            kept,
            text=validation.region([[5, 1, 1, 2]], (8, 8), None),
            protected=validation.region([[5, 4, 2, 2]], (8, 8), None),
            clearance=3,
        )
        self.assertEqual(stray["failures"], ["confined", "clearance"])

    def test_a_preview_shown_again_reads_nothing_until_its_file_changes(self):
        # Protect against every thumbnail reading and hashing its whole
        # source before the cache lookup, which a big game's CGs pay for on
        # every grid switch.
        settled = time.time() - 60
        os.utime(self.game / "img/A.png", (settled, settled))
        reads = []
        source_bytes = self.adapter.source_bytes

        def counted(root, row, key):
            reads.append(row["id"])
            return source_bytes(root, row, key)

        self.adapter.source_bytes = counted
        first = self.service.preview(self.identity, "img/A.png", "source", 4)
        self.assertEqual(
            self.service.preview(self.identity, "img/A.png", "source", 4), first
        )
        self.assertEqual(reads, ["img/A.png"])
        write_bytes(self.game / "img/A.png", png((5, 5, 5, 255)))
        self.assertNotEqual(
            self.service.preview(self.identity, "img/A.png", "source", 4)["sha256"],
            first["sha256"],
        )
        self.assertEqual(len(reads), 2)

    def test_structural_alpha_loss_and_source_changes_block_reviewed_outputs(self):
        self.reviewed_candidate(color=(2, 3, 4, 255))
        item = self.service.list(self.identity)["items"][0]
        self.assertEqual(item["state"], "blocked")
        self.assertIn("transparency", item["blockedReason"])
        # Previews decode once, so their metadata must still match a full
        # check, and a changed file must never come back from the cache.
        self.service.preview(self.identity, "img/A.png", "source", 4)
        source = png((8, 7, 6, 0), (9, 8))
        write_bytes(self.game / "img/A.png", source)
        changed = self.service.preview(self.identity, "img/A.png", "source", 4)
        expected = png_metadata(source)
        self.assertEqual({key: changed[key] for key in expected}, expected)
        with Image.open(BytesIO(b64decode(changed["url"].split(",")[1]))) as scaled:
            self.assertEqual(scaled.size, (4, 4))
        self.service.refresh_assets(self.identity, ["img/A.png"])
        item = self.service.list(self.identity)["items"][0]
        self.assertFalse(item["aiReviewed"])
        self.assertEqual(item["classification"], "not_examined")
        self.assertIn("source changed", item["blockedReason"])

    def test_an_editable_written_without_prepare_is_held_back_from_apply(self):
        # An edited copy placed by hand has no preserved original to restore.
        write_bytes(self.game / ".dazedtl/images/img/A.png", png((2, 3, 4, 100)))
        self.service.recheck(self.identity)
        self.service.action(self.identity, "user_review", {"asset_ids": ["img/A.png"]})
        item = self.service.list(self.identity)["items"][0]
        self.assertEqual(item["state"], "not_prepared")
        self.assertIn("Prepare this image first", item["blockedReason"])
        self.choose(["img/A.png"])
        preview = self.service.action(self.identity, "preview_apply")["preview"]
        self.assertEqual(preview["included"], 0)
        self.assertEqual(preview["blocked"][0]["id"], "img/A.png")

    def test_a_user_review_of_the_edited_copy_lifts_a_skip(self):
        # The assistant skipped an image whose edited copy the user wants.
        self.choose(["img/A.png"])
        self.service.action(self.identity, "prepare")
        request, _ = self.request("edit_task")
        candidate = png((2, 3, 4, 100))
        write_bytes(self.game / ".dazedtl/images/img/A.png", candidate)
        self.recipe(request["assets"][0], candidate)
        self.report(
            request,
            [
                {
                    "id": "img/A.png",
                    "sourceHash": request["assets"][0]["sourceHash"],
                    "candidateHash": digest(candidate),
                    "status": "skipped",
                    "reason": "Only decorative art.",
                }
            ],
            True,
        )

        def item():
            return self.service.list(self.identity)["items"][0]

        self.assertEqual(
            (item()["state"], item()["skipReason"]),
            ("skipped", "Only decorative art."),
        )
        with self.assertRaisesRegex(ValueError, "translation skipped every image"):
            self.request("edit_task")
        # A revision redoes the image it names, skipped or not, and the task
        # counts it as the image it translates.
        revision, _ = self.request("revision_task")
        self.assertEqual([asset["id"] for asset in revision["assets"]], ["img/A.png"])
        self.assertEqual(self.service.state(self.identity)["editing"]["requested"], 1)
        self.service.action(self.identity, "user_review", {"asset_ids": ["img/A.png"]})
        self.assertEqual((item()["state"], item()["skipReason"]), ("ready", ""))
        review = {"asset_ids": ["img/A.png"], "reviewed": False}
        self.service.action(self.identity, "user_review", review)
        self.assertEqual(item()["state"], "skipped")
        self.service.action(self.identity, "user_review", {"asset_ids": ["img/A.png"]})
        self.assertEqual(item()["state"], "ready")
        # Once in the game it stays applied, though the game's file it was
        # reviewed against has changed.
        preview = self.service.action(
            self.identity, "preview_apply", {"ready_only": True}
        )["preview"]
        self.assertEqual(preview["included"], 1)
        self.service.action(self.identity, "apply", {"token": preview["token"]})
        self.assertEqual(item()["state"], "applied")

    def test_an_image_the_report_keeps_unchanged_reads_skipped_with_its_reason(self):
        # The assistant kept a splash logo as it is on purpose: it must not
        # stay "No edited output is saved yet", hide the reason, hold the
        # Assistant-led image step open or keep its note waiting.
        self.choose(["img/A.png"])
        self.service.action(self.identity, "prepare")
        notes = {"img/A.png": "Translate the logo."}
        self.service.update(
            self.identity,
            self.service.state(self.identity)["revision"],
            {"notes": notes},
        )
        request, _ = self.request("revision_task")
        editable = (self.game / ".dazedtl/images/img/A.png").read_bytes()
        self.report(
            request,
            [
                {
                    "id": "img/A.png",
                    "sourceHash": request["assets"][0]["sourceHash"],
                    "candidateHash": digest(editable),
                    "status": "unchanged",
                    "reason": "The logo is the studio's mark.",
                }
            ],
            True,
        )
        item = self.service.list(self.identity)["items"][0]
        self.assertEqual(
            (item["state"], item["skipReason"]),
            ("skipped", "The logo is the studio's mark."),
        )
        self.assertEqual(self.service.progress_units(self.identity)["units"], [])
        self.assertEqual(self.service.state(self.identity)["notes"], {})

    def test_an_applied_image_is_revised_from_its_saved_note_and_applied_again(self):
        self.reviewed_candidate()
        preview = self.service.action(self.identity, "preview_apply")["preview"]
        self.service.action(self.identity, "apply", {"token": preview["token"]})
        # Notes on the applied image and one never translated survive a
        # restart; the list holds only the applied one.
        notes = {"img/A.png": "Make the title bigger.", "img/B.png": "Translate it."}
        state = self.service.state(self.identity)
        self.service.update(self.identity, state["revision"], {"notes": notes})
        service = ImageService(
            self.projects,
            self.translation,
            SETTINGS,
            self.backend,
            adapter=self.adapter,
        )
        saved = service.state(self.identity)["notes"]
        self.assertEqual({key: note["text"] for key, note in saved.items()}, notes)
        # One revision task hands out both images with their own notes, and its
        # text says what the user asked.
        result = service.action(self.identity, "revision_task", {"noted": True})
        revision = read_json(Path(result["request"]))
        self.assertEqual(
            {asset["id"]: asset.get("revisionNotes") for asset in revision["assets"]},
            notes,
        )
        self.assertIn("- img/A.png: Make the title bigger.", result["text"])
        self.assertIn("- img/B.png: Translate it.", result["text"])
        state = service.state(self.identity)
        check_response("images_state", state)
        self.assertEqual(state["selection"], ["img/A.png", "img/B.png"])
        self.assertEqual(
            {note.get("sentIn") for note in state["notes"].values()}, {revision["id"]}
        )
        # The report answers the applied image's note with a new edit; the other
        # image's error leaves its note waiting.
        asset = revision["assets"][0]
        candidate = png((9, 9, 9, 100))
        write_bytes(self.game / ".dazedtl/images/img/A.png", candidate)
        self.recipe(asset, candidate)
        review = {
            "version": 1,
            "visual": True,
            "alpha": True,
            "protectedPixels": True,
            "layout": True,
            "evidence": "Compared original/candidate at native resolution.",
        }
        self.service = service
        self.report(
            revision,
            [
                {
                    "id": "img/A.png",
                    "sourceHash": asset["sourceHash"],
                    "candidateHash": digest(candidate),
                    "status": "edited",
                    "reason": "Title enlarged.",
                    "review": review,
                },
                {
                    "id": "img/B.png",
                    "sourceHash": revision["assets"][1]["sourceHash"],
                    "candidateHash": None,
                    "status": "error",
                    "reason": "Could not read it.",
                },
            ],
            True,
        )
        self.assertEqual(list(service.state(self.identity)["notes"]), ["img/B.png"])
        # The Notes view lists only the image whose note still waits, and each
        # view counts it within its search.
        noted = service.list(self.identity, filter="noted")
        self.assertEqual([item["id"] for item in noted["items"]], ["img/B.png"])
        self.assertEqual(noted["views"]["noted"], 1)
        self.assertEqual(service.list(self.identity, query="A")["views"]["noted"], 0)
        self.assertEqual(service.state(self.identity)["counts"]["noted"], 1)
        # Untick all shown in the Notes view unticks just that image.
        state = service.action(
            self.identity, "select_matching", {"filter": "noted", "mode": "remove"}
        )["state"]
        self.assertEqual(state["selection"], ["img/A.png"])
        # Editing the waiting note makes it unsent until a task copies it again.
        state = service.state(self.identity)
        edited = {"img/B.png": "Translate the sign."}
        state = service.update(self.identity, state["revision"], {"notes": edited})
        self.assertNotIn("sentIn", state["notes"]["img/B.png"])
        item = service.list(self.identity, asset_id="img/A.png")["items"][0]
        self.assertEqual(item["state"], "ready")
        answered = item["revisions"][-1]
        self.assertEqual(
            (answered["kind"], answered["note"], answered["reason"]),
            ("revision", "Make the title bigger.", "Title enlarged."),
        )
        # Apply puts the revised image back in the game.
        preview = service.action(self.identity, "preview_apply", {"ready_only": True})
        self.assertEqual(preview["preview"]["included"], 1)
        service.action(self.identity, "apply", {"token": preview["preview"]["token"]})
        self.assertEqual((self.game / "img/A.png").read_bytes(), candidate)
        listed = service.list(self.identity, asset_id="img/A.png")
        check_response("images_list", listed)
        item = listed["items"][0]
        self.assertEqual(item["state"], "applied")
        self.assertEqual(
            [entry["kind"] for entry in item["revisions"]],
            ["apply", "revision", "apply"],
        )

    def test_a_report_saved_again_after_apply_keeps_the_applied_images_results(self):
        self.choose(["img/A.png", "img/B.png"])
        self.service.action(self.identity, "prepare")
        request, _ = self.request("edit_task")
        first, second = request["assets"]

        def edited(asset, candidate):
            write_bytes(self.game / asset["editable"], candidate)
            self.recipe(asset, candidate)
            return {
                "id": asset["id"],
                "sourceHash": asset["sourceHash"],
                "candidateHash": digest(candidate),
                "status": "edited",
                "reason": "",
                "review": {
                    "version": 1,
                    "visual": True,
                    "alpha": True,
                    "protectedPixels": True,
                    "layout": True,
                    "evidence": "Compared original/candidate at native resolution.",
                },
            }

        def apply_ready():
            preview = self.service.action(
                self.identity, "preview_apply", {"ready_only": True}
            )["preview"]
            self.service.action(self.identity, "apply", {"token": preview["token"]})

        def outcome():
            task = self.service.state(self.identity)["editing"]
            rows = self.service.list(self.identity)["items"]
            return task["status"], task["errors"], [row["state"] for row in rows]

        skipped = {
            "id": second["id"],
            "sourceHash": second["sourceHash"],
            "candidateHash": second["editableHash"],
            "status": "skipped",
            "reason": "A logo.",
        }
        done = edited(first, png((2, 3, 4, 100)))
        self.report(request, [done, skipped], True)
        apply_ready()
        # The assistant edits the image it had skipped and saves the same
        # report, which still names the originals of both.
        self.report(request, [done, edited(second, png((3, 4, 5, 100)))], True)
        self.assertEqual(outcome(), ("complete", [], ["applied", "ready"]))
        apply_ready()
        # An applied image edited again from its original is ready again.
        self.report(request, [edited(first, png((4, 5, 6, 100)))], True)
        self.assertEqual(outcome(), ("complete", [], ["ready", "applied"]))
        # A game file neither the report nor DazedTL wrote is still a conflict.
        write_bytes(self.game / "img/B.png", png((7, 7, 7, 100)))
        self.report(request, [edited(second, png((3, 4, 5, 100)))], True)
        status, errors, _ = outcome()
        self.assertEqual((status, len(errors)), ("partial", 1))
        self.assertIn("source evidence changed", errors[0])

    def test_applied_receipt_and_reviewed_restore_preserve_frozen_original_and_existing_copies(
        self,
    ):
        original = (self.game / "img/A.png").read_bytes()
        candidate = self.reviewed_candidate()
        self.service.action(self.identity, "prepare")
        self.assertEqual(
            (self.game / ".dazedtl/images/img/A.png").read_bytes(), candidate
        )
        reviewed = self.service.action(self.identity, "preview_apply")
        # The review must match the contract the renderer validates.
        check_response("images_action", reviewed)
        preview = reviewed["preview"]
        # A game update's stopped merge holds the write back, and the review
        # still applies once the update is finished.
        with (
            patch.object(
                self.translation, "writable", side_effect=ValueError("unfinished Git")
            ),
            self.assertRaisesRegex(ValueError, "unfinished Git"),
        ):
            self.service.action(self.identity, "apply", {"token": preview["token"]})
        self.assertEqual((self.game / "img/A.png").read_bytes(), original)
        self.service.action(self.identity, "apply", {"token": preview["token"]})
        self.assertEqual((self.game / "img/A.png").read_bytes(), candidate)
        # The saved receipt then reaches every state read.
        check_response("images_state", self.service.state(self.identity))
        self.assertEqual(
            self.service.list(self.identity)["items"][0]["state"], "applied"
        )
        # Restore reads the original from the game's record of its original
        # files, here a backup from before Git kept them, not a copy of its own.
        self.assertFalse(
            (self.game / ".dazedtl/image_manager/guided/runtime-originals").exists()
        )
        restore = self.service.action(self.identity, "preview_restore")["preview"]
        self.service.action(self.identity, "restore", {"token": restore["token"]})
        self.assertEqual((self.game / "img/A.png").read_bytes(), original)
        self.assertEqual(
            (self.game / ".dazedtl/images/img/A.png").read_bytes(), candidate
        )
        self.assertEqual(len(self.service.state(self.identity)["receipts"]), 2)
        # A process interruption after runtime publication but before the app receipt
        # must still leave exact reviewed output identifiable and recoverable.
        self.reviewed_candidate()
        preview = self.service.action(self.identity, "preview_apply")["preview"]
        publish = self.adapter.apply

        def interrupted(*arguments):
            publish(*arguments)
            raise KeyboardInterrupt("fixture interruption after publication")

        with (
            patch.object(self.adapter, "apply", side_effect=interrupted),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.service.action(self.identity, "apply", {"token": preview["token"]})
        reopened = ImageService(
            self.projects,
            self.translation,
            SETTINGS,
            self.backend,
            adapter=self.adapter,
        )
        saved = read_json(self.game / ".dazedtl/image_manager/guided/state.json")
        binding = next(iter(saved["pendingPublications"].values()))
        journal_path = self.game / binding["path"]
        journal = read_json(journal_path)
        tampered = deepcopy(journal)
        tampered["assets"][0]["expectedRuntimeHash"] = "0" * 64
        write_json(journal_path, tampered)
        with self.assertRaisesRegex(ValueError, "journal changed"):
            reopened.state(self.identity)
        write_json(journal_path, journal)
        recovered = reopened.state(self.identity)
        self.assertEqual(recovered["lastAction"]["status"], "recovered")
        self.assertEqual(reopened.list(self.identity)["items"][0]["state"], "applied")
        restore = reopened.action(self.identity, "preview_restore")["preview"]
        reopened.action(self.identity, "restore", {"token": restore["token"]})
        self.assertEqual((self.game / "img/A.png").read_bytes(), original)

    def test_originals_come_from_the_record_or_an_older_publishers_backup(self):
        # Nothing copies an image when it changes: Restore reads the game's
        # record of its original files, and an older publisher's backup is
        # only read, by Prepare and family matching.
        write_json(lifecycle_path(self.profile, self.identity), {"version": 1})
        original_files.record(self.game, original_files.FOUND)
        original = (self.game / "img/A.png").read_bytes()
        stored = png((5, 6, 7, 100))
        write_bytes(self.game / ".dazedtl/image_backups/img/B.png", stored)
        write_bytes(self.game / "img/B.png", png((9, 9, 9, 100)))
        self.scan()
        self.choose(["img/A.png", "img/B.png"])
        self.service.action(self.identity, "prepare")
        frozen = self.game / ".dazedtl/image_manager/guided/originals/img"
        self.assertEqual((frozen / "A.png").read_bytes(), original)
        self.assertEqual((frozen / "B.png").read_bytes(), stored)
        candidate = self.reviewed_candidate()
        preview = self.service.action(self.identity, "preview_apply")["preview"]
        self.service.action(self.identity, "apply", {"token": preview["token"]})
        self.assertEqual((self.game / "img/A.png").read_bytes(), candidate)
        restore = self.service.action(self.identity, "preview_restore")["preview"]
        self.service.action(self.identity, "restore", {"token": restore["token"]})
        self.assertEqual((self.game / "img/A.png").read_bytes(), original)
        self.assertEqual(
            (self.game / ".dazedtl/image_backups/img/B.png").read_bytes(), stored
        )

    def test_an_image_reads_applied_from_its_file_once_checkpoints_move(self):
        # Undoing an apply's or Restore originals' checkpoint, or going back
        # past it, changes the image without the task; Images reads it again
        # once the game's checkpoints move.
        original = (self.game / "img/A.png").read_bytes()
        candidate = self.reviewed_candidate()
        preview = self.service.action(self.identity, "preview_apply")["preview"]
        self.service.action(self.identity, "apply", {"token": preview["token"]})
        restore = self.service.action(self.identity, "preview_restore")["preview"]
        self.service.action(self.identity, "restore", {"token": restore["token"]})
        identity = ["-c", "user.name=DazedTL", "-c", "user.email=dazedtl@localhost"]
        system.run(["git", "-C", str(self.game), "init", "-q"], check=True)

        def checkpoint(raw):
            write_bytes(self.game / "img/A.png", raw)
            system.run(
                ["git", "-C", str(self.game), *identity, "commit", "-q"]
                + ["--allow-empty", "-m", "checkpoint"],
                check=True,
            )
            self.service.state(self.identity)
            return self.service.list(self.identity)["items"][0]["state"]

        self.assertEqual(checkpoint(original), "needs_review")
        # The restore undone brings back the application it took out.
        self.assertEqual(checkpoint(candidate), "applied")
        self.assertEqual(checkpoint(original), "needs_review")
        self.assertEqual(checkpoint(candidate), "applied")

    def test_another_projects_work_is_taken_over_on_request_or_set_aside(self):
        # A copied game, a new profile or a reinstall opens this folder as a
        # new project; its saved work waits for the user's choice.
        original = (self.game / "img/A.png").read_bytes()
        self.reviewed_candidate()
        preview = self.service.action(self.identity, "preview_apply")["preview"]
        self.service.action(self.identity, "apply", {"token": preview["token"]})
        copied, _ = self.request("discovery_task", ["img/B.png"])
        backup = read_json(lifecycle_path(self.profile, self.identity))

        def reopened(name):
            profile = self.root / name
            projects = Projects(profile)
            project = projects.open({"source": str(self.game), "engine": "MVMZ"})
            write_json(lifecycle_path(profile, project["id"]), backup)
            translation = SimpleNamespace(
                workspace=profile,
                idle=lambda *_: None,
                clean_drafts=lambda *_: None,
                writable=lambda _: None,
            )
            service = ImageService(
                projects, translation, SETTINGS, self.backend, adapter=self.adapter
            )
            with self.assertRaises(ForeignWorkError) as raised:
                service.state(project["id"])
            return project["id"], service, raised.exception.summary

        self.identity, self.service, saved = reopened("fresh-profile")
        self.assertEqual((saved["applied"], saved["restorable"]), (1, 1))
        reply = self.service.adopt(self.identity, saved["binding"])
        check_response("images_adopt", reply)
        self.assertEqual(reply["state"]["discovery"]["status"], "idle")
        # The other project's task is resumed by a new one, never handed out again.
        again, _ = self.request("discovery_task", ["img/B.png"])
        self.assertNotEqual(again["id"], copied["id"])
        self.assertEqual(again["resumeFrom"], copied["id"])
        # Restores keep the original saved in the game folder.
        self.choose(["img/A.png"])
        restore = self.service.action(self.identity, "preview_restore")["preview"]
        self.service.action(self.identity, "restore", {"token": restore["token"]})
        self.assertEqual((self.game / "img/A.png").read_bytes(), original)

        identity, service, saved = reopened("reinstalled-profile")
        service.start_over(identity, saved["binding"])
        [archived] = (self.game / ".dazedtl/archived").iterdir()
        self.assertTrue((archived / "inventory.sqlite3").is_file())
        self.assertEqual(service.state(identity)["inventoryRevision"], "")

    def test_deleted_inventory_rebuilds_empty_instead_of_failing_the_snapshot(self):
        # If the game's work folder is deleted while the Image Manager holds a
        # cached Index, state() must not raise sqlite3.OperationalError and
        # take the whole workspace snapshot down with it.
        self.assertEqual(self.service.state(self.identity)["counts"]["indexed"], 2)
        shutil.rmtree(self.game / ".dazedtl")
        state = self.service.state(self.identity)
        self.assertEqual(state["counts"]["indexed"], 0)
        self.assertEqual(state["folders"], [])


class ImageFolderTests(unittest.TestCase):
    def test_a_chosen_folder_that_is_gone_leaves_images_unsupported(self):
        # An assistant cleaning up the folder it decoded a game's images into
        # made every Images read, Progress's included, fail.
        with TemporaryDirectory() as folder:
            profile = ImageCompatibility(None).profile(
                Path(folder), "WOLF", "decoded/Picture"
            )
        self.assertFalse(profile["supported"])
        self.assertIn("Image folder not found", profile["reason"])

    def test_the_list_follows_a_changed_image_folder(self):
        # An Ace game scanned at Graphics, then pointed at the folder an
        # assistant decoded its archives into, kept counting Graphics' images.
        with TemporaryDirectory() as folder:
            root = Path(folder)
            game = root / "game"
            write_bytes(game / "Graphics/Pictures/Title.png", png())
            write_bytes(game / "decoded/Pictures/Menu.png", png((1, 2, 3, 100)))
            projects = Projects(root / "profile")
            identity = projects.open({"source": str(game), "engine": "ACE"})["id"]
            backend = SimpleNamespace(
                source=root / "engine", context=nullcontext, game_write=game_write
            )
            translation = SimpleNamespace(
                workspace=root / "profile",
                idle=lambda *_: None,
                clean_drafts=lambda *_: None,
                writable=lambda _: None,
            )
            service = ImageService(
                projects,
                translation,
                SETTINGS,
                backend,
                adapter=ImageCompatibility(backend),
            )

            def scan(folder):
                service.assistant(identity, "scan", folder)
                wait_until(
                    lambda: service.state(identity)["job"]["status"] != "running",
                    "Fixture scan did not finish.",
                )

            scan("Graphics")
            state = service.state(identity)
            service.update(
                identity,
                state["revision"],
                {
                    "selection": ["Graphics/Pictures/Title.png"],
                    "view": {"folder": "Graphics/Pictures"},
                    "folders": ["Graphics/Pictures"],
                },
            )
            # A folder not scanned yet is neither investigated nor done.
            service.update(
                identity, service.state(identity)["revision"], {"imageRoot": "decoded"}
            )
            self.assertEqual(service.assistant(identity, "status")["next"], "scan")
            self.assertFalse(service.state(identity)["investigated"])
            # The user's folder ships its images; the assistant naming the
            # same folder marks it decoded from the game's archives.
            self.assertFalse(service.state(identity)["profile"]["decoded"])
            scan("decoded")
            state = service.state(identity)
            self.assertTrue(state["profile"]["decoded"])
            self.assertEqual(state["selection"], [])
            self.assertEqual(
                (state["view"]["folder"], state["discovery"]["folders"]), ("", [])
            )
            self.assertEqual(
                (state["counts"]["indexed"], state["counts"]["missing"]), (1, 0)
            )
            self.assertEqual(
                state["folders"], [{"path": "decoded/Pictures", "count": 1}]
            )
            listed = service.list(identity)
            self.assertEqual(
                [row["id"] for row in listed["items"]], ["decoded/Pictures/Menu.png"]
            )
            status = service.assistant(identity, "status")
            self.assertEqual(status["counts"]["indexed"], 1)
            # The Images task reads the same "investigated" as images --status:
            # the new folder's image is not examined yet.
            self.assertEqual(
                (state["investigated"], status["next"]), (False, "investigate")
            )
            # The first folder's images come back, as they were, with it.
            scan("Graphics")
            self.assertEqual(
                [row["id"] for row in service.list(identity)["items"]],
                ["Graphics/Pictures/Title.png"],
            )
            self.assertEqual(service.state(identity)["counts"]["missing"], 0)

    def test_a_game_without_a_chosen_folder_reads_its_data_folder(self):
        # A KiriKiri game without archives keeps its images in data, and a
        # WOLF game in Data.
        for folder in ("data/image", "Data/Picture"):
            with self.subTest(folder=folder), TemporaryDirectory() as root:
                write_bytes(Path(root) / folder / "title.bmp", b"BM")
                profile = ImageCompatibility(None).profile(Path(root), "KiriKiri")
                self.assertEqual(profile["imageRoot"], folder.split("/")[0])


class AppliedImagePatchTests(unittest.TestCase):
    """The Image Manager's own engine adapter on an MZ game whose Git is set
    up, its patch manifest naming one map alone."""

    scan, choose, request, report, recipe, reviewed_candidate = (
        ImageTests.scan,
        ImageTests.choose,
        ImageTests.request,
        ImageTests.report,
        ImageTests.recipe,
        ImageTests.reviewed_candidate,
    )

    def setUp(self):
        from dazedtl.compatibility.translation import TranslationEngine
        from util.len_git import setup_git
        from util.len_translation import LenProject

        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.game = root / "game"
        shutil.copytree(Path(__file__).parent / "fixtures/mz-game", self.game)
        self.shape(self.game)
        TranslationEngine(root / "engine").audit_scope(
            self.game, {"files": {"data/Map001.json": {}}}
        )
        setup_git(LenProject(self.game), version="1.0", current_is_untranslated=True)
        projects = Projects(root / "profile")
        self.identity = projects.open({"source": str(self.game), "engine": "MVMZ"})[
            "id"
        ]
        backend = SimpleNamespace(
            source=root / "engine",
            workspace=root / "engine",
            context=nullcontext,
            game_write=game_write,
        )
        translation = SimpleNamespace(
            workspace=root / "profile",
            idle=lambda *_: None,
            clean_drafts=lambda *_: None,
            writable=lambda _: None,
        )
        self.service = ImageService(
            projects,
            translation,
            SETTINGS,
            backend,
            adapter=ImageCompatibility(backend),
        )
        self.scan()

    def shape(self, game):
        """Changes the fixture game before its Git is set up."""

    def git(self, *arguments):
        return subprocess.run(
            ["git", "-C", str(self.game), *arguments],
            capture_output=True,
            check=True,
        ).stdout

    def test_an_applied_image_joins_the_patch_without_the_assistants_manifest(self):
        # The starting prompt had the assistant copy images --apply's files
        # into its manifest; the apply's checkpoint takes them into the patch
        # itself, past the Image Manager's own .gitignore rules.
        from util.len_patch_scope import sync_patch_scope
        from util.len_translation import LenProject

        picture = "img/pictures/sign.png"
        # Its lettering, the recipe's text region, painted over.
        image = Image.open(self.game / picture)
        image.paste((200, 10, 10), (0, 0, 8, 8))
        stream = BytesIO()
        image.save(stream, format="PNG")
        candidate = self.reviewed_candidate(picture, candidate=stream.getvalue())
        step = self.service.assistant(self.identity, "apply")
        self.assertEqual((step["next"], step["applied"]), ("done", [picture]))
        self.assertEqual(self.git("show", "HEAD:" + picture), candidate)
        self.assertFalse(self.git("status", "--porcelain", "--", picture))
        # A later git-scope with the assistant's own manifest keeps it.
        scoped = sync_patch_scope(
            LenProject(self.game), ["data/Map001.json"], dry_run=True
        )
        self.assertNotIn(picture, scoped["untrack"])


class ReencryptedImageTests(unittest.TestCase):
    """An MZ game with encrypted images, updated by DazedTL to an official
    release built with another encryption key."""

    scan, choose, request, report, recipe, reviewed_candidate = (
        ImageTests.scan,
        ImageTests.choose,
        ImageTests.request,
        ImageTests.report,
        ImageTests.recipe,
        ImageTests.reviewed_candidate,
    )
    setUp, git = AppliedImagePatchTests.setUp, AppliedImagePatchTests.git
    KEYS = ("00112233445566778899aabbccddeeff", "ffeeddccbbaa99887766554433221100")

    def shape(self, game, key=KEYS[0]):
        """Encrypts the fixture's images with `key`, as three pictures of
        their own pixels."""
        from util.rpgmaker_images import encrypt_image_bytes

        system = game / "data/System.json"
        data = read_json(system)
        write_json(system, {**data, "hasEncryptedImages": True, "encryptionKey": key})
        sign = game / "img/pictures/sign.png"
        for index, name in enumerate(("sign", "door", "note")):
            image = Image.open(sign).convert("RGBA")
            image.paste((0, 0, 255 - index, 255), (0, 8, 4, 12))
            write_bytes(
                sign.with_name(name + ".png_"),
                encrypt_image_bytes(self.encoded(image), bytes.fromhex(key)),
            )
        sign.unlink()

    @staticmethod
    def encoded(image):
        stream = BytesIO()
        image.save(stream, format="PNG")
        return stream.getvalue()

    def edit(self, picture, color):
        """A reviewed edit of `picture` with its lettering painted over."""
        from util.rpgmaker_images import decrypt_image_bytes

        raw = (self.game / picture).with_suffix(".png_").read_bytes()
        image = Image.open(
            BytesIO(decrypt_image_bytes(raw, bytes.fromhex(self.KEYS[0])))
        )
        image.paste(color, (0, 0, 8, 8))
        return self.reviewed_candidate(picture, candidate=self.encoded(image))

    def test_images_encrypted_with_a_new_key_by_a_game_update_apply_again(self):
        # A game update whose release encrypted the images with another key
        # left each image Images had applied blocked as a changed source, or
        # unreadable where the update kept the old key's translated file;
        # Apply and Restore refused them and its discovery finding was lost.
        from util.rpgmaker_images import decrypt_image_bytes, encrypt_image_bytes
        from util.version_update import apply_official_update, preview_official_update

        sign, door, note = (
            f"img/pictures/{name}.png" for name in ("sign", "door", "note")
        )
        request, _ = self.request("discovery_task", [door])
        self.report(
            request,
            [
                {
                    "id": door,
                    "sourceHash": request["assets"][0]["sourceHash"],
                    "classification": "recommended",
                    "method": "visual",
                    "examined": True,
                    "reason": "Japanese sign",
                    "evidence": "contact sheet 1, cell 1",
                    "variants": [],
                }
            ],
            True,
        )
        edits = {
            picture: self.edit(picture, color)
            for picture, color in ((sign, (200, 10, 10)), (door, (10, 200, 10)))
        }
        self.choose([sign, door])
        preview = self.service.action(self.identity, "preview_apply")["preview"]
        self.service.action(self.identity, "apply", {"token": preview["token"]})
        edits[note] = self.edit(note, (10, 10, 200))

        release = self.game.parent / "release"
        shutil.copytree(Path(__file__).parent / "fixtures/mz-game", release)
        self.shape(release, self.KEYS[1])
        update = preview_official_update(self.game, release, "1.01")
        apply_official_update(
            self.game,
            release,
            "1.01",
            expected_tree=update.proposed_tree,
            expected_original_commit=update.original_commit,
            expected_translation_commit=update.translation_commit,
            expected_asset_manifest=update.proposed_asset_manifest,
            expected_baseline_asset_manifest=update.baseline_asset_manifest,
        )
        # The update kept the old key's translated sign, which the game can
        # no longer read; an update that took the official file put the new
        # key's untranslated door in the game.
        game_file, release_file = (
            (folder / door).with_suffix(".png_") for folder in (self.game, release)
        )
        write_bytes(game_file, release_file.read_bytes())
        self.service.recheck(self.identity)

        def items():
            return {
                item["id"]: item for item in self.service.list(self.identity)["items"]
            }

        self.assertEqual(
            {
                identity: (item["state"], item["blockedReason"])
                for identity, item in items().items()
            },
            {picture: ("ready", "") for picture in (sign, door, note)},
        )
        self.assertEqual(items()[door]["reason"], "Japanese sign")
        self.choose([sign, door, note])
        preview = self.service.action(self.identity, "preview_apply")["preview"]
        self.service.action(self.identity, "apply", {"token": preview["token"]})
        key = bytes.fromhex(self.KEYS[1])
        for picture, candidate in edits.items():
            raw = (self.game / picture).with_suffix(".png_").read_bytes()
            self.assertEqual(decrypt_image_bytes(raw, key), candidate)
            self.assertEqual(items()[picture]["state"], "applied")
        # Neither apply left a receipt to review.
        self.assertEqual(
            [
                (receipt["action"], receipt.get("message"))
                for receipt in self.service.state(self.identity)["receipts"]
            ],
            [("apply", None)] * 2,
        )
        # Restore puts back the release's own files, which the new key reads.
        restore = self.service.action(self.identity, "preview_restore")["preview"]
        self.service.action(self.identity, "restore", {"token": restore["token"]})
        for picture in edits:
            self.assertEqual(
                (self.game / picture).with_suffix(".png_").read_bytes(),
                (release / picture).with_suffix(".png_").read_bytes(),
            )
        # Other pixels under the same key are still a changed source.
        image = Image.open(BytesIO(decrypt_image_bytes(game_file.read_bytes(), key)))
        image.paste((1, 2, 3, 255), (12, 12, 16, 16))
        write_bytes(game_file, encrypt_image_bytes(self.encoded(image), key))
        self.service.recheck(self.identity)
        self.assertIn("runtime source changed", items()[door]["blockedReason"])

    def test_undoing_an_apply_after_a_key_change_leaves_its_edit_ready_again(self):
        # Undoing the apply that wrote an image again under a game update's
        # new key put the old key's file back, which Images then blocked as
        # "cannot identify image file", and Apply included nothing.
        from dazedtl.compatibility.checkpoint_history import undo
        from util.version_update import apply_official_update, preview_official_update

        sign = "img/pictures/sign.png"

        def apply():
            self.choose([sign])
            preview = self.service.action(self.identity, "preview_apply")["preview"]
            self.service.action(self.identity, "apply", {"token": preview["token"]})

        def item():
            return next(
                i for i in self.service.list(self.identity)["items"] if i["id"] == sign
            )

        self.edit(sign, (200, 10, 10))
        apply()
        release = self.game.parent / "release"
        shutil.copytree(Path(__file__).parent / "fixtures/mz-game", release)
        self.shape(release, self.KEYS[1])
        update = preview_official_update(self.game, release, "1.01")
        apply_official_update(
            self.game,
            release,
            "1.01",
            expected_tree=update.proposed_tree,
            expected_original_commit=update.original_commit,
            expected_translation_commit=update.translation_commit,
            expected_asset_manifest=update.proposed_asset_manifest,
            expected_baseline_asset_manifest=update.baseline_asset_manifest,
        )
        self.service.recheck(self.identity)
        apply()
        undo(self.game, self.git("log", "-1", "--format=%H").decode().strip())
        self.service.recheck(self.identity)
        self.assertEqual((item()["state"], item()["blockedReason"]), ("ready", ""))
        apply()
        self.assertEqual(item()["state"], "applied")
        self.assertNotIn("replaced", item()["applied"])

    def test_a_missing_original_after_a_key_change_blocks_only_its_image(self):
        from util.version_update import apply_official_update, preview_official_update

        sign = "img/pictures/sign.png"
        self.edit(sign, (200, 10, 10))
        self.choose([sign])
        preview = self.service.action(self.identity, "preview_apply")["preview"]
        self.service.action(self.identity, "apply", {"token": preview["token"]})
        release = self.game.parent / "release"
        shutil.copytree(Path(__file__).parent / "fixtures/mz-game", release)
        self.shape(release, self.KEYS[1])
        update = preview_official_update(self.game, release, "1.01")
        apply_official_update(
            self.game,
            release,
            "1.01",
            expected_tree=update.proposed_tree,
            expected_original_commit=update.original_commit,
            expected_translation_commit=update.translation_commit,
            expected_asset_manifest=update.proposed_asset_manifest,
            expected_baseline_asset_manifest=update.baseline_asset_manifest,
        )
        (self.game / self.service._index(self.identity).get(sign)["frozen"]).unlink()
        self.service.recheck(self.identity)
        self.scan()
        item = next(
            i for i in self.service.list(self.identity)["items"] if i["id"] == sign
        )
        self.assertEqual(item["state"], "blocked")


class DecodedImagePatchTests(unittest.TestCase):
    """Images an assistant decoded from a game's archives into a folder the
    game never reads, applied there through the Images steps."""

    scan, choose, request, report, recipe, reviewed_candidate = (
        ImageTests.scan,
        ImageTests.choose,
        ImageTests.request,
        ImageTests.report,
        ImageTests.recipe,
        ImageTests.reviewed_candidate,
    )
    git = AppliedImagePatchTests.git

    def setUp(self):
        from dazedtl.compatibility.translation import TranslationEngine
        from util.len_git import setup_git
        from util.len_translation import LenProject

        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.game = root / "game"
        shutil.copytree(Path(__file__).parent / "fixtures/mz-game", self.game)
        self.engine = TranslationEngine(root / "engine")
        self.manifest = {"files": {"data/Map001.json": {}}}
        self.engine.audit_scope(self.game, self.manifest)
        setup_git(LenProject(self.game), version="1.0", current_is_untranslated=True)
        # Decoded after Git was set up, as from the game's archive.
        write_bytes(self.game / "decoded/Picture/title.png", png())
        projects = Projects(root / "profile")
        self.identity = projects.open({"source": str(self.game), "engine": "WOLF"})[
            "id"
        ]
        backend = SimpleNamespace(
            source=root / "engine",
            workspace=root / "engine",
            context=nullcontext,
            game_write=game_write,
        )
        translation = SimpleNamespace(
            workspace=root / "profile",
            idle=lambda *_: None,
            clean_drafts=lambda *_: None,
            writable=lambda _: None,
        )
        self.service = ImageService(
            projects,
            translation,
            SETTINGS,
            backend,
            adapter=ImageCompatibility(backend),
        )
        self.service.assistant(self.identity, "scan", "decoded")
        self.scan()

    def test_a_decoded_image_stays_on_the_branch_but_out_of_every_zip(self):
        # The patch ZIP and the clean game ZIP held the decoded image beside
        # the archive the assistant packed it into again.
        picture = "decoded/Picture/title.png"
        self.assertTrue(self.service.state(self.identity)["profile"]["decoded"])
        candidate = self.reviewed_candidate(picture)
        step = self.service.assistant(self.identity, "apply")
        self.assertEqual((step["next"], step["applied"]), ("done", [picture]))
        # The branch keeps it, so checkpoints restore it.
        self.assertEqual(self.git("show", "HEAD:" + picture), candidate)
        self.assertIn(
            b"/decoded export-ignore dazedtl-decoded-images",
            self.git("show", "HEAD:.gitattributes"),
        )
        self.assertFalse(self.git("status", "--porcelain"))
        for stamped in (True, False):
            self.assertNotIn(
                picture,
                self.engine.patch_files(self.game, self.manifest, stamped=stamped)[
                    "files"
                ],
            )
        # GameUpdate's forge downloads are Git archives too.
        with zipfile.ZipFile(
            BytesIO(self.git("archive", "--format=zip", "HEAD"))
        ) as archive:
            names = archive.namelist()
        self.assertIn("data/Map001.json", names)
        self.assertNotIn(picture, names)
        # The patch ZIP the assistant packages leaves it out too, and still
        # reads current with the image applied that it never holds.
        from dazedtl.translation.release import basis, current, stamp

        built = self.engine.package(
            self.game,
            {
                "mode": "agent",
                "include_images": False,
                "instructions": "",
                "include_glossary_base": False,
                "install_forge": False,
                "install_gameupdate": True,
                "install_tl_inspector": False,
            },
            self.manifest,
            self.game.parent / "deliveries",
        )
        with zipfile.ZipFile(built["path"]) as archive:
            self.assertEqual(archive.namelist(), ["data/", "data/Map001.json"])
        delivery = {**built, "stamp": stamp(built["path"])}
        delivery.update(basis(self.game, delivery.pop("paths")))
        self.assertTrue(current(delivery, self.game))

    def test_kirikiri_bmp_and_tlg_images_are_applied_in_their_own_format(self):
        # KiriKiri games keep title screens and eye-catches as BMP or TLG
        # files, which Images skipped, listing PNG files alone.
        from tests.test_image_formats import bgra, picture, pixels_of, tlg6

        title, menu = "decoded/Picture/タイトル画面.BMP", "decoded/Picture/menu.tlg"
        stream = BytesIO()
        Image.new("RGB", (8, 8), (9, 9, 9)).save(stream, format="BMP")
        write_bytes(self.game / title, stream.getvalue())
        write_bytes(self.game / menu, tlg6(bgra(picture(8, 8, 1)), 4))
        # A PNG keeps the ID it had, its extension in lowercase, so its
        # saved work stays with it.
        write_bytes(self.game / "decoded/Picture/Logo.PNG", png())
        self.scan()
        self.assertEqual(
            sorted(row["id"] for row in self.service.list(self.identity)["items"]),
            sorted(
                [
                    title,
                    menu,
                    "decoded/Picture/title.png",
                    "decoded/Picture/Logo.png",
                ]
            ),
        )
        # Saved as an assistant's editor may, unlike the copy DazedTL makes.
        stream = BytesIO()
        Image.new("RGB", (8, 8), (200, 10, 10)).save(
            stream, format="PNG", compress_level=0
        )
        candidates = {title: stream.getvalue(), menu: png((2, 3, 4, 100))}
        for name, candidate in candidates.items():
            self.reviewed_candidate(name, candidate=candidate)
            step = self.service.assistant(self.identity, "apply")
            self.assertEqual(step["applied"], [name])
        for name, kind in ((title, b"BM"), (menu, b"TLG5")):
            raw = (self.game / name).read_bytes()
            self.assertTrue(raw.startswith(kind))
            np.testing.assert_array_equal(
                pixels_of(raw),
                np.asarray(Image.open(BytesIO(candidates[name])).convert("RGBA")),
            )
        # The game's file holds the candidate's pixels in another format, not
        # its bytes; it still reads applied, not changed since discovery.
        rows = {row["id"]: row for row in self.service.list(self.identity)["items"]}
        for name in candidates:
            self.assertEqual(rows[name]["state"], "applied")
            self.assertFalse(rows[name].get("staleReason"))

    def test_an_image_is_read_again_when_what_reads_it_changes(self):
        # A BMP's PNG copy is made by Pillow, whose newer releases may encode
        # it differently: the saved hash then never matched, and Prepare
        # stopped with "A source image changed during preparation".
        from util import image_formats, image_manager

        title = "decoded/Picture/title.bmp"
        stream = BytesIO()
        Image.new("RGB", (8, 8), (9, 9, 9)).save(stream, format="BMP")
        write_bytes(self.game / title, stream.getvalue())
        self.scan()
        encode = image_formats.to_png

        def newer(raw):
            with Image.open(BytesIO(encode(raw))) as image:
                stream = BytesIO()
                image.save(stream, format="PNG", compress_level=1)
                return stream.getvalue()

        with (
            patch.object(image_formats, "to_png", newer),
            patch.object(image_manager, "to_png", newer),
            patch.object(image_formats, "decoder", lambda: "newer"),
        ):
            self.scan()
            self.choose([title])
            self.service.action(self.identity, "prepare")
            (row,) = self.service.list(self.identity, asset_id=title)["items"]
            self.assertTrue(row["editable"])
        # Its kept original, a PNG from that reader, then differed from the
        # copy read again, so its family said it was translated in the game.
        self.scan()
        self.assertEqual(
            families.translated(self.service._index(self.identity).get(title)), ""
        )

    def test_an_older_backup_original_is_read_again_with_its_image(self):
        # Only the image was read again, so its backup original kept the old
        # reader's hash and the image read as translated in the game.
        from util import image_formats

        title = "decoded/Picture/title.bmp"
        stream = BytesIO()
        Image.new("RGB", (8, 8), (9, 9, 9)).save(stream, format="BMP")
        for path in (title, families.BACKUPS + title):
            write_bytes(self.game / path, stream.getvalue())
        self.scan()
        encode = image_formats.to_png

        def newer(raw):
            with Image.open(BytesIO(encode(raw))) as image:
                stream = BytesIO()
                image.save(stream, format="PNG", compress_level=1)
                return stream.getvalue()

        with (
            patch.object(image_formats, "to_png", newer),
            patch.object(image_formats, "decoder", lambda: "newer"),
        ):
            self.scan()
            row = self.service._index(self.identity).get(title)
        self.assertEqual(row["original"]["path"], families.BACKUPS + title)
        self.assertEqual(families.translated(row), "")

    def test_prepare_reads_an_image_in_another_format_once(self):
        # It was read for the source check, the frozen original and the
        # editable copy: about three seconds for each large TLG. Then every
        # chosen image's copy was held in memory until the last was read.
        from util import image_formats, image_manager

        title = "decoded/Picture/title.bmp"
        stream = BytesIO()
        Image.new("RGB", (8, 8), (9, 9, 9)).save(stream, format="BMP")
        write_bytes(self.game / title, stream.getvalue())
        self.scan()
        self.choose([title, "decoded/Picture/title.png"])
        reads, held, encode = [], [], image_formats.to_png
        workspace = image_manager.copy_plain_assets_to_workspace

        def counted(raw):
            # A PNG comes back as it is.
            if image_formats.image_format(raw) != "png":
                reads.append(raw)
            return encode(raw)

        def copied(*args, copies=None, **options):
            held.extend((copies or {}).items())
            return workspace(*args, copies=copies, **options)

        with (
            patch.object(image_formats, "to_png", counted),
            patch.object(image_manager, "to_png", counted),
            patch.object(image_manager, "copy_plain_assets_to_workspace", copied),
        ):
            self.service.action(self.identity, "prepare")
        row = self.service._index(self.identity).get(title)
        self.assertEqual(len(reads), 1)
        self.assertEqual(
            [(key, type(value)) for key, (_, value) in held], [(title, type(self.game))]
        )
        self.assertEqual(
            (self.game / row["editable"]).read_bytes(),
            encode(stream.getvalue()),
        )

    def test_a_prepare_stopped_partway_leaves_nothing_that_blocks_the_next(self):
        # A later image's check stopped Prepare after an earlier image's
        # original was kept with no record naming it, so every later Prepare
        # stopped with "Unrecognized preserved image files exist".
        title, picture = "decoded/Picture/title.bmp", "decoded/Picture/title.png"
        stream = BytesIO()
        Image.new("RGB", (8, 8), (9, 9, 9)).save(stream, format="BMP")
        write_bytes(self.game / title, stream.getvalue())
        self.scan()
        originals = self.game / service_module.WORK / "originals"
        adapter, source_bytes = self.service.adapter, self.service.adapter.source_bytes

        def changed(root, row, key):
            raw = source_bytes(root, row, key)
            return raw + b"changed" if row["id"] == title else raw

        def prepare(*identities):
            self.service.action(
                self.identity, "prepare", {"asset_ids": list(identities)}
            )

        with (
            patch.object(adapter, "source_bytes", changed),
            self.assertRaisesRegex(ValueError, "A source image changed"),
        ):
            prepare(picture, title)
        self.assertFalse([path for path in originals.rglob("*") if path.is_file()])
        # A kill cleans nothing up; what it leaves blocks nothing, also once
        # the image changes.
        with (
            patch.object(adapter, "source_bytes", changed),
            patch.object(service_module.system, "unlink"),
            self.assertRaises(ValueError),
        ):
            prepare(picture, title)
        write_bytes(self.game / picture, png((5, 6, 7, 255)))
        self.scan()
        prepare(picture, title)
        index = self.service._index(self.identity)
        self.assertTrue(all(index.get(name)["frozen"] for name in (picture, title)))
        # One an older version left is the image's own when it holds the
        # bytes Prepare would keep, and refused when it differs.
        logo, other = "decoded/Picture/logo.png", "decoded/Picture/other.png"
        for name in (logo, other):
            write_bytes(self.game / name, png((1, 2, 3, 255)))
        self.scan()
        for name, raw in ((logo, png((1, 2, 3, 255))), (other, png())):
            kept = PurePosixPath(name).with_name(
                PurePosixPath(index.get(name)["editable"]).name
            )
            write_bytes(originals / kept, raw)
        prepare(logo)
        self.assertTrue(index.get(logo)["frozen"])
        with self.assertRaisesRegex(ValueError, "Unrecognized preserved image files"):
            prepare(other)

    def test_undoing_an_apply_into_a_decoded_folder_puts_its_original_back(self):
        # Undoing the apply deleted the decoded image, which only the apply
        # had brought onto the branch, so Images read it missing and the
        # archive packed again would lose it.
        from dazedtl.compatibility.checkpoint_history import go_back, undo

        picture = "decoded/Picture/title.png"
        original = (self.game / picture).read_bytes()

        def reads():
            state = self.service.state(self.identity)
            path = self.game / picture
            raw = path.read_bytes() if path.exists() else None
            counts = state["counts"]
            return raw, counts["applied"], counts["needsReview"], counts["missing"]

        candidate = self.reviewed_candidate(picture)
        self.service.assistant(self.identity, "apply")
        log = self.git("log", "-3", "--format=%H %s").decode().splitlines()
        (applied, kept, setup), subjects = zip(*(row.split(" ", 1) for row in log))
        self.assertEqual(
            subjects[:2],
            (
                "Translate: Apply translated images",
                "Translate: Keep the decoded images' originals",
            ),
        )
        undone = undo(self.game, applied)
        self.assertEqual(reads(), (original, 0, 1, 0))
        undo(self.game, undone["commit"])
        self.assertEqual(reads(), (candidate, 1, 0, 0))
        go_back(self.game, kept)
        self.assertEqual(reads(), (original, 0, 1, 0))
        # Before the checkpoint keeping it, it was the decoded original too.
        go_back(self.game, setup)
        self.assertEqual(reads(), (original, 0, 1, 0))
