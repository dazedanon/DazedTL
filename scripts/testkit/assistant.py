"""Plays the coding assistant of an Assistant-led project in agent mode, for
test scenarios: each step runs the project helper the way the starting prompt
tells an assistant to, and game text moves only through DazedTL's operations.

    python scripts/testkit/assistant.py STEP --helper-json HELPER --game GAME
    python scripts/testkit/assistant.py edit-images --game GAME --request FILE [--error ID]...
    python scripts/testkit/assistant.py task-worker --helper-json HELPER --game GAME --line LINES

task-worker plays the worker a copied Guided task's lines LINES start: it
runs the line they give it and prints the task's text and the helper
arguments that finish the task, which the scenario runs once it did the work.

lines plays the worker the copied task of lines handed over on Lines starts
(--line LINES): it translates each request `lines` hands it, keeping each
line's codes, saves each reply and goes on until no line waits, then
finishes the task; --drop ID saves that line without its codes first and
again with them once refused, and --error ID declines it. It prints each
reply it got.

orchestrate plays the session the starting prompt is pasted into: it runs
orchestrate and starts each worker it names as a process of its own, worker
--line LINE, which reads nothing but its line, its brief and the helper and
does its phase with the steps below; it stops before a phase --until names,
at Text QA's review, which the scenario coordinates, once --requests requests
are saved, or with --interrupt PHASE once that phase's worker stopped before
its end report, and prints the phases orchestrate named and what each worker
said. --complete, --miss and --whole-keys go on to its workers.

STEP is otherwise setup (identify, record the original, prepare, set up Git), organize (list the
game's Japanese as source units and organize them into a run, with
--complete saying they cover all of it, as an API run needs, and --miss ID
leaving out the unit with that ID, as an extractor that misses a line players
read), translate
[--requests N] (as the run's orchestrator, start the workers run names and
answer as each one the requests it is handed, the first N only when given),
write (write every saved translation into the game, checking that
the choice labels and help markers the game finds by their Japanese stay),
images (index the game's images and investigate them, recommending each
whose file name starts with text_), archived-images (decode a WOLF game's
Data/Picture.wolf into a folder, translate its text_ images through the
Images steps on that folder, pack it again and checkpoint it, checking that
the patch's download holds the image only inside the archive),
kirikiri-images (unpack a KiriKiri game's data.xp3 with Len's XP3 tool into a
folder, translate its text_ images, a BMP and a TLG, through the Images steps
on that folder and pack the applied ones into a patch.xp3, checking each
stays in its own format), tyrano-images (translate a TyranoScript game's text_
images, a still GIF button, through the Images steps on its data folder,
checking each stays in its own format),
movies (subtitle the game's movies through the movie steps: save each one's
stills, report the one named op... as holding words and the way the task
says the game shows subtitles, time the opening's lines and apply them),
movie-task (follow the movie task a user copied in Movies, of a Guided
project too, whose text is --task FILE: the investigation as movies does it,
or the subtitle task with the opening's lines, leaving Apply to the user),
edit-images (answer the image editing task whose request is FILE, of a
Guided project too, editing each image's working copy and reviewing it, or
reporting an error for each ID given with --error),
checkpoint, the operation assistants started before the app checkpointed
their work ran, play (run the release playtest and wait for it, printing
where it stands), widths (run the layout check and save each Line width
from the narrowest text box whose text is fitted to it, printing the
budgets, the widths saved and the boxes not seen), untranslated (translate the text Text QA counts as never
translated through the extraction and injection steps, play the game and
prepare QA again, as qa's next step says, printing those locations and QA's status then),
check (for a TyranoScript game, run qa --check, correct two of its hits through
correction receipts, answer the third, write the game again and check again,
printing both checks and the hits),
qa-applied (report the
qa phase complete once Text QA's
apply saved its work, as qa's next step says), final-check (play the game
again after QA's apply, require the playtest to settle and report its
problems and coverage), package (report QA done and package the patch),
hook-probes (write a Unity game's probes, answer them as its plugin's
self-test would and check the answers, or with --unanswered check before it
answered, printing what the check says, or with --staged leave the answers
for the stand-in game to write as it starts) or
feedback (give tool feedback as the translation's last step, for a Guided
project too).
Each step reports the phase it enters, as the starting prompt asks, and
write reports QA once it is done.
HELPER is a JSON list: the project helper's command without its subcommand.
"""

import argparse
import hashlib
import io
import json
import re
import shlex
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from PIL import Image

# The engine's helpers, for the WolfDawn build bundled for this system.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend/dazedtl/engine"))

from util import code_text

# The input every organize command the old prompt's step 5 printed carries
# (translation/claims organize_command); a phase's worker reads it from its
# brief instead (briefed).
HAND_OUT = "worker-runs-v1"

JAPANESE = re.compile(r"[぀-ヿ一-鿿]")
# Japanese punctuation, such as 「」 or ！？: the starting prompt has an
# extractor take a line of it without letters too, which the census counts
# as unsent and DazedTL writes without a request.
MARKS = re.compile(r"[\u3001-\u303f\uff01-\uff60]")
# A run of Japanese text, its punctuation included.
SOURCE_RUN = re.compile(r"[぀-ヿ一-鿿\u3001-\u303f\uff01-\uff60]+")
LATIN = re.compile(r"[A-Za-z]")
# A file name, a switch name or another identifier of an English game.
IDENTIFIER = re.compile(r"(?=[\w./-]*[\d_./])[\w./-]+")
WORK = ".dazedtl/len-method/work"
MANIFEST = f"{WORK}/manifest.json"
# The Unity game's text and the BepInEx plugin its patch ships.
LINES = "Fixture_Data/StreamingAssets/lines.json"
PLUGIN = "BepInEx/plugins/FixtureEnglish"
STORE = f"{PLUGIN}/translation.json"
# The ASCII form of the Japanese marks an export's English may keep, which a
# runtime hook's English must not (SKILL.md, "What counts as untranslated
# text").
ASCII_MARKS = str.maketrans(
    {"…": "...", "‥": "..", "！": "!", "？": "?", "。": ".", "、": ",", "─": "-"}
)
# A .NET format item, which the game's code fills before showing the line.
FORMAT_ITEM = re.compile(r"\{\d+(?:,-?\d+)?(?::[^{}]*)?\}")
# The folder a WOLF game's Data/Picture.wolf is decoded into, which the game
# doesn't read.
DECODED = "decoded/Picture"
# The folder a KiriKiri game's data.xp3 is unpacked into, and Len's XP3 tools.
XP3_DECODED = "decoded/data"
XP3_TOOLS = (
    Path(__file__).resolve().parents[2]
    / "backend/dazedtl/engine/data/skills/game-translation/tools/Game Archives/KiriKiri XP3"
)
# Where an assistant keeps its image recipes and the scripts they run.
RESOURCES = ".dazedtl/image_translation_resources"
RENDERER = f"{RESOURCES}/scripts/render.py"
# A movie opening's timed lines as the subtitle task asks for them, within
# the movie variants' four seconds: its printed title, then the song.
OPENING_LINES = [
    {
        "start": 0.5,
        "end": 1.5,
        "source": "きらめく朝に 目を覚まして",
        "translation": "Waking up to a sparkling morning",
        "heard": False,
    },
    {
        "start": 1.8,
        "end": 2.8,
        "source": "新しい扉を開こう",
        "translation": "Let's open a brand-new door",
        "heard": False,
    },
    {
        "start": 3.0,
        "end": 3.6,
        "source": "夢のかけらを集めて",
        "translation": "Gathering the pieces of a dream",
        "heard": True,
    },
]


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


class Assistant:
    def __init__(self, helper: list[str], game: Path):
        self.command = helper
        self.game = game
        self.work = game / WORK
        self.work.mkdir(parents=True, exist_ok=True)
        self.state = self.work / "scripted-assistant.json"
        # The hand-out its organize commands carry.
        self.hand_out: str | None = HAND_OUT
        # A VX Ace game's text is translated in its JSON exports.
        self.ace = any(game.glob("Data/*.rvdata2"))
        # A WOLF RPG Editor game keeps its files in Data's archives.
        self.wolf = any(game.glob("Data/*.wolf"))
        # A TyranoScript game's text is its scenario scripts.
        self.tyrano = (game / "tyrano").is_dir()
        # A KiriKiri game keeps its files in xp3 archives beside its exe.
        self.kirikiri = any(game.glob("*.xp3"))
        # A Unity game's English comes from a BepInEx plugin's store, which
        # its hooks look the game's text up in at run time.
        self.unity = any(path.is_dir() for path in game.glob("*_Data"))
        self.data = "ace_json" if self.ace else "data"
        # Whether its units leave out where each line sits in the game, as an
        # extractor written before Lines could edit these lines (--unlocated).
        self.unlocated = False
        # The game's language pair, which the game's own settings may name.
        settings = game / ".dazedtl/settings.json"
        languages = (
            json.loads(settings.read_text(encoding="utf-8-sig")).get("languages", {})
            if settings.is_file()
            else {}
        )
        self.source = languages.get("source", "Japanese")
        self.target = languages.get("target", "English")

    def helper(self, *args):
        result = subprocess.run(
            [*self.command, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if result.returncode:
            raise SystemExit(f"helper {' '.join(args)} failed: {result.stderr.strip()}")
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def operation(self, action, arguments=None, minutes=10):
        path = self.work / f"op-{action}.json"
        path.write_text(
            json.dumps(arguments or {}, ensure_ascii=False), encoding="utf-8"
        )
        job = self.helper("operation", action, "--arguments-file", str(path))
        run = self.helper("run", "--run", job["id"], "--wait", str(minutes))
        if run["status"] != "complete":
            raise SystemExit(f"{action}: {json.dumps(run, ensure_ascii=False)[:2000]}")
        return run

    def len_tool(self, script, *args):
        """Runs one of Len's Python tools with the command the starting
        prompt gives an assistant (python_command), whose UTF-8 mode a tool
        printing a Japanese game path needs on Windows."""
        from util.system import python_command

        result = subprocess.run(
            python_command(XP3_TOOLS / script, *args),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if result.returncode:
            raise SystemExit(f"{script} failed: {result.stderr.strip()}")

    def report(self, phase, done=False):
        """Reports `phase` active, or with `done` complete, as a complete
        report carries preparation and extraction complete once they are
        behind it, which the app's progress record keeps."""
        order = (
            "preparation",
            "extraction",
            "translation",
            "images",
            "injection",
            "qa",
            "patch",
        )
        phases = {
            name: "complete"
            for name in ("preparation", "extraction")
            if order.index(name) < order.index(phase)
        }
        report = (
            {"phases": {**phases, phase: "complete"}}
            if done
            else {
                "phase": phase,
                "phases": phases,
            }
        )
        path = self.work / "report.json"
        path.write_text(json.dumps(report), encoding="utf-8")
        self.helper("progress", "--input", path.relative_to(self.game).as_posix())

    def newest_run(self):
        """The project's newest translation run, as state lists it, which a
        session reads instead of remembering it."""
        return next(
            job["id"]
            for job in self.helper("state")["jobs"]
            if job["kind"] == "translation" and not job.get("finishes")
        )

    def remembered(self):
        if self.state.is_file():
            return json.loads(self.state.read_text(encoding="utf-8"))
        return {}

    def remember(self, **values):
        self.state.write_text(
            json.dumps({**self.remembered(), **values}, ensure_ascii=False),
            encoding="utf-8",
        )

    def setup(self):
        """Prepares the game and investigates it, as the old starting prompt's
        steps 1 to 4 did in one session."""
        self.prepare_game()
        self.investigate_text()

    def investigate_text(self):
        """The setup investigation's glossary entries."""
        if self.tyrano:
            # The investigation's glossary names the game's forest.
            self.glossary("エルフの森 (Elven Woods)")
        events = self.game / self.data / "Map001.json"
        if events.is_file() and "\\\\N[1]" in events.read_text(encoding="utf-8-sig"):
            # It names the actor the text shows by her code with her ID.
            self.glossary("ミカ (Mika) - Female, actor ID 1")

    def prepare_game(self):
        self.helper("state")
        self.report("preparation")
        evidence = self.work / "engine.md"
        evidence.write_text(
            "WOLF RPG Editor: Game.exe and Data/*.wolf archives.\n"
            if self.wolf
            else "Unity Mono: Fixture_Data and a BepInEx 5 plugin.\n"
            if self.unity
            else "KiriKiri: Game.exe and data.xp3.\n"
            if self.kirikiri
            else "TyranoScript: tyrano and data/scenario/*.ks.\n"
            if self.tyrano
            else "RPG Maker VX Ace: Data/*.rvdata2 and Game.ini.\n"
            if self.ace
            else "RPG Maker MV/MZ: data/System.json and js/plugins.js.\n",
            encoding="utf-8",
        )
        engine = (
            "WOLF RPG Editor"
            if self.wolf
            else "Unity Mono"
            if self.unity
            else "KiriKiri"
            if self.kirikiri
            else "TyranoScript"
            if self.tyrano
            else "RPG Maker VX Ace"
            if self.ace
            else "RPG Maker MZ"
        )
        self.helper("identify", "--engine", engine, "--evidence", f"{WORK}/engine.md")
        self.operation("record_original")
        if self.unity:
            # The plugin the patch ships: its build and its store, which
            # write() fills from the translation.
            (self.game / PLUGIN).mkdir(parents=True, exist_ok=True)
            (self.game / PLUGIN / "FixtureEnglish.dll").write_bytes(b"MZ stand-in")
            (self.game / STORE).write_text("{}", encoding="utf-8")
            (self.game / MANIFEST).write_text(
                json.dumps({"files": [f"{PLUGIN}/FixtureEnglish.dll", STORE]}),
                encoding="utf-8",
            )
            self.operation(
                "git_setup",
                {"manifest": MANIFEST},
            )
            return
        if self.wolf or self.tyrano or self.kirikiri:
            # The archives the translation packs again, or the scenarios it
            # writes, are its patch; a KiriKiri game's is the patch.xp3 it
            # packs.
            files = sorted(
                path.relative_to(self.game).as_posix()
                for path in self.game.glob(
                    "Data/*.wolf"
                    if self.wolf
                    else "patch.xp3"
                    if self.kirikiri
                    else "data/scenario/*.ks"
                )
            )
            (self.game / MANIFEST).write_text(
                json.dumps({"files": files}), encoding="utf-8"
            )
            self.operation(
                "git_setup",
                {"manifest": MANIFEST},
            )
            return
        self.operation("rpgmaker_prepare")
        files = sorted(
            f"{self.data}/{path.name}"
            for path in (self.game / self.data).glob("*.json")
        )
        if self.ace:
            files += sorted(
                f"Data/{path.name}" for path in (self.game / "Data").glob("*.rvdata2")
            )
        else:
            files.append("js/plugins.js")
        (self.game / MANIFEST).write_text(
            json.dumps({"files": files}), encoding="utf-8"
        )
        self.operation("git_setup", {"manifest": MANIFEST})

    def images(self):
        """Indexes the game's images and saves a complete investigation that
        recommends the ones a game variant names text_, as lettered."""
        self.helper("images", "--scan")
        self.investigate()
        status = self.helper("images", "--status")
        print(json.dumps(status["counts"]))

    def investigate(self):
        """Saves a complete investigation that recommends each image named
        text_."""
        step = self.helper("images", "--investigate")
        request = json.loads(
            Path(step["task"]).with_suffix(".json").read_text(encoding="utf-8")
        )
        report = {
            "version": 1,
            "kind": "discovery",
            "projectId": request["projectId"],
            "requestId": request["id"],
            "inventoryRevision": request["inventoryRevision"],
            "complete": True,
            "assets": [
                {
                    "id": asset["id"],
                    "sourceHash": asset["sourceHash"],
                    "classification": "recommended"
                    if Path(asset["path"]).name.startswith("text_")
                    else "no_text",
                    "method": "visual",
                    "examined": True,
                    "reason": "",
                    "evidence": "contact sheet",
                    "variants": [],
                }
                for asset in request["assets"]
            ],
        }
        Path(step["report"]).write_text(json.dumps(report), encoding="utf-8")

    def archived_images(self):
        """Translates the images of a WOLF game's Data/Picture.wolf as the
        starting prompt says for images in archives: decoded with WolfDawn
        into a folder the game doesn't read, run through the Images steps on
        that folder, packed into the archive again and checkpointed. Prints
        what the steps, the patch's Git and its download hold."""
        self.report("images")
        found = subprocess.run(
            [*self.command, "images", "--status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if not found.returncode:
            raise SystemExit("images --status read images before they were decoded")
        print("Before decoding:", found.stderr.strip())
        from util.wolfdawn import ensure_wolf_binary

        wolf = str(ensure_wolf_binary())
        decoded = self.game / DECODED
        subprocess.run(
            [wolf, "unpack", str(self.game / "Data/Picture.wolf"), "-o", str(decoded)],
            check=True,
            capture_output=True,
        )
        self.helper("images", "--scan", "--root", DECODED)
        self.investigate()
        step = self.helper("images", "--translate")
        edit_images(self.game, Path(step["task"]).with_suffix(".json"))
        applied = self.helper("images", "--apply")
        if applied["next"] != "done" or applied["problems"]:
            raise SystemExit("images --apply: " + json.dumps(applied)[:2000])
        print("Applied:", ", ".join(applied["applied"]))
        print("Counts:", json.dumps(applied["counts"]))
        archive = self.game / "Data/Picture.wolf"
        subprocess.run(
            [wolf, "pack", str(decoded), "-o", str(archive)],
            check=True,
            capture_output=True,
        )
        self.checkpoint("images: pack Picture.wolf again")
        # The patch, the translation branch, holds the packed archive with
        # the translated image and the CGs as they were.
        with tempfile.TemporaryDirectory() as folder:
            packed = Path(folder) / "Picture.wolf"
            packed.write_bytes(
                subprocess.run(
                    ["git", "-C", str(self.game), "show", "HEAD:Data/Picture.wolf"],
                    capture_output=True,
                    check=True,
                ).stdout
            )
            subprocess.run(
                [wolf, "unpack", str(packed), "-o", str(Path(folder) / "out")],
                check=True,
                capture_output=True,
            )
            for name in ("text_title.png", "cg/cg_0000.png", "cg/cg_0001.png"):
                if (Path(folder) / "out" / name).read_bytes() != (
                    decoded / name
                ).read_bytes():
                    raise SystemExit(f"The patch's Picture.wolf differs at {name}")
        tracked = subprocess.run(
            ["git", "-C", str(self.game), "ls-files", "-z"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split("\0")
        print(
            "Patch:",
            ", ".join(name for name in tracked if name and not name.startswith(".")),
        )
        # GameUpdate downloads the patch as the forge's archive of the
        # branch, which carries the decoded image only inside Picture.wolf.
        with tempfile.TemporaryDirectory() as folder:
            download = Path(folder) / "download.zip"
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.game),
                    "archive",
                    "--format=zip",
                    "--output",
                    str(download),
                    "HEAD",
                ],
                check=True,
            )
            with zipfile.ZipFile(download) as archive:
                files = [name for name in archive.namelist() if not name.endswith("/")]
        if "Data/Picture.wolf" not in files or any(
            name.startswith(DECODED + "/") for name in files
        ):
            raise SystemExit("The patch download holds " + ", ".join(files))
        print(
            "Download:", ", ".join(name for name in files if not name.startswith("."))
        )
        self.report("patch")

    def kirikiri_images(self):
        """Translates the lettered images of a KiriKiri game's data.xp3 as the
        starting prompt says for images in archives: unpacked with Len's XP3
        tool into a folder the game doesn't read, run through the Images
        steps on that folder, and the applied images packed into a
        patch.xp3, which KiriKiri reads before data.xp3, and checkpointed.
        Prints what the steps and the patch hold."""
        self.report("images")
        decoded = self.game / XP3_DECODED
        self.len_tool("unpack_xp3.py", self.game / "data.xp3", decoded)
        names = [
            Path(name).relative_to(XP3_DECODED).as_posix()
            for name in self.translate_images("--root", XP3_DECODED)
        ]
        self.len_tool(
            "pack_xp3.py", self.game / "patch.xp3", "--root", decoded, "--flat", *names
        )
        (self.game / MANIFEST).write_text(
            json.dumps({"files": ["patch.xp3"]}), encoding="utf-8"
        )
        self.checkpoint("images: pack patch.xp3")
        # The patch holds patch.xp3, the applied images in it by bare name.
        with tempfile.TemporaryDirectory() as folder:
            packed = Path(folder) / "patch.xp3"
            packed.write_bytes(
                subprocess.run(
                    ["git", "-C", str(self.game), "show", "HEAD:patch.xp3"],
                    capture_output=True,
                    check=True,
                ).stdout
            )
            out = Path(folder) / "out"
            self.len_tool("unpack_xp3.py", packed, out)
            held = sorted(path.name for path in out.iterdir())
            for name in names:
                if (out / Path(name).name).read_bytes() != (
                    decoded / name
                ).read_bytes():
                    raise SystemExit(f"The patch's patch.xp3 differs at {name}")
        print("patch.xp3:", ", ".join(held))
        self.report("patch")

    def movies(self):
        """Subtitles the game's movies as the movie tasks say: lists them,
        follows the investigation task (investigate_movies) and the subtitle
        task (subtitle_movies), then applies the lines, waiting while they
        are drawn in. Prints what each step left."""
        self.helper("movies", "--scan")
        step = self.helper("movies", "--investigate")
        task = Path(step["task"])
        listed = json.loads(task.with_suffix(".json").read_text(encoding="utf-8"))
        shown, stills = investigate_movies(
            self.command,
            self.game,
            task.read_text(encoding="utf-8"),
            listed,
            step["report"],
        )
        step = self.helper("movies", "--translate")
        task = Path(step["task"])
        listed = json.loads(task.with_suffix(".json").read_text(encoding="utf-8"))
        subtitle_movies(self.command, self.game, listed, step["report"])
        applied = self.helper("movies", "--apply")
        if applied["problems"] or applied["next"] != "done" or applied.get("drawing"):
            raise SystemExit("movies --apply: " + json.dumps(applied)[:2000])
        print("Stills:", json.dumps(stills))
        print("Shown:", shown)
        print("Subtitled:", ", ".join(listed["movies"]))
        print("Applied:", ", ".join(applied["applied"]))
        if applied.get("setup"):
            print("Setup:", self.movie_setup(applied["setup"]))

    def movie_setup(self, setup):
        """Does what a movie step's setup says for a KiriKiri game: packs
        an Override.tjs holding the line it gives into the game's
        patch.xp3, beside what that archive already holds, and checkpoints
        it. Returns the line."""
        line = setup.rstrip().rsplit("\n", 1)[-1]
        if not self.kirikiri or "Override.tjs" not in setup or "Scripts." not in line:
            raise SystemExit(
                f"The movie steps' setup is not a KiriKiri game's: {setup}"
            )
        patch = self.game / "patch.xp3"
        with tempfile.TemporaryDirectory() as folder:
            held = Path(folder) / "held"
            held.mkdir()
            if patch.is_file():
                self.len_tool("unpack_xp3.py", patch, held)
            script = held / "Override.tjs"
            own = script.read_text(encoding="utf-8") if script.is_file() else ""
            if line not in own:
                script.write_text(own + line + "\n", encoding="utf-8")
            self.len_tool("pack_xp3.py", "--root", held, "--flat", "--overwrite", patch)
        (self.game / MANIFEST).write_text(
            json.dumps({"files": ["patch.xp3"]}), encoding="utf-8"
        )
        self.checkpoint("movies: load the subtitle script")
        return line

    def tyrano_images(self):
        """Translates the lettered GIF menu button of a TyranoScript game's
        theme through the Images steps on the image folder they suggest,
        the game's data. Prints what the steps hold."""
        self.report("images")
        self.translate_images()

    def translate_images(self, *scan):
        """Runs the Images steps, scanning with the options `scan`: an
        investigation recommending each text_ image, the translation task
        answered by edit_images and apply, checking that each image is
        applied in its own format and holds the edit. Returns the applied
        images' game paths."""
        from util.image_formats import image_format, png_name, to_png

        self.helper("images", "--scan", *scan)
        self.investigate()
        step = self.helper("images", "--translate")
        edit_images(self.game, Path(step["task"]).with_suffix(".json"))
        applied = self.helper("images", "--apply")
        if applied["next"] != "done" or applied["problems"]:
            raise SystemExit("images --apply: " + json.dumps(applied)[:2000])
        print("Applied:", ", ".join(applied["applied"]))
        for name in applied["applied"]:
            raw = (self.game / name).read_bytes()
            edited = self.game / ".dazedtl/images" / png_name(name)
            with (
                Image.open(edited) as copy,
                Image.open(io.BytesIO(to_png(raw))) as game,
            ):
                same = copy.convert("RGBA").tobytes() == game.convert("RGBA").tobytes()
            own = Path(name).suffix.casefold().removeprefix(".")
            if image_format(raw) != {"jpg": "jpeg"}.get(own, own) or not same:
                raise SystemExit(f"{name} was not applied in its own format")
        return applied["applied"]

    def glossary(self, entry):
        """Adds `entry` to the game's own glossary entries, before the base
        glossary's, as the setup investigation saves them."""
        from util.paths import GLOSSARY_BASE_SEPARATOR

        path = self.game / ".dazedtl/glossary.txt"
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        own, separator, base = text.partition(GLOSSARY_BASE_SEPARATOR)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"{own.rstrip()}\n{entry}\n\n{separator}{base}", encoding="utf-8"
        )

    def scenario_lines(self):
        """A TyranoScript game's text lines by unit ID, with what each line
        keeps around its text: its file, line number, trailing tags and the
        speaker its #name line gives."""
        found = {}
        for path in sorted((self.game / "data/scenario").glob("*.ks")):
            speaker = None
            for number, line in enumerate(path.read_text(encoding="utf-8").split("\n")):
                if line.startswith("#"):
                    speaker = line[1:] or None
                    continue
                if not line or line[0] in "*[@;":
                    continue
                text = re.sub(r"(\[[a-z]+\])+$", "", line)
                found[f"{path.stem}/{number}"] = (
                    path,
                    number,
                    text,
                    line[len(text) :],
                    speaker,
                )
        return found

    def check(self):
        """Follows the QA step for an engine Text QA can't read: runs qa
        --check, corrects the forest's first line and the inn's price
        through correction receipts, answers the forest's second line,
        injects the corrections and checks again; returns both checks'
        counts and the hits."""
        first = self.helper("qa", "--check")
        report = json.loads((self.game / first["report"]).read_text(encoding="utf-8"))
        by_unit = {unit["unit"]: hit for hit in report["hits"] for unit in hit["units"]}
        expected = {
            "first/3": "glossary",
            "first/5": "visible-number-mismatch",
            "first/7": "glossary",
        }
        if {unit: hit["rule"] for unit, hit in by_unit.items()} != expected:
            raise SystemExit(
                "qa --check found other hits: "
                + json.dumps(report["hits"], ensure_ascii=False)[:2000]
            )
        corrected = {
            "first/3": "Welcome to the Elven Woods.",
            "first/5": "The inn costs 100 gold.",
        }
        run = self.newest_run()
        index, total, receipts = 0, 1, {}
        while index < total:
            out = self.work / f"request-{index}.json"
            self.helper(
                "request", "--run", run, "--index", str(index), "--output", str(out)
            )
            reply = json.loads(out.read_text(encoding="utf-8"))
            total, request = reply["total"], reply["request"]
            fixes = {
                key: corrected[key] for key in request["sources"] if key in corrected
            }
            if fixes:
                receipts[request["id"]] = {
                    "request_sha256": request["fingerprint"],
                    "replaces_sha256": reply["result"]["result_sha256"],
                    "translations": {**reply["result"]["translations"], **fixes},
                }
            index += 1
        for number, (batch, receipt) in enumerate(receipts.items()):
            path = self.work / f"correction-{number}.json"
            path.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
            self.helper(
                "accept",
                "--run",
                run,
                "--batch",
                batch,
                "--input",
                path.relative_to(self.game).as_posix(),
            )
        answers = self.work / "qa-answers.json"
        answers.write_text(
            json.dumps(
                {
                    by_unit["first/7"][
                        "id"
                    ]: "Lili calls the forest by its old name here."
                }
            ),
            encoding="utf-8",
        )
        second = self.helper("qa", "--check", "--answers", str(answers))
        if second["open"] or second["answered"] != 1:
            raise SystemExit(f"qa --check after the corrections: {second}")
        self.write()
        return {"first": first, "second": second, "hits": report["hits"]}

    def checkpoint(self, message="translation: write English"):
        self.operation("checkpoint", {"manifest": MANIFEST, "message": message})

    def finished(self, phase=None, next_action="", patch=None):
        """Reports every phase through QA complete, which records QA's
        evidence, with `phase` the one now worked in: patch, or none while
        the assistant plays the game after QA; `patch` sets the patch
        phase's state otherwise, complete once it is packaged."""
        done = dict.fromkeys(
            ("preparation", "extraction", "translation", "injection", "qa"),
            "complete",
        )
        path = self.work / "report.json"
        path.write_text(
            json.dumps(
                {
                    "phase": phase,
                    "text": f"{WORK}/translation-units.json",
                    "phases": {
                        **done,
                        "patch": patch or ("active" if phase == "patch" else "pending"),
                    },
                    "next_action": next_action,
                }
            ),
            encoding="utf-8",
        )
        self.helper("progress", "--input", path.relative_to(self.game).as_posix())

    def widths(self):
        """Measures the game's text boxes with the layout check and saves
        each Line width from the narrowest box whose text is fitted to it,
        as the starting prompt's fitting step says; returns the boxes it
        found, their budgets, the widths saved and the boxes not seen, which
        an assistant names in status.md."""
        from util.game_settings import load_game_wrap_widths

        asked = {
            "width": 55,
            "faceWidth": 50,
            "listWidth": 70,
            "noteWidth": 70,
            "messageRows": 4,
        }
        path = self.work / "widths.json"
        path.write_text(json.dumps(asked), encoding="utf-8")
        layout = (
            self.helper("playtest", "--layout", str(path), "--wait", "10").get("layout")
            or {}
        )
        if (layout.get("operation") or {}).get("status") != "complete":
            raise SystemExit(f"The layout check did not finish: {layout}")
        widths = dict(asked)
        for area, budget in layout["budgets"].items():
            if budget.get("suggested"):
                widths[area] = max(20, budget["suggested"])
        widths["faceWidth"] = min(widths["faceWidth"], widths["width"])
        path.write_text(json.dumps(widths), encoding="utf-8")
        self.operation(
            "line_widths", {"widths": path.relative_to(self.game).as_posix()}
        )
        saved = load_game_wrap_widths(self.game)
        if saved != widths:
            raise SystemExit(f"Saved {saved}, not the narrowest boxes' {widths}.")
        return {
            "boxes": len(layout["boxes"]),
            "budgets": layout["budgets"],
            "saved": saved,
            "unseen": [
                f"{box['id']}: {box['why']}"
                for box in layout["boxes"]
                if box.get("seen") is False
            ],
        }

    def play(self):
        """Runs the release playtest and waits for it, as the QA step says
        after injection and again after QA's apply; returns where it stands."""
        status = self.helper("playtest", "--run", "--wait", "20")
        if (status.get("operation") or {}).get("status") != "complete":
            raise SystemExit(
                "The playtest did not finish: "
                + json.dumps(status.get("operation"), ensure_ascii=False)
            )
        return status

    def untranslated(self):
        """Translates the never-translated text Text QA counts as
        untranslated through the extraction and injection steps, as qa's
        next step says: each listed location becomes a unit, which organize
        and translate answer, is written into the game, the game is played
        again and QA reads it again. Returns those locations and QA's status
        then."""
        listed = self.untranslated_units()
        self.translate(phase=False)
        saved = self.helper("results", "--run", self.newest_run())
        results = json.loads((self.game / saved["path"]).read_text(encoding="utf-8"))
        self.write_counted(results.get("translations", results))
        # The assistant played the game before, so QA takes the new report.
        self.play()
        return {"translated": listed, "qa": self.helper("qa", "--prepare")}

    def untranslated_units(self):
        """The extraction half of QA's untranslated text: each location Text
        QA lists becomes a unit, organized into a run whose requests go to
        workers. Returns the locations."""
        status = self.helper("qa", "--status")
        if not status.get("untranslated"):
            raise SystemExit(f"Text QA counts no untranslated text: {status['next']}")
        listed = json.loads(
            (self.work / "qa-untranslated.json").read_text(encoding="utf-8")
        )["texts"]
        # The extractor: each location's text as the game holds it, since
        # QA's list cuts a long one short.
        found = {}
        for row in listed:
            _document, node, key = self.located(row["file"], row["pointer"])
            found[f"qa:{row['file']}#{row['pointer']}"] = node[key]
        path = self.work / "source-units.json"
        units = json.loads(path.read_text(encoding="utf-8"))["units"]
        units += [
            {
                "id": identity,
                "group": "Other",
                "scene": "Other",
                "source": text,
                "kind": "ui",
                "speaker": None,
            }
            for identity, text in found.items()
        ]
        path.write_text(
            json.dumps({"version": 1, "units": units}, ensure_ascii=False),
            encoding="utf-8",
        )
        organized = self.helper(
            "organize",
            "--input",
            f"{WORK}/source-units.json",
            "--complete",
            *(["--hand-out", self.hand_out] if self.hand_out else []),
        )
        self.remember(run=organized.get("run", organized)["id"])
        return listed

    def write_counted(self, translations):
        """The injection half of QA's untranslated text: each unit saved for
        a location QA listed, data through write_rpgmaker and plugin
        settings into js/plugins.js, saved as a checkpoint with the runtime
        manifest."""
        for identity, english in translations.items():
            if not identity.startswith("qa:"):
                continue
            file, _, pointer = identity[len("qa:") :].partition("#")
            document, node, key = self.located(file, pointer)
            if node[key] == english:
                continue
            node[key] = english
            if file.endswith("js/plugins.js"):
                path = self.game / file
                text = path.read_text(encoding="utf-8-sig")
                path.write_text(
                    text[: text.index("[")]
                    + json.dumps(document, ensure_ascii=False)
                    + text[text.rindex("]") + 1 :],
                    encoding="utf-8",
                )
                self.checkpoint("translation: write plugin text QA counted")
            else:
                staged = self.work / "staged" / file
                staged.parent.mkdir(parents=True, exist_ok=True)
                staged.write_text(json.dumps(document, ensure_ascii=False), "utf-8")
                self.operation(
                    "write_rpgmaker",
                    {
                        "source": file,
                        "translated": staged.relative_to(self.game).as_posix(),
                        "output": file,
                    },
                )

    def located(self, file, pointer):
        """A game file's document, and the object and key holding the value
        at `pointer`: in js/plugins.js, `/<plugin>/<setting>` names a plugin
        by its name, as QA's list does."""
        path = self.game / file
        text = path.read_text(encoding="utf-8-sig")
        parts = [
            part.replace("~1", "/").replace("~0", "~")
            for part in pointer.split("/")[1:]
        ]
        if file.endswith("js/plugins.js"):
            document = json.loads(text[text.index("[") : text.rindex("]") + 1])
            node = next(
                plugin for plugin in document if plugin.get("name") == parts[0]
            )["parameters"]
            parts = parts[1:]
        else:
            document = node = json.loads(text)
        for part in parts[:-1]:
            node = node[int(part)] if isinstance(node, list) else node[part]
        return document, node, int(parts[-1]) if isinstance(node, list) else parts[-1]

    def checks_only(self):
        """Follows the QA step with Text QA's review off in Options: qa
        --prepare refuses, qa --check checks the RPG Maker game's
        translations and each hit it lists is answered, the game is played
        and, once that settles, the qa phase is reported complete; returns
        the refusal, both checks and the play."""
        try:
            self.helper("qa", "--prepare")
        except SystemExit as refused:
            refusal = str(refused)
        else:
            raise SystemExit("qa --prepare ran with Text QA's review off.")
        first = self.helper("qa", "--check")
        report = json.loads((self.game / first["report"]).read_text(encoding="utf-8"))
        answers = self.work / "qa-answers.json"
        answers.write_text(
            json.dumps({hit["id"]: "The stand-in's reply." for hit in report["hits"]}),
            encoding="utf-8",
        )
        second = self.helper("qa", "--check", "--answers", str(answers))
        if second["open"]:
            raise SystemExit(f"qa --check left hits open: {second}")
        status = self.play()
        if not status["settled"]:
            raise SystemExit(f"The final check did not settle: {status['next']}")
        self.finished(next_action="Checks done; package the patch.")
        return {"refused": refusal, "first": first, "second": second, "play": status}

    def qa_applied(self):
        """Reports the qa phase complete once Text QA's apply saved its work,
        as qa's next step then says; for MV/MZ, DazedTL keeps the phase open
        until the playtest after the apply settles."""
        qa = self.helper("qa", "--status")
        if not qa["applied"]:
            raise SystemExit(f"Text QA is not applied: {qa['next']}")
        # The units the review leaves out, such as plugin text, which qa
        # --check checks; each hit is answered.
        if qa.get("outside") and qa["outside"].get("open") != 0:
            first = self.helper("qa", "--check")
            report = json.loads(
                (self.game / first["report"]).read_text(encoding="utf-8")
            )
            answers = self.work / "qa-answers.json"
            answers.write_text(
                json.dumps(
                    {hit["id"]: "The stand-in's reply." for hit in report["hits"]}
                ),
                encoding="utf-8",
            )
            if self.helper("qa", "--check", "--answers", str(answers))["open"]:
                raise SystemExit(f"qa --check left hits open: {first}")
        self.finished(next_action="Play the game again after QA's apply.")

    def final_check(self):
        """Plays the game again after QA's apply and, once the playtest
        settles, reports its problems and coverage."""
        status = self.play()
        if not status["settled"]:
            raise SystemExit(f"The final check did not settle: {status['next']}")
        problems = sum(status["problems"].values())
        self.finished(
            next_action=f"Final check settled: {problems} playtest problem(s), "
            f"{status['reached']} stops reached, {status['gaps']} coverage gap(s).",
        )
        return status

    def package(self):
        """Reports QA done, which records its evidence, and packages the
        patch, as the starting prompt's last steps do."""
        self.finished("patch")
        print("Packaged:", self.operation("package")["result"]["path"])

    def hook_probes(self, unanswered=False, staged=""):
        """Writes the hook's probes, answers them as the plugin's coverage
        self-test does at startup and checks the answers, or with
        *unanswered* finds the answers of a game that was never started;
        returns the reward line's probe and what the check says. With
        *staged*, a path in the game folder, the answers go there and are not
        checked, for the stand-in game to write as it starts
        (standin_game "copies")."""
        written = self.helper("hook-probes")
        listed = (self.game / written["probes"]).read_bytes()
        probes = [json.loads(line) for line in listed.decode("utf-8").splitlines()]
        reward = next(probe for probe in probes if probe["unit"] == "level97/reward")
        if unanswered:
            (self.game / written["results"]).unlink(missing_ok=True)
            try:
                self.helper("hook-probes", "--check")
            except SystemExit as refused:
                return {"probe": reward["text"], "refused": str(refused)}
            raise SystemExit("hook-probes --check judged no answers.")
        store = json.loads((self.game / STORE).read_text(encoding="utf-8"))
        answers = [json.dumps({"probes": sha256(listed)})]
        for probe in probes:
            shown = store["exact"].get(probe["text"])
            text = probe["text"].replace("\r", "")
            for key, english in store["patterns"].items():
                pattern = re.escape(key)
                for item in FORMAT_ITEM.findall(key):
                    pattern = pattern.replace(re.escape(item), "(.*?)")
                match = re.fullmatch(pattern, text)
                if match:
                    shown = english
                    for item, value in zip(FORMAT_ITEM.findall(key), match.groups()):
                        shown = shown.replace(item, value)
            answer = {"id": probe["id"]}
            answers.append(json.dumps({**answer, "shown": shown} if shown else answer))
        (self.game / (staged or written["results"])).write_text(
            "\n".join(answers) + "\n", encoding="utf-8"
        )
        if staged:
            return {"probe": reward["text"], "results": written["results"]}
        return {
            "probe": reward["text"],
            "check": self.helper("hook-probes", "--check"),
        }

    def help_markers(self):
        """The comment heads MPP_ChoiceEX shows as a choice's help, from its
        Choice Help Commands parameter, as the game's plugins.js sets it."""
        plugins = self.game / "js/plugins.js"
        if not plugins.is_file():
            return frozenset()
        text = plugins.read_text(encoding="utf-8-sig")
        listed = json.loads(text[text.index("[") : text.rindex("]") + 1])
        return frozenset(
            marker
            for plugin in listed
            if plugin.get("name") == "MPP_ChoiceEX" and plugin.get("status")
            for marker in json.loads(
                plugin.get("parameters", {}).get("Choice Help Commands") or "[]"
            )
        )

    def units(self, miss=None):
        """The game data's units, without the one whose ID is `miss`."""
        if self.unity:
            lines = json.loads((self.game / LINES).read_text(encoding="utf-8"))
            return [
                {
                    "id": identity,
                    "group": "dialogue",
                    "scene": "dialogue",
                    "source": text,
                    "kind": "dialogue",
                    "speaker": None,
                    # The values the game fills in keep their place.
                    "tokens": sorted(set(FORMAT_ITEM.findall(text))),
                }
                for identity, text in lines.items()
                if identity != miss
            ]
        if self.tyrano:
            return [
                {
                    "id": identity,
                    "group": path.stem,
                    "scene": path.stem,
                    "source": text,
                    "kind": "dialogue",
                    "speaker": speaker,
                }
                for identity, (path, _number, text, _tags, speaker) in (
                    self.scenario_lines().items()
                )
                if identity != miss
            ]
        rows = []
        markers = self.help_markers()
        located = self.locates()
        for path in sorted((self.game / self.data).glob("*.json")):
            document = json.loads(path.read_text(encoding="utf-8-sig"))
            for pointer, text in walk(document, markers=markers, source=self.source):
                if f"{path.stem}{pointer}" == miss:
                    continue
                # Text the game reads as code, such as a plugin command or a
                # script, is sent as its words alone.
                code = code_text.kind(document, pointer) != code_text.PLAIN
                rows.append(
                    {
                        "id": f"{path.stem}{pointer}",
                        "group": path.stem,
                        "scene": path.stem,
                        "source": code_words(text, self.source) if code else text,
                        "kind": "dialogue" if "/list/" in pointer else "ui",
                        "speaker": None,
                        **(
                            {
                                "location": {
                                    "file": f"{self.data}/{path.name}",
                                    "pointers": [pointer],
                                },
                                **({"care": "code"} if code else {}),
                            }
                            if located
                            else {}
                        ),
                    }
                )
        return rows

    def locates(self):
        """Whether its units say where each line sits in the game: as the
        helper's units format shows, unless --unlocated."""
        if self.unlocated:
            return False
        if not hasattr(self, "_locates"):
            self._locates = "location" in json.dumps(self.helper("units-format"))
        return self._locates

    def answer(self, identity, source):
        if self.unity:
            # The English keeps each value the game fills in.
            return "\n".join(
                " ".join([f"Tested line {number}.", *FORMAT_ITEM.findall(line)])
                for number, line in enumerate(source.split("\n"))
            )
        return reply(identity, source, self.target)

    def organize(self, complete=False, miss=None):
        """Organizes the game's units, leaving out the one whose ID is
        `miss`, as an extractor that misses a line players read."""
        self.report("extraction")
        source = self.work / "source-units.json"
        source.write_text(
            json.dumps({"version": 1, "units": self.units(miss)}, ensure_ascii=False),
            encoding="utf-8",
        )
        # As the orchestrator's prompt organizes, handing the requests to
        # workers.
        command = [
            "organize",
            "--input",
            f"{WORK}/source-units.json",
            *(["--hand-out", self.hand_out] if self.hand_out else []),
        ]
        if not complete:
            organized = self.helper(*command)
        else:
            # The tool's own count of the game's text, which --complete checks.
            census = self.helper("census")
            self.helper("run", "--run", census["id"], "--wait", "10")
            report = self.work / "census-uncovered.json"
            report.unlink(missing_ok=True)
            try:
                organized = self.helper(*command, "--complete")
            except SystemExit:
                # The units leave out the title and plugin text, and any line
                # missed; add what organize names, which this extractor never
                # writes back.
                if not report.is_file():
                    raise
                uncovered = json.loads(report.read_text(encoding="utf-8"))["uncovered"]
                units = self.units(miss) + [
                    {
                        "id": f"{entry['file']}#{entry['location']}#{index}",
                        "group": "Other",
                        "scene": "Other",
                        "source": text,
                        "kind": "ui",
                        "speaker": None,
                    }
                    for entry in uncovered
                    for index, text in enumerate(entry["runs"])
                ]
                source.write_text(
                    json.dumps({"version": 1, "units": units}, ensure_ascii=False),
                    encoding="utf-8",
                )
                organized = self.helper(*command, "--complete")
        self.remember(run=organized.get("run", organized)["id"])

    def translate(self, requests=None, phase=True):
        """Translates the run as an orchestrator does, reporting the
        translation phase first unless `phase` is false: asks run for the
        workers to start and works as each through the line run prints for
        it, the first `requests` requests only when given; returns the run."""
        if phase:
            self.report("translation")
        run = self.newest_run()
        left = requests
        reply = self.helper("run", "--run", run)
        if reply.get("role") != "orchestrator":
            raise SystemExit(f"run names no orchestrator: {reply.get('next')}")
        while reply.get("start") and left != 0:
            for start in reply["start"]:
                left = self.worker(start["prompt"], left)
                if left == 0:
                    break
            reply = self.helper("run", "--run", run)
        self.left = left
        return reply

    def printed(self, text, word):
        """The helper arguments of the command in *text* whose subcommand is
        *word* (printed)."""
        return printed(text, word)

    def worker(self, prompt, left):
        """Works as the worker *prompt* starts: runs its brief, then
        translates each request a reply prints and saves it with the accept
        command the reply gives, which prints the next, until a reply says
        to stop or `left` requests are saved; returns how many are left."""
        result = subprocess.run(
            [*self.command, *self.printed(prompt, "brief")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if result.returncode:
            # A worker its brief refuses, as when no request waits for it,
            # stops at once.
            return left
        reply = json.loads(result.stdout)
        guidance = reply.get("guidance") or {}
        while "request" in reply and left != 0:
            request = reply["request"]
            # A line that shows an actor's name code as the name is answered
            # with the name, as a model reading it with the glossary's
            # "actor ID" entry writes it.
            names = ACTOR_ENTRY.findall(
                {**guidance, **request["context"]}.get("glossary", "")
            )
            translations = {
                key: with_names(self.answer(key, line["text"]), line["text"], names)
                for key, line in request["lines"].items()
            }
            accept = self.printed(reply["next"], "accept")
            receipt = self.game / accept[accept.index("--input") + 1]
            receipt.parent.mkdir(parents=True, exist_ok=True)
            receipt.write_text(
                json.dumps(
                    {
                        "request_sha256": request["fingerprint"],
                        "translations": translations,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            if left is not None:
                left -= 1
            # A worker asked for no more stops after saving its last.
            reply = self.helper(
                *(part for part in accept if left != 0 or part != "--next")
            )
        return left

    def write(self, whole=False, then: str | None = "qa"):
        self.report("injection")
        saved = self.helper("results", "--run", self.newest_run())
        results = json.loads((self.game / saved["path"]).read_text(encoding="utf-8"))
        if self.unity:
            # The plugin's store: a line the game fills in is a pattern, unless
            # *whole*, as Labyrinth City Asylum's builder kept every dialogue
            # line as a whole-string key.
            sources = {unit["id"]: unit["source"] for unit in self.units()}
            store = {"exact": {}, "patterns": {}}
            for identity, english in results.get("translations", results).items():
                source = sources.get(identity)
                if source is None:
                    continue
                # The skill's step before the residual check: Japanese marks
                # in the English go to ASCII, as the export keeps them for
                # RPG Maker's fonts.
                english = english.translate(ASCII_MARKS)
                if FORMAT_ITEM.search(source) and not whole:
                    store["patterns"][source.replace("\r", "")] = english
                else:
                    store["exact"][source] = english
            (self.game / STORE).write_text(
                json.dumps(store, ensure_ascii=False), encoding="utf-8"
            )
            self.checkpoint()
            self.reported(then)
            return
        if self.tyrano:
            # Len's injector writes each line's text back before its tags.
            files: dict[Path, list[str]] = {}
            translations = results.get("translations", results)
            for identity, (
                path,
                number,
                _text,
                tags,
                _speaker,
            ) in self.scenario_lines().items():
                lines = files.setdefault(
                    path, path.read_text(encoding="utf-8").split("\n")
                )
                if identity in translations:
                    lines[number] = translations[identity] + tags
            for path, lines in files.items():
                path.write_text("\n".join(lines), encoding="utf-8")
            self.checkpoint()
            self.reported(then)
            return
        by_file: dict[str, dict[str, str]] = {}
        for identity, value in results.get("translations", results).items():
            # What organize --complete added from the census, such as the
            # title, this extractor never writes back.
            if "#" in identity:
                continue
            name, _, pointer = identity.partition("/")
            by_file.setdefault(name, {})["/" + pointer] = value
        staged = self.work / "staged" / self.data
        staged.mkdir(parents=True, exist_ok=True)
        markers = self.help_markers()
        for name, pointers in sorted(by_file.items()):
            game_file = self.game / self.data / f"{name}.json"
            document = json.loads(game_file.read_text(encoding="utf-8-sig"))
            before = list(kept(document, markers=markers))
            for pointer, value in pointers.items():
                if code_text.kind(document, pointer) != code_text.PLAIN:
                    value = self.in_code(document, pointer, value)
                set_pointer(document, pointer, value)
            (staged / f"{name}.json").write_text(
                json.dumps(document, ensure_ascii=False), encoding="utf-8"
            )
            self.operation(
                "write_rpgmaker",
                {
                    "source": f"{self.data}/{name}.json",
                    "translated": f"{WORK}/staged/{self.data}/{name}.json",
                    "output": f"{self.data}/{name}.json",
                },
            )
            # The labels and markers the game finds by their Japanese stay; a
            # write may add or remove commands, so they compare in order.
            after = list(
                kept(
                    json.loads(game_file.read_text(encoding="utf-8-sig")),
                    markers=markers,
                )
            )
            if [value for _, value in after] != [value for _, value in before]:
                raise SystemExit(
                    f"write_rpgmaker changed kept text in {name}: "
                    + json.dumps({"before": before, "after": after}, ensure_ascii=False)
                )
        self.write_counted(results.get("translations", results))
        self.reported(then)

    def in_code(self, document, pointer, english):
        """The value at *pointer*, which the game reads as code, with only
        its words translated as *english*: their place in the value the game
        shipped, kept in its command's _original once written, the words of
        a plugin command that splits them at spaces joined with _."""
        from util.hand_edits import value_at

        value = value_at(document, pointer)
        command = value_at(document, pointer.rsplit("/parameters/", 1)[0])
        original = command.get("_original") if isinstance(command, dict) else None
        how = code_text.kind(document, pointer)
        if how == code_text.WORDS:
            english = english.replace(" ", "_")
        if isinstance(original, str) and command.get("code") != 122:
            # A script's _original holds the rows after it too (655).
            value = "\n".join(original.split("\n")[: value.count("\n") + 1])
        words = code_words(value, self.source)
        if words != value and value.count(words) == 1:
            return value.replace(words, english)
        if command.get("code") == 122:
            # A script's one string, already translated.
            quote = value.strip()[:1]
            return f"{quote}{english}{quote}"
        return english

    def reported(self, then):
        """What write reports once the game holds the translation: the qa
        phase it goes on to, as the old prompt's session did, or with no
        *then* the injection phase complete, as its phase's worker does."""
        if then:
            self.report(then)
        else:
            self.report("injection", done=True)

    def orchestrate(self, until=(), requests=None, knobs=(), interrupt=None):
        """Plays the session the starting prompt is pasted into, its
        orchestrator: runs orchestrate and starts each worker it names as a
        process of its own, which reads nothing but its line, its brief and
        the helper; coordinates translation through run and the thorough
        investigation through its brief, and releases a phase a worker it
        never started holds. It stops before a phase in *until*, at Text
        QA's review, which the scenario coordinates, at what the user must
        answer, once the first *requests* requests are saved, once the worker
        of the *interrupt* phase stopped without its end report, or when the
        translation is delivered. Returns orchestrate's last reply with the
        phases it named in order and what each worker said."""
        named, said, released = [], {}, set()
        self.left = requests
        while True:
            reply = self.helper("orchestrate")
            phase = reply.get("phase")
            named.append(phase)
            done = {"reply": reply, "phases": named, "said": said}
            if (
                phase is None
                or phase in until
                or phase == "review"
                or "blocked" in reply
                or "ended twice" in reply["next"]
                or "stopped" in reply
            ):
                return done
            if reply.get("holder"):
                # A worker this session never started holds it.
                if phase in released:
                    raise SystemExit(f"{phase} is held again: {reply['next']}")
                self.helper("release", "--phase", phase)
                released.add(phase)
                continue
            for start in reply.get("start", []):
                line = self.run_worker(
                    start["prompt"], knobs, interrupt == start["phase"]
                )
                said.setdefault(start["phase"], []).append(line)
                if line is None:
                    return done | {"interrupted": start["phase"]}
            if phase == "translation":
                run = self.helper("run", "--run", reply["run_id"])
                if run.get("mode") != "agent":
                    # The user's API connection translates; the orchestrator
                    # would wait for the run, where the scenario takes over.
                    return done | {"run": run}
                self.translate(self.left, phase=False)
                if self.left == 0:
                    return done
            elif phase == "investigation" and not reply.get("start"):
                # With Thorough investigation on, the orchestrator's own.
                if "brief --phase investigation" not in reply["next"]:
                    raise SystemExit(f"No investigation to coordinate: {reply['next']}")
                self.helper("brief", "--phase", "investigation")
                self.investigate_text()
                self.report("extraction")
                self.helper("finish", "--phase", "investigation")
                said.setdefault("investigation", []).append("coordinated itself")

    def run_worker(self, line, knobs, interrupt):
        """Starts the worker *line* names as a process of its own; returns
        the line it ends with, or None for one that stopped without its end
        report."""
        result = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                __file__,
                "worker",
                "--helper-json",
                json.dumps(self.command),
                "--game",
                str(self.game),
                "--line",
                line,
                *knobs,
                *(["--interrupt"] if interrupt else []),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if result.returncode:
            raise SystemExit(f"A worker failed: {result.stderr.strip()}")
        said = json.loads(result.stdout.strip().splitlines()[-1])
        return said.get("line")

    def do_phase(self, line, complete=False, miss=None, whole=False, interrupt=False):
        """Works as the phase worker *line* starts, from its brief and the
        helper alone: does its phase and ends with its end report and one
        line, or with *interrupt* stops before its end report, as a session
        closed midway. Returns that line, or None."""
        reply = self.helper(*self.printed(line, "brief"))
        phase, name = reply["phase"], reply["worker"]
        # Kept for a scenario to check what the brief told the worker.
        (self.work / f"brief-{phase}.txt").write_text(reply["brief"], encoding="utf-8")
        # A worker organizes only as its brief's organize command says.
        self.hand_out = briefed(reply["brief"])
        if f"--worker {name}" not in reply["next"] or not reply["brief"]:
            raise SystemExit(f"The brief of {phase} names no end: {reply['next']}")
        if phase == "preparation":
            self.prepare_game()
            self.report("preparation", done=True)
            said = "Prepared the game, recorded its original and set up Git."
        elif phase == "investigation":
            self.report("extraction")
            self.investigate_text()
            said = "Saved the investigation's glossary entries."
        elif phase == "extraction":
            self.organize(complete, miss)
            self.report("extraction", done=True)
            said = "Extracted the text and organized it into a run."
        elif phase == "images":
            # The images, the movies or both, as the brief's steps say.
            counts = {}
            if "images --scan" in reply["brief"]:
                # Scanned again, as after an update, it investigates only the
                # images no investigation looked at yet.
                self.helper("images", "--scan")
                if self.helper("images", "--status")["counts"].get("notExamined"):
                    self.investigate()
                counts = self.helper("images", "--status")["counts"]
            if "movies --status" in reply["brief"]:
                self.movies()
                counts["movies"] = self.helper("movies", "--status")["counts"]
            said = json.dumps(counts)
        elif phase == "injection":
            self.write(whole, then=None)
            said = "Wrote the translation into the game."
        elif phase == "checks":
            said = self.check_phase(interrupt)
            if said is None:
                return None
        else:
            self.package()
            feedback(self.command, self.game)
            self.finished(next_action="Delivered.", patch="complete")
            said = "Packaged the patch and gave tool feedback."
        self.helper("finish", "--phase", phase, "--worker", name)
        return said

    def check_phase(self, interrupt=False):
        """The checks phase as its worker does it, by where Text QA stands:
        before QA's findings are in, play the game, prepare QA and extract
        and organize the text it counts as untranslated, leaving the review
        to the orchestrator; once they are in, or with the review off, the
        final check. Returns what it did as a line, or None once stopped by
        *interrupt* after reporting QA complete, before the final check."""
        qa = self.helper("qa", "--status")
        if qa["focus"] == "checks":
            return json.dumps(self.checks_only(), ensure_ascii=False)
        if not qa["applied"]:
            played = self.play()
            prepared = self.helper("qa", "--prepare")
            if prepared.get("untranslated"):
                listed = self.untranslated_units()
                return json.dumps(
                    {"played": played["next"], "organized": listed},
                    ensure_ascii=False,
                )
            return json.dumps({"played": played["next"], "qa": prepared["next"]})
        self.qa_applied()
        if interrupt:
            return None
        return json.dumps(self.final_check()["next"])


def briefed(brief):
    """The hand-out the organize command a phase's *brief* prints carries,
    or None when it prints none with one."""
    found = re.search(r"organize --input [^`,]*?--hand-out ([\w.-]+)", brief)
    return found.group(1) if found else None


def edit_images(game, request_path, errors=()):
    """Answers the image editing task whose request is at `request_path`, as
    an assistant does: paints the lettering's corner of each image's working
    copy, red, or blue for an image with revision notes, inside the recipe's
    text region; saves each recipe and a report that reviews every edit,
    giving the images whose IDs are in `errors` an error instead. Returns
    the report's rows."""
    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    renderer = game / RENDERER
    renderer.parent.mkdir(parents=True, exist_ok=True)
    renderer.write_bytes(b"# The scripted assistant's renderer\n")
    path = game / RESOURCES / "manifest.json"
    manifest = (
        json.loads(path.read_text(encoding="utf-8"))
        if path.is_file()
        else {"version": 1, "recipes": {}}
    )
    rows = []
    for asset in request["assets"]:
        if asset["id"] in errors:
            rows.append(
                {
                    "id": asset["id"],
                    "sourceHash": asset["sourceHash"],
                    "candidateHash": None,
                    "status": "error",
                    "reason": "The scripted assistant could not read it.",
                }
            )
            continue
        editable = game / asset["editable"]
        image = Image.open(editable)
        image.load()
        image.paste(
            (10, 10, 200) if asset.get("revisionNotes") else (200, 10, 10),
            (0, 0, 16, 16),
        )
        image.save(editable, format="PNG")
        candidate = sha256(editable.read_bytes())
        manifest["recipes"][asset["id"]] = {
            "output": candidate,
            "command": ["{python}", RENDERER, asset["id"], "{output}"],
            "inputs": {
                RENDERER: sha256(renderer.read_bytes()),
                asset["frozen"]: asset["frozenHash"],
            },
            "check": {"text": [[0, 0, 16, 16]]},
        }
        rows.append(
            {
                "id": asset["id"],
                "sourceHash": asset["sourceHash"],
                "candidateHash": candidate,
                "status": "edited",
                "reason": "Revised as asked." if asset.get("revisionNotes") else "",
                "review": {
                    "version": 1,
                    "visual": True,
                    "alpha": True,
                    "protectedPixels": True,
                    "layout": True,
                    "evidence": "Compared original and candidate at native size.",
                },
            }
        )
    path.write_text(json.dumps(manifest), encoding="utf-8")
    Path(request["report"]).write_text(
        json.dumps(
            {
                "version": 1,
                "kind": "editing",
                "projectId": request["projectId"],
                "requestId": request["id"],
                "inventoryRevision": request["inventoryRevision"],
                "complete": True,
                "assets": rows,
            }
        ),
        encoding="utf-8",
    )
    return rows


# A glossary entry naming an actor by ID, such as "ミカ (Mika) - Female,
# actor ID 1", whose English name a request shows in place of the code.
ACTOR_ENTRY = re.compile(r"\(([^)\n]+)\)[^\n]*actor ID \d+")


def with_names(text, shown, names):
    """`text`, answering `shown` row by row, keeping each of `names` its row
    shows."""
    return "\n".join(
        row + "".join(" " + name for name in names if name in source)
        for row, source in zip(text.split("\n"), shown.split("\n"), strict=True)
    )


def kept_parameters(node, markers):
    """The parameters of a command a structural extractor keeps: a choice
    branch's label (402), which mirrors its choice while the engine branches
    on the index, and a choice help comment's head (108), the marker
    MPP_ChoiceEX finds the help by."""
    code, parameters = node.get("code"), node.get("parameters")
    if code == 402:
        return {1}
    if code == 108 and parameters and parameters[0] in markers:
        return {0}
    return set()


def is_source(text, language):
    """Whether `text` is text of the game's source language: Japanese kana,
    kanji or punctuation, or for English Latin letters in anything but an
    identifier."""
    if language == "English":
        return bool(LATIN.search(text)) and not IDENTIFIER.fullmatch(text)
    return bool(JAPANESE.search(text) or MARKS.search(text))


def walk(node, pointer="", markers=frozenset(), source="Japanese"):
    """Every string of the source language, leaving out the kept parameters and move routes
    (205, their steps repeated in 505, and an event page's own), whose
    scripts players never read."""
    if isinstance(node, dict):
        if node.get("code") in {205, 505}:
            return
        indexes = kept_parameters(node, markers)
        for key, value in node.items():
            if key in {"_original", "moveRoute"}:
                continue
            if key == "parameters" and indexes:
                for index, item in enumerate(value):
                    if index not in indexes:
                        yield from walk(
                            item, f"{pointer}/{key}/{index}", markers, source
                        )
            else:
                yield from walk(value, f"{pointer}/{key}", markers, source)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from walk(value, f"{pointer}/{index}", markers, source)
    elif isinstance(node, str) and is_source(node, source):
        yield pointer, node


def code_words(text, language):
    """The words of a value the game reads as code that its extractor
    sends: from its first Japanese character to its last, as Len's
    extractors cut a plugin command's or a script's text; an English game's
    whole value."""
    found = [match.span() for match in SOURCE_RUN.finditer(text)]
    if language == "English" or not found:
        return text
    return text[found[0][0] : found[-1][1]]


def kept(node, pointer="", markers=frozenset()):
    """Each kept parameter, by pointer."""
    if isinstance(node, dict):
        for index in kept_parameters(node, markers):
            yield f"{pointer}/parameters/{index}", node["parameters"][index]
        children = ((key, value) for key, value in node.items() if key != "_original")
    elif isinstance(node, list):
        children = enumerate(node)
    else:
        return
    for key, value in children:
        yield from kept(value, f"{pointer}/{key}", markers)


def set_pointer(document, pointer, value):
    parts = pointer.split("/")[1:]
    node = document
    for part in parts[:-1]:
        node = node[int(part)] if isinstance(node, list) else node[part]
    if isinstance(node, list):
        node[int(parts[-1])] = value
    else:
        node[parts[-1]] = value


def reply(identity, source, target="English"):
    """Readable text in the target language that keeps the line count and
    each line's control codes and numbered placeholders, such as a system
    term's %1, in order, as DazedTL requires, unique to the line."""
    from util.runtime_text import _format_placeholders, split_protected_codes

    return "\n".join(
        (f"テスト行{mark}。" if target == "Japanese" else f"Tested line {mark}.")
        + "".join(" " + code for code in split_protected_codes(line)[1::2])
        + "".join(" " + kept for kept in _format_placeholders(line).elements())
        for line, mark in (
            (line, hashlib.sha256(f"{identity}:{number}".encode()).hexdigest()[:6])
            for number, line in enumerate(source.split("\n"))
        )
    )


def printed(text: str, word: str) -> list[str]:
    """The helper arguments of the first command in backticks in *text*
    whose subcommand is *word*, after the project the helper command names.
    A fenced block, such as the PowerShell note a line opens with on
    Windows, holds no such command and goes first, since its fences'
    backticks would pair the others wrongly."""
    text = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    for command in re.findall(r"`([^`]+)`", text):
        try:
            parts = shlex.split(command)
        except ValueError:
            # Not a command, such as Windows' shell note's code block.
            continue
        if "--project" in parts:
            parts = parts[parts.index("--project") + 2 :]
            if parts and parts[0] == word:
                return parts
    raise SystemExit(f"No {word} command in: {text}")


def movie_task(command: list[str], game: Path, text: str) -> None:
    """Follows the movie task a user copied in Movies, of a Guided
    project too, with nothing but its text *text*: the movies and the
    request it names, the helper's --stills, the report where it says
    and --status, leaving the choice of movies and Apply to the user.
    Prints what it did."""
    report = re.search(r"Save the report as JSON at (\S+) in the game folder", text)
    identity = re.search(r'"requestId": "(\w+)"', text)
    movies = re.findall(
        r"^- (.+) \(\d+:\d\d[\d.]*\)$",
        text.partition("Movies:\n")[2].partition("\n\n")[0],
        re.MULTILINE,
    )
    if not report or not identity or not movies:
        raise SystemExit("The movie task names no report, request or movies.")
    listed = {"id": identity.group(1), "movies": movies}
    if "# Movie subtitles: investigation" in text:
        shown, stills = investigate_movies(command, game, text, listed, report.group(1))
        print("Stills:", json.dumps(stills))
        print("Shown:", shown)
    else:
        subtitle_movies(command, game, listed, report.group(1))
        print("Subtitled:", ", ".join(movies))


def investigate_movies(command, game, text, listed, report):
    """Answers the investigation task *text* for the movies *listed*:
    saves every movie's stills, reports each whose name starts with op
    as holding words and the rest none, shown by the game where the task
    asks it to check the game's plugins and none plays movies its own
    way, else drawn in. Returns how they show and each movie's stills."""
    if "--stills <movie>" not in text:
        raise SystemExit("The investigation task names no stills.")
    stills = {}
    for movie in listed["movies"]:
        saved = helper(command, "movies", "--stills", movie)
        folder = game / saved["folder"]
        if not saved["stills"] or not all(
            (folder / name).is_file() for name in saved["stills"]
        ):
            raise SystemExit(f"movies --stills {movie}: {json.dumps(saved)}")
        stills[movie] = len(saved["stills"])
    own_player = re.compile(r"_?playVideo|Video\.play|command261")
    plugins = [
        path
        for path in game.glob("js/plugins/*.js")
        if not path.name.startswith("DazedTL_")
    ]
    shown = (
        "game"
        if 'report shown "game"' in text
        and not any(
            own_player.search(path.read_text(encoding="utf-8")) for path in plugins
        )
        and (not any(game.glob("*.xp3")) or kirikiri_layer_movies(game))
        else "drawn"
    )
    answer = {
        "requestId": listed["id"],
        "method": {
            "shown": shown,
            "reason": "No plugin replaces the engine's movie player."
            if shown == "game"
            else "The task says this engine's movies are drawn into.",
        },
        "movies": {
            movie: {"words": "both", "reason": "A printed title over a song."}
            if Path(movie).name.startswith("op")
            else {"words": "none", "reason": "A logo without words."}
            for movie in listed["movies"]
        },
        "complete": True,
    }
    (game / report).write_text(json.dumps(answer), encoding="utf-8")
    status = helper(command, "movies", "--status")
    if status["problems"] or status["shown"] != shown:
        raise SystemExit("movies --status: " + json.dumps(status)[:2000])
    return shown, stills


def kirikiri_layer_movies(game: Path) -> bool:
    """Whether the KiriKiri game at *game* plays its movies on a layer, as
    the investigation task says to check: its scenarios, unpacked from
    data.xp3 with Len's XP3 tool into a folder outside the game, hold a
    [video] tag with mode=layer and none with another mode."""
    from util.system import python_command

    with tempfile.TemporaryDirectory() as folder:
        subprocess.run(
            python_command(XP3_TOOLS / "unpack_xp3.py", game / "data.xp3", folder),
            capture_output=True,
            check=True,
        )
        tags = [
            tag
            for path in Path(folder).rglob("*.ks")
            for tag in re.findall(
                r"\[video\b[^\]]*\]", path.read_text(encoding="utf-8")
            )
        ]
    return bool(tags) and all("mode=layer" in tag for tag in tags)


def subtitle_movies(command, game, listed, report):
    """Answers the subtitle task for the movies *listed* with
    OPENING_LINES, after which the movie steps come to apply."""
    answer = {
        "requestId": listed["id"],
        "movies": {movie: {"lines": OPENING_LINES} for movie in listed["movies"]},
        "complete": True,
    }
    (game / report).write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
    status = helper(command, "movies", "--status")
    if status["problems"] or status["next"] != "apply":
        raise SystemExit("movies --status: " + json.dumps(status)[:2000])


def task_worker(command: list[str], copied: str) -> dict:
    """Starts the worker a copied Guided task's lines name, as the session
    they are pasted into does, and works as it: runs the one line its
    orchestrator gives it and returns the task's text it printed, `brief`,
    and the helper arguments that finish the task, `finish`, from what that
    reply says next."""
    reply = helper(command, *printed(copied, "task"))
    if reply.get("role") != "worker" or not reply.get("brief"):
        raise SystemExit(f"The task's worker got no text: {reply}")
    finish = printed(reply["next"], "task")
    if "--finish" not in finish:
        raise SystemExit(f"The task's text names no end: {reply['next']}")
    return {"brief": reply["brief"], "finish": finish}


def handed_lines(
    command: list[str], copied: str, drop: list[str], decline: list[str]
) -> dict:
    """Works as the worker of the lines handed over on Lines whose copied
    task is *copied*: translates every line each reply hands it, saving
    those in *drop* without their codes first, declines those in
    *decline*, and finishes the task once no line waits. Returns each reply
    it got, in order."""
    worker = task_worker(command, copied)
    name = worker["finish"][worker["finish"].index("--worker") + 1]
    replies = [helper(command, "lines", "--worker", name)]
    dropped = set()
    with tempfile.TemporaryDirectory() as folder:
        receipt = Path(folder) / "lines.json"
        for _round in range(20):
            last = replies[-1]
            if not last.get("requests"):
                break
            sources = {
                identity: line["text"]
                for request in last["requests"]
                for identity, line in request["lines"].items()
            }
            for identity in decline:
                if identity in sources:
                    replies.append(
                        helper(
                            command,
                            "lines",
                            "--worker",
                            name,
                            "--decline",
                            identity,
                            "--reason",
                            "Declined by the scenario's assistant.",
                        )
                    )
                    sources.pop(identity)
            translations = {}
            for identity, text in sources.items():
                english = reply(identity, text)
                if identity in drop and identity not in dropped:
                    dropped.add(identity)
                    english = re.sub(r"\s*\\[^\s]*", "", english)
                translations[identity] = english
            if not translations:
                replies.append(helper(command, "lines", "--worker", name))
                continue
            receipt.write_text(json.dumps(translations, ensure_ascii=False), "utf-8")
            replies.append(
                helper(command, "lines", "--worker", name, "--save", str(receipt))
            )
    replies.append(helper(command, *worker["finish"]))
    return {"worker": name, "brief": worker["brief"], "replies": replies}


def helper(command: list[str], *args: str) -> dict:
    """The project helper's reply to *args*."""
    result = subprocess.run(
        [*command, *args], capture_output=True, text=True, encoding="utf-8", check=False
    )
    if result.returncode:
        raise SystemExit(f"helper {' '.join(args)} failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def feedback(command: list[str], game: Path) -> str:
    """Gives tool feedback as a translation's last step: follows what the
    helper's feedback prints, its home folder first refused, and returns
    the feedback DazedTL saved. A Guided project's helper takes it too, so it
    needs no Assistant, whose work folder is Assistant-led's."""
    shown = helper(command, "feedback")
    draft = re.search(
        r"Write the feedback in UTF-8 to `([^`]+)`", shown["instructions"]
    )
    if not draft:
        raise SystemExit("The feedback instruction names no draft file.")
    path = game / draft.group(1)
    text = (
        "**How it went:** Every line translated, written and packaged; the playtest"
        " could not play the fixture game.\n"
        "**Problems:**\n- qa (RPG Maker MZ): the playtest named no reason it could"
        " not start the game; naming the missing engine scripts would have helped.\n"
        "**Missing engine support:** None\n**Ideas:**\n- None"
    )
    path.write_text(f"{text}\nSee {Path.home()}/notes.", encoding="utf-8")
    refused = subprocess.run(
        [*command, "feedback", "--input", draft.group(1)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if not refused.returncode or "home folder" not in refused.stderr:
        raise SystemExit("The feedback with the home folder was saved.")
    path.write_text(text, encoding="utf-8")
    helper(command, "feedback", "--input", draft.group(1))
    saved = helper(command, "feedback")["saved"]
    if saved != text or path.exists():
        raise SystemExit("The feedback was not saved as written.")
    return saved


def main() -> None:
    parser = argparse.ArgumentParser(description=str(__doc__).split("\n", 1)[0])
    parser.add_argument(
        "step",
        choices=[
            "setup",
            "organize",
            "translate",
            "write",
            "images",
            "archived-images",
            "kirikiri-images",
            "tyrano-images",
            "movies",
            "edit-images",
            "checkpoint",
            "play",
            "widths",
            "untranslated",
            "check",
            "checks-only",
            "qa-applied",
            "final-check",
            "package",
            "hook-probes",
            "feedback",
            "orchestrate",
            "worker",
            "task-worker",
            "movie-task",
            "lines",
        ],
    )
    parser.add_argument("--helper-json")
    parser.add_argument("--game", type=Path, required=True)
    parser.add_argument("--requests", type=int)
    parser.add_argument("--complete", action="store_true")
    parser.add_argument("--miss")
    parser.add_argument(
        "--unlocated",
        action="store_true",
        help="organize units without their locations, as an older extractor",
    )
    parser.add_argument("--request", type=Path)
    parser.add_argument(
        "--task", type=Path, help="movie-task: the copied task's text, as a file"
    )
    parser.add_argument("--error", action="append", default=[])
    parser.add_argument(
        "--whole-keys",
        action="store_true",
        help="write: keep every line the game fills in as a whole-string key",
    )
    parser.add_argument(
        "--unanswered",
        action="store_true",
        help="hook-probes: check before the game answered",
    )
    parser.add_argument(
        "--staged",
        default="",
        help="hook-probes: write the answers to this path in the game folder, for the game to write as it starts, and check nothing",
    )
    parser.add_argument(
        "--until",
        action="append",
        default=[],
        metavar="PHASE",
        help="orchestrate: stop before orchestrate names this phase",
    )
    parser.add_argument(
        "--interrupt",
        nargs="?",
        const="checks",
        help="orchestrate: stop the worker of this phase before its end report,"
        " and the orchestrator with it; worker: stop before the end report",
    )
    parser.add_argument("--line", help="worker: the one line its orchestrator gave it")
    parser.add_argument(
        "--drop", action="append", default=[], help="lines: a line saved without codes"
    )
    args = parser.parse_args()
    if args.step == "edit-images":
        # A Guided task's editing request, which needs no project helper.
        if not args.request:
            parser.error("edit-images needs --request")
        for row in edit_images(args.game, args.request, args.error):
            print(f"{row['id']}: {row['status']}")
        return
    if not args.helper_json:
        parser.error(f"{args.step} needs --helper-json")
    if args.step == "feedback":
        print(feedback(json.loads(args.helper_json), args.game))
        return
    if args.step == "lines":
        if not args.line:
            parser.error("lines needs --line, the copied lines")
        print(
            json.dumps(
                handed_lines(
                    json.loads(args.helper_json), args.line, args.drop, args.error
                ),
                ensure_ascii=False,
            )
        )
        return
    if args.step == "task-worker":
        # A copied Guided task's worker, given the lines its Copy handed out.
        if not args.line:
            parser.error("task-worker needs --line, the copied lines")
        worker = task_worker(json.loads(args.helper_json), args.line)
        print(json.dumps(worker, ensure_ascii=False))
        return
    if args.step == "movie-task":
        # A movie task the user copied in Movies, of a Guided project too.
        if not args.task:
            parser.error("movie-task needs --task, the copied task's text")
        movie_task(
            json.loads(args.helper_json),
            args.game,
            args.task.read_text(encoding="utf-8"),
        )
        return
    assistant = Assistant(json.loads(args.helper_json), args.game)
    assistant.unlocated = args.unlocated
    knobs = [
        *(["--complete"] if args.complete else []),
        *(["--miss", args.miss] if args.miss else []),
        *(["--unlocated"] if args.unlocated else []),
        *(["--whole-keys"] if args.whole_keys else []),
    ]
    if args.step == "orchestrate":
        done = assistant.orchestrate(args.until, args.requests, knobs, args.interrupt)
        print(json.dumps(done, ensure_ascii=False))
    elif args.step == "worker":
        if not args.line:
            parser.error("worker needs --line")
        said = assistant.do_phase(
            args.line, args.complete, args.miss, args.whole_keys, bool(args.interrupt)
        )
        # The worker's last line, which its orchestrator reads.
        print(json.dumps({"line": said}, ensure_ascii=False))
    elif args.step == "translate":
        print(json.dumps(assistant.translate(args.requests), ensure_ascii=False))
    elif args.step == "organize":
        assistant.organize(args.complete, args.miss)
    elif args.step == "write":
        assistant.write(args.whole_keys)
    elif args.step == "package":
        assistant.package()
    elif args.step == "hook-probes":
        result = assistant.hook_probes(args.unanswered, args.staged)
        print(json.dumps(result, ensure_ascii=False))
    elif args.step in {
        "play",
        "widths",
        "untranslated",
        "check",
        "checks-only",
        "final-check",
    }:
        result = getattr(assistant, args.step.replace("-", "_"))()
        print(json.dumps(result, ensure_ascii=False))
    else:
        getattr(assistant, args.step.replace("-", "_"))()


if __name__ == "__main__":
    main()
