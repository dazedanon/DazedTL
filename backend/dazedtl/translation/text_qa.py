"""Text QA steps the assistant runs through the project helper, and the
Text QA task in the app.

The engine reviews and makes findings; the app applies them as a reviewed
text batch through the Guided publication flow, which, as every write to
the game does, is its own checkpoint that Checkpoints can undo. Open
questions wait for the user's choice, and an applied correction can be
undone, and applied again, one at a time.
No step writes game files itself, and pushing or publishing stays the user's.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from dazedtl import system
from dazedtl.storage import write_json

from . import units_qa
from .files import read_json
from .project import CHECKS, WORK
from .result_checks import CHECK_FILE, CHECK_STEP

if TYPE_CHECKING:
    from .guided import Guided

# `checkpoint` does nothing, now that each apply is its own checkpoint; an
# assistant started before then still runs it.
STEPS = (
    "status",
    "report",
    "prepare",
    "apply",
    "checkpoint",
    "undo",
    "reapply",
    "choose",
)
# What an Assistant-led assistant does about labels QA can't correct. A
# capture taken again keeps the review only until the corrections change the
# game's text, so it comes before qa --apply.
LABELS_STEP = (
    "labels lists text the game squeezes or cuts off on QA's captures of its "
    "screens that QA holds no line of, such as a plugin's menu command. Before "
    "qa --apply, shorten each where its plugin file, js/plugins.js or a file in "
    "js/plugins, holds it, keeping its meaning; save a checkpoint with that file "
    "in the runtime manifest, then run qa --prepare, which keeps QA's review and "
    "captures the screens again. Keep a label only when no shorter English keeps "
    "its meaning or no plugin file holds it, and note why in status.md."
)
# Where an Assistant-led assistant finds the never-translated text it
# translates (untranslated), and what it does about it. Guided's user
# translates what Text QA's report lists through Event text or Plugin files.
UNTRANSLATED_FILE = WORK + "/work/qa-untranslated.json"
UNTRANSLATED_STEP = (
    "untranslated counts text players can reach that the census counts and "
    "the game still holds untranslated, so QA could not review it; "
    f"{UNTRANSLATED_FILE} lists each by file and JSON pointer, which in "
    "js/plugins.js starts with the plugin's name and reads its settings as "
    "the JSON they hold. Before qa "
    "--apply or reporting the qa phase, translate it through your extraction "
    "and injection steps: extract it as units, organize, translate, and write "
    "it into the game with each file in the runtime manifest. If you played "
    "the game, run playtest --run --wait 20 again, so QA takes the new "
    "report's findings; then run qa --prepare, which reads the game again. "
    "Text the census sets aside and lines you declined are not counted."
)
# What the assistant reviewing a task hears of a capture of the game's
# screens that failed, as the Text QA page's report says it.
CAPTURE_SKIPPED = (
    "Not captured: the game's screens. {why}. QA reviews the text without them."
)
# What an Assistant-led assistant does when the project's Options turn Text
# QA's review off: the mechanical checks alone, and no review task.
REVIEW_OFF = (
    "Text QA's review is off in this project's Options, so it prepares no "
    "review task and qa --prepare refuses. " + CHECK_STEP
)
# What an Assistant-led assistant does once Text QA's findings on a game it
# reads by its units are saved as correction receipts (units_qa).
UNITS_APPLIED = (
    "Text QA's findings are saved as correction receipts of your "
    "translation; get the run's results again with results --run and write "
    "them into the game with your injector and a checkpoint, then report the "
    "qa phase complete."
)
# What an Assistant-led assistant does about the corrections of such a task
# the last apply left out, since the receipt check refuses them
# (units_qa.correct).
LEFT_OUT_STEP = (
    "Text QA left the corrections listed under left_out as they were, each "
    "with the line the receipt check refused and why; the others are saved. "
    "Read each such "
    "line in its scene: if its translation still needs the fix, correct it "
    "with a receipt of your own that accept takes, before you get the run's "
    "results again."
)
# What an assistant does about the corrections an apply left out of a game
# whose files Text QA writes: each is of a line the user edited by hand
# (compatibility/text `prepare_publication`).
HAND_EDITED_STEP = (
    "Text QA left the corrections listed under left_out as they were, each "
    "with why: the user edited those lines by hand on Lines, and a line they "
    "edited keeps their text. Leave those lines as they are."
)


# What an assistant does about the translated images that draw a line Text
# QA corrected, in its old wording (images/service `pictures_drawing`).
PICTURES_STEP = (
    "pictures lists translated images whose editing report says they draw "
    "text Text QA has since corrected, in the old wording: have each rendered "
    "again with the correction through Images, by its steps in Assistant-led "
    "or by telling the user in Guided steps, its report listing the new texts."
)


# What an Assistant-led assistant does about the units its run translated
# that Text QA's review of an RPG Maker game leaves out (outside).
OUTSIDE_STEP = (
    "outside counts the units your run translated that Text QA's review "
    "leaves out and names the files that hold them: it reads only text "
    "written into the game's data files with its source kept, only what the "
    "project's Options choose and none of what DazedTL keeps itself, such as "
    "the game's title, so text a plugin reads from files of its own lies "
    "outside it. Check them before reporting the qa phase complete; here qa "
    "--check checks only those. " + CHECK_STEP
)


def beyond_review(
    rows: list[dict[str, Any]],
    inside: set[str],
    where: dict[str, set[str]],
    language: str,
) -> dict[str, list[str]]:
    """The units of export *rows* (results `exported_translations`) that
    Text QA's review of an RPG Maker game leaves out, by unit ID: those
    holding a run of source text, as the census compares text, that no line
    of its inventory holds (*inside*, those lines' runs). Each with the
    files the census finds those runs in (*where*, by run), none for text
    the census never saw. Lines DazedTL writes itself (organize `unsent`)
    count as none."""
    from .census import runs

    found = {}
    for row in rows:
        if row.get("converted"):
            continue
        missing = [run for run in runs(row["source"], language) if run not in inside]
        if missing:
            found[row["source_id"]] = sorted(
                {file for run in missing for file in where.get(run, ())}
            )
    return found


def untranslated(
    sources: list[dict[str, Any]],
    counted: dict[tuple[str, str], set[str]],
    declined: Callable[[], list[str]],
    data: str,
    language: str,
) -> list[dict[str, str]]:
    """The never-translated texts of a QA task's preflight *sources*
    (rpgmaker_qa_preflight.read_sources) an Assistant-led assistant
    translates: those players may see that hold a run the census counts in
    their file and are no part of a line the assistant declined, by their
    path in the game, whose data folder is *data*.

    *counted* is the census's runs no rule sets aside (census.in_scope), and
    *declined* gives the source text of the lines the assistant declined,
    read only once a text counts. A census file
    is the source's own: the plugin list for a plugin's settings, and the
    data file of the same name for the rest, whatever its format, as a VX
    Ace game's census reads Data's rvdata2 files that QA reads as JSON.
    Everything else stays reported only, so translating these always ends
    the step."""
    from util.rpgmaker_qa_preflight import TEXT_LIMIT, may_show

    from .census import runs

    plugins: set[str] = set()
    files: dict[str, set[str]] = {}
    for (kind, file), found in counted.items():
        path = PurePosixPath(file)
        if kind.endswith(":plugins"):
            plugins |= found
        elif path.parent.name.casefold() == "data":
            files.setdefault(path.stem.casefold(), set()).update(found)
    folder = PurePosixPath(data)
    result = []
    lines = None
    for source in sources:
        if not may_show(source):
            continue
        plugin = source["kind"] == "plugin"
        scope = (
            plugins
            if plugin
            else files.get(PurePosixPath(source["file"]).stem.casefold(), set())
        )
        if not scope:
            continue
        for text in source["texts"]:
            value = text["text"]
            found = runs(value, language)
            # Preflight cuts a long text short, and its last run with it.
            cut = len(value) > TEXT_LIMIT and value.endswith("…")
            if not any(
                run in scope
                or cut
                and index == len(found) - 1
                and any(whole.startswith(run) for whole in scope)
                for index, run in enumerate(found)
            ):
                continue
            if lines is None:
                lines = declined()
            part = value.removesuffix("…") if cut else value
            if not any(part in line for line in lines):
                result.append(
                    {
                        "file": (
                            folder.parent / "js/plugins.js"
                            if plugin
                            else folder / source["file"]
                        ).as_posix(),
                        "pointer": text["pointer"],
                        "kind": text["kind"],
                        "text": value,
                    }
                )
    return result


def _reads(source) -> bool:
    """Whether Text QA reads the game at *source* itself: RPG Maker MV/MZ or
    VX Ace; it reads any other by its units (units_qa)."""
    return not units_qa.reads(source)


def _unreadable_step(qa) -> str:
    """What the assistant does about a prepared task the app can't read."""
    problem = qa["unreadable"]
    return (
        f"DazedTL can't use the QA task {problem['path']}: {problem['error']}. "
        "If its files lost DazedTL's access, such as files saved from an elevated "
        "shell, restore that access and run qa again; otherwise run qa --prepare, "
        "which sets the task aside and prepares a fresh one."
    )


# The steps of _step at which Text QA's review is finished: its corrections
# are in the game, or it found none to make, or the review is off.
FINISHED = frozenset({"off", "applied", "nothing"})


def _step(qa, native, focus, assistant) -> str:
    """Where the review of the QA state *qa* stands, the one chain `qa`'s
    next, an orchestrator's review step and the qa phase's report
    (TextQA.unfinished) follow: off, unreadable, missing, applied, rebuild,
    stale, recapture, answers, apply, nothing, one_at_a_time or review.
    *native* is the game's QA workspace, None for a game Text QA reads by
    its units. An applied task of an *assistant*'s game, Assistant-led's,
    whose text changed since, as by a line translated again, is stale: its
    assistant reviews the new text. Guided's stays applied, since the user's
    edits after QA are expected."""
    from dazedtl.compatibility.text import qa_capture_outdated

    stage = str(qa["status"].get("stage") or "")
    waiting = [row for row in qa["questions"] if "choice" not in row]
    # What apply would put in, as apply chooses it.
    unapplied = [row for row in qa["findings"] if not row.get("state")] + [
        row
        for row in qa["questions"]
        if row.get("choice") == "use" and not row.get("state")
    ]
    if not focus:
        return "off"
    if qa.get("unreadable"):
        return "unreadable"
    if not qa.get("task"):
        return "missing"
    if qa["applied"] and (qa["current"] or not assistant):
        return "applied"
    if qa.get("rules_changed") and stage not in {"", "screen", "complete"}:
        return "rebuild"
    if not qa["current"]:
        return "stale"
    if (
        native is not None
        and stage not in {"", "complete"}
        and qa_capture_outdated(qa["task"], native["data"])
    ):
        return "recapture"
    if stage == "complete" and waiting:
        return "answers"
    if stage == "complete" and unapplied:
        return "apply"
    if stage == "complete":
        return "nothing"
    if (qa.get("activity") or {}).get("one_at_a_time"):
        return "one_at_a_time"
    return "review"


def _next(qa, native, step) -> str:
    """What the assistant does next at the *step* of its review (_step), the
    next of `qa --status` before what its other lists add."""
    if step == "off":
        following = REVIEW_OFF
    elif step == "unreadable":
        following = _unreadable_step(qa)
    elif step == "missing":
        following = "Run qa --prepare."
    elif step == "applied":
        following = (
            UNITS_APPLIED
            if native is None
            else "Findings are applied; report the qa phase complete."
        )
        if qa.get("left_out"):
            following = (
                (LEFT_OUT_STEP if native is None else HAND_EDITED_STEP)
                + " "
                + following
            )
    elif step == "rebuild":
        # Its finished screening may carry over to a task under the new
        # rules; a complete task's review does anyway, as later tasks
        # build on it.
        following = (
            f"{qa['message']} Its screening is finished, so run rebuild-deep as "
            f"{Path(qa['task']) / 'README.md'} says, which keeps that review "
            "when the current rules screen the same bundles; then run qa --prepare."
        )
    elif step == "stale":
        following = qa["message"] + " Run qa --prepare."
    elif step == "recapture":
        # The assistant's own fixes, such as the playtest's, change the
        # game's plugins during review.
        following = (
            "The game's plugins changed since QA captured its screens; run "
            "qa --prepare, which captures them again and keeps the review."
        )
    elif step == "answers":
        following = (
            "The user answers the open questions in DazedTL; run qa --apply "
            "--wait <minutes>, which applies once they have."
        )
    elif step == "apply":
        following = "Run qa --apply."
    elif step == "nothing":
        following = "Nothing waits to be applied; report the qa phase complete."
    elif step == "outside":
        following = (LEFT_OUT_STEP + " " if qa.get("left_out") else "") + OUTSIDE_STEP
    elif step == "one_at_a_time":
        following = (
            "Bundles wait while QA reviews one at a time; start the workers of "
            "each kind that status gives under kinds, as the task README's "
            "Coordinator section says, and review until status reports complete."
        )
    else:
        following = (
            "Review with the task README's commands until status reports complete."
        )
    # A capture that failed is a named skip, never a step: preparing again
    # tries it, and the helper asks for that only once the plugins change.
    failed = (qa["status"].get("interface") or {}).get("error")
    if failed and step in {"review", "one_at_a_time"}:
        following = (
            CAPTURE_SKIPPED.format(why=str(failed).rstrip(".")) + " " + following
        )
    return following


class TextQA:
    def __init__(self, guided: Guided):
        self.guided = guided
        # Each Guided game's latest QA task, by the pointer file naming it.
        self.pointed: dict[str, tuple[Any, Path]] = {}
        # Each task's latest capture labels, by the capture they come from.
        self.outside: dict[Path, tuple[Any, tuple[int, list[dict[str, Any]]]]] = {}
        # The last Assistant-led project's never-translated sources and
        # census scope, by the files they are read from.
        self.reported: tuple[Any, Any] | None = None
        # What the review leaves out of an Assistant-led RPG Maker game's
        # translation and the reads it is found from, each by the files it
        # is read from (kept), and how many qa --check hits of it wait.
        self.reads: dict[str, tuple[Any, Any]] = {}
        self.hits_read: tuple[Any, Any] | None = None
        # The image service's pictures_drawing, which the server sets.
        self.pictures: Callable[[str, list[tuple[str, str]]], list[str]] | None = None

    def redrawn(self, project_id, qa) -> list[str]:
        """The translated images that draw a line the applied corrections
        changed, in its old wording; a Show Text or other source fix
        changes no text an image draws."""
        if not self.pictures:
            return []
        lines = [
            (line["source"], line["correction"])
            for row in qa["findings"]
            if row.get("state") == "applied" and row.get("kind") != "source"
            for line in row.get("lines") or [row]
        ] + [
            (row["source"], row["proposal"])
            for row in qa["questions"]
            if row.get("state") == "applied"
        ]
        return self.pictures(project_id, lines) if lines else []

    def untranslated_texts(self, project_id, native, task) -> list[dict[str, str]]:
        """The never-translated text of an Assistant-led project's current QA
        *task* that its assistant translates (untranslated), saved where
        UNTRANSLATED_STEP names it, and none without a current task. The
        task's report and the census are read again only when they or the
        scope rules change."""
        from util.rpgmaker_qa_preflight import read_sources

        from .census import counted_language, in_scope
        from .operations import census_path
        from .run_compiler import SCOPE_RULES, scope_rules

        translation = self.guided.translation
        root = translation.project(project_id)[1].root
        listed = root / UNTRANSLATED_FILE
        if not task:
            # Its pointers may name other lines once the game changed.
            system.unlink(listed, missing_ok=True)
            return []
        inputs = (
            Path(task) / "preflight.json",
            census_path(translation.workspace, project_id),
            root / SCOPE_RULES,
        )
        key = (project_id,) + tuple(
            (stat.st_mtime_ns, stat.st_size)
            if path.is_file() and (stat := path.stat())
            else None
            for path in inputs
        )
        saved = self.reported
        if not saved or saved[0] != key:
            read = None
            # Without a census, nothing says what the assistant translates.
            if key[1] and key[2]:
                census = read_json(inputs[1])
                try:
                    rules = scope_rules(root, census)
                except ValueError:
                    # Organize refuses these rules, so none set text aside.
                    rules = []
                read = (
                    read_sources(read_json(inputs[0])),
                    in_scope(census, rules),
                    counted_language(census),
                )
            saved = self.reported = (key, read)
        found = []
        data = Path(native["data"]).resolve()
        if saved[1] and data.is_relative_to(root):
            sources, counted, language = saved[1]
            found = untranslated(
                sources,
                counted,
                lambda: translation.jobs.store.declined_sources(project_id),
                data.relative_to(root).as_posix(),
                language,
            )
        value = {"task": Path(task).name, "texts": found}
        if not found:
            system.unlink(listed, missing_ok=True)
        elif not listed.is_file() or read_json(listed) != value:
            listed.parent.mkdir(parents=True, exist_ok=True)
            write_json(listed, value)
        return found

    def plugin_labels(self, project_id):
        """Labels the latest QA task of a Guided game, whatever its focus,
        found squeezed or cut off on a captured screen that QA holds no line
        of, such as a plugin's menu command, for Plugin files to shorten.
        Read on every observation, so the task's files are read again only
        when they change."""
        from dazedtl.compatibility.text import qa_pointed_task, qa_pointers

        none: dict[str, Any] = {"task": "", "labels": []}
        project = self.guided.projects.get(project_id)
        native = self.guided.backend.workflows.projects.get(project.get("backend_id"))
        if project.get("method") != "guided" or not native:
            return none
        folder = self.folder(native)
        try:
            signed = [
                (stat.st_mtime_ns, stat.st_size, path)
                for path in qa_pointers(folder)
                if path.is_file() and (stat := path.stat())
            ]
            if not signed:
                return none
            pointer = max(signed)
            saved = self.pointed.get(project_id)
            if saved and saved[0] == pointer:
                task = saved[1]
            else:
                task = qa_pointed_task(folder, pointer[2])
                self.pointed[project_id] = (pointer, task)
            number, labels = self.labels(task)
            return {
                # A capture taken again is another capture, whose labels
                # Plugin files hands out again.
                "task": task.name if number == 1 else f"{task.name}/{number}",
                "labels": labels,
            }
        except OSError, ValueError, KeyError, TypeError:
            return none

    def labels(self, task: Path) -> tuple[int, list[dict[str, Any]]]:
        """The round of a prepared task's latest capture and the labels it
        found squeezed or cut off that QA holds no line of, each with its
        screen, capture and how short of room it is; the task's files are
        read again only when that capture changes."""
        from dazedtl.compatibility.text import qa_capture, qa_outside

        captured = qa_capture(task)
        stat = (
            captured["listing"].stat()
            if captured and captured["listing"].is_file()
            else None
        )
        key = (
            captured and captured["round"],
            stat and (stat.st_mtime_ns, stat.st_size),
        )
        saved = self.outside.get(task)
        if not saved or saved[0] != key:
            saved = (
                key,
                (
                    captured["round"] if captured else 1,
                    [
                        {
                            field: row[field]
                            for field in (
                                "text",
                                "title",
                                "capture",
                                "squeezed",
                                "clipped",
                            )
                            if field in row
                        }
                        for row in qa_outside(task)
                    ],
                ),
            )
            self.outside[task] = saved
        return saved[1]

    def run(
        self,
        project_id,
        step,
        findings=None,
        question="",
        choice="",
        since="",
        everything=False,
    ):
        if step not in STEPS:
            raise ValueError("Choose a text QA step: " + ", ".join(STEPS) + ".")
        if step not in {"status", "report", "checkpoint"}:
            self.reviewed(project_id)
        native = self.native(project_id)
        if step == "prepare":
            self.prepare(project_id, since, everything)
        elif step == "apply":
            self.apply(project_id, native)
        elif step in {"undo", "reapply"}:
            self.batch(project_id, native, findings, step)
        elif step == "choose":
            self.choose(project_id, native, question, choice)
        return self.status(project_id, native, report=step == "report")

    def by_units(self, project_id) -> bool:
        """Whether Text QA reads the project's game by its units: an
        Assistant-led game on an engine it doesn't read itself (units_qa)."""
        record, project = self.guided.translation.project(project_id)
        return units_qa.applies(
            record.get("method"),
            self.guided.projects.get(project_id).get("backend_id"),
            project.root,
        )

    def native(self, project_id):
        """The game's QA workspace; an Assistant-led game gets the one Guided
        would use, which holds its QA tasks and text batches, and None when
        Text QA reads it by its units, whose tasks its own records hold."""
        if self.by_units(project_id):
            return None
        project = self.guided.projects.get(project_id)
        if not project.get("backend_id"):
            if not _reads(project["source"]):
                raise ValueError(
                    "Text QA reads an RPG Maker MV/MZ or VX Ace game, and the units "
                    "of an Assistant-led game on another engine."
                )
            self.guided.open(project_id)
        return self.guided.record(project_id)[1]

    def check(self, project_id, answers=None):
        """Text QA's text-only rules over an Assistant-led game's exported
        translations, for an engine Text QA can't read (result_checks), and
        on RPG Maker over the units its review leaves out (beyond)."""
        from dazedtl.settings import language_pair

        from .result_checks import check

        translation = self.guided.translation
        record, project = translation.project(project_id)
        if record.get("method") != "len":
            raise ValueError("qa --check reads an Assistant-led game's translations.")
        # Text QA's own review checks an RPG Maker game's text the same way;
        # with the review off, these checks are all that run.
        units, task = None, ""
        # On another engine Text QA's review reads the same units, and its
        # reviewers judge each pronoun slip.
        reviewed = not _reads(project.root) and bool(self.focus(project_id))
        if _reads(project.root) and self.focus(project_id):
            native = self.native(project_id)
            qa = self.qa(project_id, native)
            if not qa.get("task") or not qa["current"]:
                raise ValueError(
                    "Text QA reads this RPG Maker game; run qa --prepare instead."
                )
            task = qa["task"]
            units = set(self.beyond(project_id, task))
            if not units:
                raise ValueError(
                    "Text QA's review reads every unit your run translated in this "
                    "game; follow qa --status instead."
                )
        languages = language_pair.pair(translation.settings, project.root)
        result = check(
            project.root,
            languages["source"],
            languages["target"],
            answers,
            units,
            reviewed,
        )
        if task:
            # The Text QA tab reads what is left of them as of this check.
            self.outside_state(project_id, task)
        return result

    def beyond(self, project_id, task) -> dict[str, list[str]]:
        """The units an Assistant-led RPG Maker game's run translated that
        its prepared QA *task* leaves out (beyond_review), none without the
        task's inventory. The inventory and the census are each read again
        only once they changed, and the units once either or the run's
        export did."""
        from .census import counted_language, runs
        from .operations import census_path
        from .results import exported_translations

        translation = self.guided.translation
        root = translation.project(project_id)[1].root
        inventory = Path(task) / "inventory.json"
        census = census_path(translation.workspace, project_id)
        stamps = [
            (stat.st_mtime_ns, stat.st_size)
            if path.is_file() and (stat := path.stat())
            else None
            for path in (inventory, census)
        ]
        if not stamps[0]:
            return {}

        def where():
            """Each run the census counted, by the files holding it."""
            counted = read_json(census) if stamps[1] else {}
            found: dict[str, set[str]] = {}
            for entry in counted.get("entries", []):
                for run in entry["runs"]:
                    found.setdefault(run, set()).add(entry["file"])
            return counted_language(counted), found

        language, files = self.kept("census", (str(census), stamps[1]), where)
        inside = self.kept(
            "inventory",
            (str(inventory), stamps[0], language),
            lambda: {
                run
                for record in read_json(inventory)["records"]
                for run in runs(record["source"], language)
            },
        )
        return self.kept(
            "beyond",
            (project_id, str(task), *stamps, *units_qa.export_stamps(root)),
            lambda: beyond_review(exported_translations(root), inside, files, language),
        )

    def kept(self, slot, key, read):
        """The value *read* gives, kept in *slot* while its inputs' *key*
        stays the same."""
        saved = self.reads.get(slot)
        if saved and saved[0] == key:
            return saved[1]
        value = read()
        self.reads[slot] = (key, value)
        return value

    def outside_state(self, project_id, task) -> dict[str, Any] | None:
        """How many units an Assistant-led RPG Maker game's run translated
        Text QA's current *task* leaves out (beyond), the files holding them,
        and once qa --check checked them as they are, how many of its hits
        wait (open); None when it leaves none out. Saved for the Text QA tab
        (outside_saved), so no poll reads the game's text for it."""
        from util.paths import GAME_GLOSSARY_RELATIVE

        from .result_checks import open_hits

        translation = self.guided.translation
        project = translation.project(project_id)[1]
        units = self.beyond(project_id, task)
        listed = self.guided.path(project_id, "text-qa-outside")
        if not units:
            system.unlink(listed, missing_ok=True)
            return None
        files: dict[str, int] = {}
        for found in units.values():
            for file in found:
                files[file] = files.get(file, 0) + 1
        key = (
            project_id,
            tuple(sorted(units)),
            *units_qa.export_stamps(project.root),
            *(
                (stat.st_mtime_ns, stat.st_size)
                if path.is_file() and (stat := path.stat())
                else None
                for path in (
                    project.root / CHECK_FILE,
                    project.root / GAME_GLOSSARY_RELATIVE,
                )
            ),
        )
        saved = self.hits_read
        if not saved or saved[0] != key:
            from dazedtl.settings import language_pair

            languages = language_pair.pair(translation.settings, project.root)
            saved = self.hits_read = (
                key,
                open_hits(
                    project.root, languages["source"], languages["target"], set(units)
                ),
            )
        state = {
            "units": len(units),
            "files": [
                {"file": file, "units": count}
                for file, count in sorted(
                    files.items(), key=lambda row: (-row[1], row[0])
                )
            ],
            **({"open": saved[1]} if saved[1] is not None else {}),
        }
        value = {"task": Path(task).name, "outside": state}
        if not listed.is_file() or read_json(listed) != value:
            listed.parent.mkdir(parents=True, exist_ok=True)
            write_json(listed, value)
        return state

    def outside_saved(self, project_id) -> dict[str, Any] | None:
        """What outside_state last found, while the review's record still
        names the task it read; None otherwise, as for a game Text QA reads
        by its units or with the review off."""
        from dazedtl.compatibility.text import qa_pointed_task

        listed = self.guided.path(project_id, "text-qa-outside")
        focus = self.focus(project_id)
        if not focus or not listed.is_file():
            return None
        try:
            backend = self.guided.projects.get(project_id).get("backend_id")
            folder = Path(self.guided.backend.workflows.folder(backend))
            task = qa_pointed_task(folder, folder / f"text-qa-{focus}.json")
            saved = read_json(listed)
        except OSError, ValueError, KeyError, TypeError:
            return None
        return saved["outside"] if saved.get("task") == task.name else None

    def unfinished(self, project_id) -> str:
        """Why the assistant can't report the qa phase complete yet, by the
        step Text QA's review stands at (standing): any but a finished one
        (FINISHED), such as a review not done or a task whose text changed
        since, as by a line translated again, and the units it leaves out
        while a qa --check hit of theirs may wait (OUTSIDE_STEP). With the
        review on and no task prepared, it says to prepare one, as qa
        --status does."""
        from dazedtl.compatibility.text import qa_none

        project = self.guided.projects.get(project_id)
        if self.by_units(project_id) or project.get("backend_id"):
            try:
                native = self.native(project_id)
            except ValueError:
                return ""
            qa, _focus, step, beyond = self.standing(project_id, native)
        elif _reads(project["source"]):
            # Before QA's first step opens the game's workspace it holds no
            # task; opening it here would refuse while a run works.
            focus = self.focus(project_id)
            qa, native, beyond = qa_none(focus), {}, None
            step = _step(qa, native, focus, True)
        else:
            return ""
        if step in FINISHED:
            return ""
        if step != "outside" or not beyond:
            return (
                "Text QA's review isn't finished, so the qa phase isn't complete: "
                + _next(qa, native, step)
            )
        count, waiting = beyond["units"], beyond.get("open")
        return (
            f"Text QA's review leaves out {count:,} unit{'' if count == 1 else 's'} "
            "your run translated, "
            + (
                "which qa --check has not checked as they are"
                if waiting is None
                else f"and {waiting:,} qa --check hit{'' if waiting == 1 else 's'} "
                "of them wait"
            )
            + "; run qa --status and do what its next says before reporting the "
            "qa phase complete."
        )

    def folder(self, native) -> Path:
        return Path(self.guided.backend.workflows.folder(native["id"]))

    def focus(self, project_id):
        """The focus the game's review takes, or None when it is off."""
        return self.guided.qa_focus(project_id)

    def reviewed(self, project_id):
        """The focus of a review the project's choice allows; refuses when
        the review is off."""
        focus = self.focus(project_id)
        if not focus:
            raise ValueError(REVIEW_OFF)
        return focus

    def qa(self, project_id, native):
        if native is None:
            translation = self.guided.translation
            return units_qa.state(
                translation.jobs.store,
                translation.workspace,
                project_id,
                translation.project(project_id)[1].root,
                self.focus(project_id),
            )
        return self.guided.backend.guided_text_state(native, self.focus(project_id))[
            "qa"
        ]

    def prepare(self, project_id, since="", everything=False):
        """Prepare or resume the task; *since* names a version or revision
        whose text was checked before, which QA then reads only as context,
        and *everything* reviews all text again."""
        if self.by_units(project_id):
            if since:
                raise ValueError(
                    "qa --prepare --since reads earlier text from the game's own "
                    "files, which DazedTL reads only for RPG Maker; prepare without "
                    "it, and QA builds on its earlier reviews of this game."
                )
            self.started(
                project_id,
                "prepare",
                self.guided.translation.qa_operation(
                    project_id, self.reviewed(project_id), everything
                ),
                "translation",
            )
            return
        preview = self.guided.preview(
            project_id,
            "qa_prepare",
            None,
            {
                "focus": self.reviewed(project_id),
                **({"since": since} if since else {}),
                **({"everything": True} if everything else {}),
            },
        )
        self.started(
            project_id, "prepare", self.guided.execute(project_id, preview["token"])
        )

    def apply(self, project_id, native):
        """Every finding, and each proposal the user chose, as one reviewed
        text batch, once no question waits for the user. After an earlier
        apply, only what QA made since, such as a follow-up round's findings;
        undone corrections wait for Apply again. An apply asked for while
        one runs, such as the assistant's after the user's in the app, joins
        it, so its caller waits for that one's result."""
        operation = self.operation(project_id)
        if operation and (operation["kind"], operation["status"]) == (
            "apply",
            "running",
        ):
            return
        qa = self.qa(project_id, native)
        if qa.get("unreadable"):
            raise ValueError(_unreadable_step(qa))
        if not qa.get("task") or qa["status"].get("stage") != "complete":
            raise ValueError("Finish QA review first; apply follows a complete task.")
        if not qa["current"]:
            raise ValueError(qa["message"])
        if qa["applied"]:
            raise ValueError("This task's findings are already applied.")
        waiting = [row for row in qa["questions"] if "choice" not in row]
        if waiting:
            raise ValueError(
                f"{len(waiting)} question(s) wait for the user's choice in DazedTL's "
                "Text QA task; apply follows their answers."
            )
        chosen = [row["id"] for row in qa["findings"] if not row.get("state")]
        proposals = [
            row["id"]
            for row in qa["questions"]
            if row["choice"] == "use" and not row.get("state")
        ]
        if not chosen + proposals:
            raise ValueError("QA found nothing to correct.")
        self.publish(
            project_id,
            native,
            "apply",
            {"task": qa["task"], "findings": chosen, "proposals": proposals},
        )

    def publish(self, project_id, native, kind, options):
        """Applies, undoes or applies again the corrections *options* name:
        as a reviewed text batch of an RPG Maker game, which writes its files
        in an operation, or as correction receipts of a game Text QA reads by
        its units, at once (units_qa.correct). In Assistant-led, the
        orchestrator's checks and patch then run again (phases): the
        playtest and the look follow QA's corrections."""
        action = "qa_undo" if kind == "undo" else "qa_apply"
        translation = self.guided.translation
        if translation.project(project_id)[0].get("method") == "len":
            from . import phases

            phases.reopened(
                translation.workspace, project_id, ["checks", "patch"], unreported=True
            )
        if native is None:
            units_qa.correct(
                translation,
                project_id,
                translation.project(project_id)[1].root,
                self.focus(project_id),
                action,
                options,
            )
            self.started(project_id, kind, {"id": ""}, "inline")
            return
        preview = self.guided.preview(
            project_id, action, None, {"focus": self.focus(project_id), **options}
        )
        self.started(
            project_id, kind, self.guided.execute(project_id, preview["token"])
        )

    def batch(self, project_id, native, findings, kind):
        """Puts back the lines of applied corrections, or applies undone ones
        again, as a batch of its own."""
        qa = self.qa(project_id, native)
        if qa.get("unreadable"):
            raise ValueError(_unreadable_step(qa))
        if not qa.get("task"):
            raise ValueError("No QA task is prepared; run qa --prepare.")
        if not any(row.get("state") for row in qa["findings"] + qa["questions"]):
            raise ValueError(
                "QA has applied no corrections yet; run qa --apply once review is complete."
            )
        if (
            not isinstance(findings, list)
            or not findings
            or any(not isinstance(value, str) for value in findings)
        ):
            raise ValueError(
                "Choose the corrections to "
                + ("undo." if kind == "undo" else "apply again.")
            )
        questions = {row["id"] for row in qa["questions"]}
        self.publish(
            project_id,
            native,
            kind,
            {
                "task": qa["task"],
                "findings": [value for value in findings if value not in questions],
                "proposals": [value for value in findings if value in questions],
            },
        )

    def choose(self, project_id, native, question, choice):
        """The user's answer to an open question: keep the line, or use the
        proposal the reviewer gave."""
        from util import rpgmaker_qa

        qa = self.qa(project_id, native)
        row = next((row for row in qa["questions"] if row["id"] == question), None)
        if row is None:
            raise ValueError("That question is no longer open.")
        # A follow-up round after an apply asks again until its answers apply.
        if qa["applied"] or row.get("state") == "applied":
            raise ValueError("This task's findings are already applied.")
        rpgmaker_qa.answer(qa["task"], question, choice)

    def size(self, project_id):
        """How much the game's review reads, for the usage note both methods
        show before it starts (qa_size): an Assistant-led project's from its
        census, or from its units on a game Text QA reads by them, a Guided
        one's from the game's translated text."""
        from . import qa_size
        from .operations import census_path

        translation = self.guided.translation
        if self.by_units(project_id):
            return qa_size.of_units(
                units_qa.lines(
                    translation.jobs.store,
                    project_id,
                    translation.project(project_id)[1].root,
                )
            )
        if self.guided.projects.get(project_id).get("method") == "len":
            return qa_size.of_census(census_path(translation.workspace, project_id))
        return qa_size.of_game(self.guided.record(project_id)[1]["data"])

    def units_plan(self, project_id):
        """The record the shared QA readers take for the task of a game
        Text QA reads by its units (units_qa.plan)."""
        translation = self.guided.translation
        return units_qa.plan(
            translation.workspace,
            project_id,
            translation.project(project_id)[1].root,
            self.focus(project_id),
        )

    def start_over(self, project_id, playtest=False):
        """Starts the game's text QA over, as only the user does: its task
        and review notes go aside (qa_start_over), and with *playtest* the
        playtest's results too, so QA reads as not started and its next task
        reviews every line. Corrections already applied stay in the game.
        An Assistant-led assistant's report reopens at QA, so Progress and
        the assistant's next session no longer read QA as done."""
        from dazedtl.compatibility.playtest import clear
        from dazedtl.compatibility.text import qa_start_over

        from . import progress_report

        focus = self.reviewed(project_id)
        native = self.native(project_id)
        if native is None:
            # Its task prepares in an Assistant-led operation, and no
            # playtest plays its game.
            if (self.operation(project_id) or {}).get("status") == "running":
                raise ValueError(
                    "Wait for Text QA's step to finish, then start QA over."
                )
            qa_start_over(self.units_plan(project_id))
        else:
            folder = self.folder(native)
            operations = self.guided.backend.operations
            # No QA step or play starts while the task goes.
            with operations.lock:
                if operations.running():
                    job = operations.jobs.get(operations.active) or {}
                    raise ValueError(
                        f"Wait for {job.get('label') or 'the running step'} to "
                        "finish, then start QA over."
                    )
                qa_start_over(
                    {
                        "folder": str(folder),
                        "project_id": native["id"],
                        "project": native,
                        "options": {"focus": focus},
                    }
                )
                if playtest:
                    clear(folder)
        translation = self.guided.translation
        record, project = translation.project(project_id)
        if record.get("method") == "len":
            progress_report.reopen(
                translation.workspace,
                project_id,
                translation.engine,
                project.root,
                project.read()["options"],
                "qa",
            )
        return self.status(project_id, native)

    def started(self, project_id, kind, job, runner="native"):
        """Records the QA step the helper started last: a Guided operation
        (native), an Assistant-led one (translation), or one that finished
        as it started (inline)."""
        write_json(
            self.guided.path(project_id, "text-qa-operation"),
            {"kind": kind, "id": job["id"], "runner": runner},
        )

    def operation(self, project_id) -> dict[str, Any] | None:
        """The last QA step the helper started, with its current state."""
        path = self.guided.path(project_id, "text-qa-operation")
        if not path.exists():
            return None
        saved = read_json(path)
        if saved["runner"] == "native":
            operations = self.guided.backend.operations
            job = operations.jobs.get(saved["id"]) or {}
            state, message = job.get("status", "interrupted"), job.get("message", "")
            # A job reports its end before its worker exits, and the next
            # step waits for the worker.
            if operations.active == saved["id"]:
                state = "running"
        elif saved["runner"] == "inline":
            state, message = "complete", ""
        else:
            # A checkpoint run before each apply was its own checkpoint, and
            # a game Text QA reads by its units prepares in an operation.
            job = self.guided.translation.run(project_id, saved["id"])
            state, message = job["status"], job.get("message", "")
            if state in {"ready", "waiting"}:
                state = "running"
        return {
            "kind": saved["kind"],
            "id": saved["id"],
            "status": state,
            "message": str(message or ""),
        }

    def review_step(self, project_id):
        """Where the review of an Assistant-led game stands for its
        orchestrator, which coordinates it (phases): None with the review
        off; else prepare, review, apply or done, by the one chain `qa`'s
        next follows (_step), with the task to review."""
        focus = self.focus(project_id)
        if not focus:
            return None
        native = self.native(project_id)
        qa = self.qa(project_id, native)
        step = _step(qa, native, focus, True)
        return {
            "step": {
                "unreadable": "prepare",
                "applied": "done",
                "nothing": "done",
                "missing": "prepare",
                "stale": "prepare",
                "recapture": "prepare",
                "answers": "apply",
                "apply": "apply",
            }.get(step, "review"),
            "task": qa.get("task", ""),
        }

    def standing(self, project_id, native):
        """Text QA's state of the project's game, its review's focus, the
        step it stands at (_step) and the units the run translated that the
        review leaves out, such as a plugin's own text files, which qa
        --check checks instead (outside_state): a finished review stands at
        outside while a hit of theirs may wait."""
        qa = self.qa(project_id, native)
        focus = self.focus(project_id)
        method = self.guided.translation.project(project_id)[0].get("method")
        step = _step(qa, native, focus, native is None or method == "len")
        task = qa.get("task") if qa["current"] else ""
        beyond = (
            self.outside_state(project_id, task)
            if native is not None and method == "len" and task
            else None
        )
        if beyond and beyond.get("open") != 0 and step in {"applied", "nothing"}:
            step = "outside"
        return qa, focus, step, beyond

    def status(self, project_id, native, report=False):
        qa, focus, step, beyond = self.standing(project_id, native)
        operation = self.operation(project_id)
        following = _next(qa, native, step)
        stage = str(qa["status"].get("stage") or "")
        waiting = [row for row in qa["questions"] if "choice" not in row]
        # A game Text QA reads by its units has no screens QA captured, and
        # its census sends what was never translated back to the assistant.
        assistant = (
            native is not None
            and self.guided.translation.project(project_id)[0].get("method") == "len"
        )
        task = qa.get("task") if qa["current"] else ""
        # Guided's Plugin files shortens these; an Assistant-led assistant
        # writes the game's plugin files itself.
        labels = (
            self.labels(Path(task))[1]
            if assistant and task and not qa["applied"]
            else []
        )
        if labels:
            following = LABELS_STEP + " " + following
        # Guided's user translates these through Event text or Plugin files.
        missed = self.untranslated_texts(project_id, native, task) if assistant else []
        if missed:
            following = UNTRANSLATED_STEP + " " + following
        pictures = self.redrawn(project_id, qa) if step == "applied" else []
        if pictures:
            following = PICTURES_STEP + " " + following
        state = {
            "focus": focus or CHECKS,
            "task": qa.get("task", ""),
            "stage": stage,
            "current": qa["current"],
            "applied": qa["applied"],
            "findings": len(qa["findings"]),
            "questions": len(waiting),
            "message": qa["message"],
            "next": following,
            "progress": qa["status"],
            **({"labels": labels} if labels else {}),
            **({"untranslated": len(missed)} if missed else {}),
            **({"pictures": pictures} if pictures else {}),
            **({"outside": beyond} if beyond else {}),
            **({"left_out": qa["left_out"]} if qa.get("left_out") else {}),
            **({"operation": operation} if operation else {}),
        }
        if report and qa.get("task"):
            state["report"] = str(Path(qa["task"]) / "findings.json")
        return state
