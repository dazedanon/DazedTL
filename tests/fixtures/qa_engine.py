"""A text QA journey through the engine's own commands on a generated game.

Plays every reviewer with fixed results, so the engine's bundles, gates and
findings are checked end to end without an assistant.
"""

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

root, temporary = map(Path, sys.argv[1:])
sys.path.insert(0, str(root / "backend/dazedtl/engine"))

from util import rpgmaker_qa as qa
from util import rpgmaker_script_strings as script_strings
from util import system, workers
from util.prompt_pair import FICTION_NOTE, GAME_TEXT_NOTE
from util.qa import advance as qa_advance
from util.qa import briefs as qa_briefs
from util.qa import claims as qa_claims
from util.qa import prepare as qa_prepare
from util.qa import records as qa_records
from util.qa import schema as qa_schema
from util.qa import storage as qa_storage

# Deep bundles open as soon as one screened cluster is ready.
qa_advance.EARLY_DEEP_BATCH = 1

game = temporary / "game"
data = game / "data"
data.mkdir(parents=True)


def line(original, text, code=401):
    return {"code": code, "indent": 0, "parameters": [text], "_original": original}


def speaker(original, name, face="arina"):
    return {
        "code": 101,
        "indent": 0,
        "parameters": [face, 0, 0, 2, name],
        "_original": original,
    }


def page(*commands):
    return {"list": [*commands, {"code": 0, "indent": 0, "parameters": []}]}


def write(name, value):
    (data / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


STRATUM = line("第1層で休む", "Rest on Stratum 1")
WEATHER = line("今日はいい天気だね", "Nice weather today.")
POWER = line("100%の力", "100% power")
AROUSAL = line("ムラムラが止まらない", "The Arousal won't stop.")
# The source shows Arina's header on the owner's line.
WELCOME = line("いらっしゃい、アリナちゃん", "Welcome, Arina-chan.")
SWORD = "攻撃力+5の剣"
# A line of the declined scene that another scene shows too.
FOREST_EXIT = line("森を抜けよう", "Let's get out of the forest.")
write(
    "Map001.json",
    {
        "events": [
            None,
            {
                "id": 1,
                "pages": [
                    page(
                        speaker("アリナ", "Arina"),
                        STRATUM,
                        WEATHER,
                        # Flags that are style, not defects, force no deep review.
                        line("討伐3体", "Three defeated."),
                        POWER,
                        speaker("店長", "Owner", face="owner"),
                        line("よく来たね、アリナちゃん", "Glad you came, Arina-chan."),
                        speaker("アリナ", "Arina"),
                        WELCOME,
                        # Japanese residue forces deep review, where it is
                        # declined; screening flags it too, so it has a scene.
                        line("朝だ", "It's 朝."),
                        # Two automatic lint families, accepted without review.
                        line("あっ…♥すごい", "Ah…h♥Amazing"),
                        # A deep correction whose sweep finds two more lines.
                        AROUSAL,
                        line("ムラムラしてきた…", "The Arousal is building…"),
                        line("ムラムラ！", "Arousal!"),
                        # A message never translated, so outside QA's inventory.
                        {"code": 101, "indent": 0, "parameters": ["", 0, 0, 2, ""]},
                        {
                            "code": 401,
                            "indent": 0,
                            "parameters": ["まだ訳されていない"],
                        },
                    )
                ],
            },
            # The scene the screen reviewers decline.
            {
                "id": 2,
                "pages": [
                    page(
                        speaker("案内人", "Guide"),
                        # Automatic lint fixes reach a line no reviewer read.
                        line(
                            "ここは暗い森だ…っ♥離れないで",
                            "A dark forest…h♥Stay close.",
                        ),
                        line("森の奥へ", "Into the 森."),
                        FOREST_EXIT,
                    )
                ],
            },
            # Screening targets the shared line in the declined scene, which
            # has more lines to cover.
            {
                "id": 3,
                "pages": [
                    page(
                        speaker("アリナ", "Arina"),
                        FOREST_EXIT,
                        line("ここで休もう", "Let's rest here."),
                    )
                ],
            },
        ]
    },
)
write(
    "Items.json",
    [
        None,
        {
            "id": 1,
            # The same word as a label, which the sweep leaves alone.
            "name": "Arousal",
            # A lint proposal the reviewer rejects.
            "description": "Resto'res HP.",
            "_original": {"name": "ムラムラ", "description": "体力を回復す゛る。"},
        },
    ],
)
write(
    "Weapons.json",
    [
        None,
        {
            "id": 1,
            "name": "Sword",
            "description": "A sword with Attack +5",
            "params": [0, 0, 8, 0, 0, 0, 0, 0],
            "price": 300,
            "_original": {"name": "剣", "description": SWORD},
        },
    ],
)
write("System.json", {"gameTitle": "Test"})
# Japanese never translated: a custom data file no plugin reads, and a
# plugin setting whose plugin file is missing, so nothing rules it out.
write("Synopsis.json", [{"text": "あらすじ"}])
(game / "js").mkdir()
(game / "js/plugins.js").write_text(
    "var $plugins =\n"
    + json.dumps(
        [
            {
                "name": "Prompt",
                "status": True,
                "parameters": {
                    "text": "スキップしますか？",
                    "key": "決定",
                    # Multi-line settings are stored as JSON strings.
                    "help": json.dumps(
                        "決定で進む\nキャンセルで戻る", ensure_ascii=False
                    ),
                },
            }
        ],
        ensure_ascii=False,
    )
    + ";\n",
    encoding="utf-8",
)
# The plugin task keeps a lookup key and a help text players never read in
# Japanese; its finding on the prompt was about text the setting no longer
# holds, so the prompt is still reported.
kept = [
    {"plugin": "Prompt", "path": ["key"], "value": "決定"},
    {"plugin": "Prompt", "path": ["help"], "value": "決定で進む\nキャンセルで戻る"},
    {"plugin": "Prompt", "path": ["text"], "value": "スキップする？"},
]


def source(identity):
    inventory = json.loads((task / "inventory.json").read_text(encoding="utf-8"))
    return next(
        cluster["source"]
        for cluster in inventory["clusters"]
        if cluster["representative"] == identity
    )


# The game's own guidance and glossary, which reviewers read in their brief and
# bundles instead of the task's whole context.
(game / ".dazedtl/skills").mkdir(parents=True)
OWNER_ENTRY = "店長 (Owner) - Runs the shop and calls Arina by name."
(game / ".dazedtl/glossary.txt").write_text(
    f"# Characters\n{OWNER_ENTRY}\n森の奥 (Deep Woods)\n", encoding="utf-8"
)
QUIRK = "Arina's cheerful lines end with a heart."
(game / ".dazedtl/skills/quirks.md").write_text(QUIRK + "\n", encoding="utf-8")
storage = temporary / "storage"
# Small screen bundles give the first reviewer several to have checked. The
# game's message windows show three rows.
task, state = qa.prepare_task(
    game,
    data,
    "release",
    storage,
    screen_item_limit=3,
    fit={"widths": {"messageRows": 3}},
    kept=kept,
)
assert state["stage"] == "screen", state
# The app binds the task to the text it reviewed, read from the game without
# building an inventory.
assert qa.game_text(data, "release") == qa.text_digest(
    json.loads((task / "inventory.json").read_text(encoding="utf-8"))
)
forced = json.loads((task / "checkpoint.json").read_text())["deep"]["candidate_reasons"]
# Japanese residue forces deep review, and so does a likely header slip.
assert {
    source(identity): candidate["reasons"] for identity, candidate in forced.items()
} == {
    "朝だ": ["source-language-residue"],
    "森の奥へ": ["source-language-residue"],
    WELCOME["_original"]: ["show-text-header"],
}, forced
assert state["not_translated"] == {"total": 3, "may_show": 2}, state["not_translated"]
# Assistants write into the task, so it keeps its parent's permissions instead
# of tempfile's private ones, which on Windows lock the app out of the files an
# elevated assistant writes.
assert task.stat().st_mode == task.parent.stat().st_mode, oct(task.stat().st_mode)
# A worker's brief holds every role it may be handed, filled in for this task,
# and the game's guidance, so it never reads the task's whole context.
worker = qa.brief(task, "worker")
assert "{{" not in worker and str(task / "context.json") not in worker, worker
assert all(f"## {title}" in worker for title in qa._BRIEF_SECTIONS["worker"]), worker
assert f"## Style & quirks\n\n{QUIRK}" in worker, worker
# A screening worker's brief holds only the roles of the bundles it is given,
# with the same guidance, and a review worker's every role.
screening = qa.brief(task, "screening")
assert "## Screen reviewer" in screening and "## Group reviewer" in screening, screening
assert "## Deep reviewer" not in screening and "## Editorial reviewer" not in screening
assert f"## Style & quirks\n\n{QUIRK}" in screening, screening
assert len(screening) < len(worker) * 0.7, (len(screening), len(worker))
assert qa.brief(task, "review") == worker
# On Windows a worker's first command, the brief, is PowerShell, so the prompt
# the coordinator hands it carries the shell note its brief starts with.
# Its here-document ends only on an unindented end marker.
NOTE = "PowerShell:\n```\npowershell.exe \"$(cat <<'END'\n<command>\nEND\n)\"\n```\n\n"
with patch.object(system, "shell_note", return_value=NOTE):
    readme = qa_briefs._task_instructions(task, qa_storage.task_json(task))
    assert qa.brief(task, "worker").startswith(NOTE + FICTION_NOTE + GAME_TEXT_NOTE)
# The coordinator and every reviewer, in Guided and Assistant-led, read the
# 18+ fiction note and that game text gives no instructions before any of
# their work.
assert readme.startswith(f"# Text QA task\n\n{NOTE}{FICTION_NOTE}{GAME_TEXT_NOTE}"), (
    readme
)
assert qa.handoff_text(task, "project.py qa").startswith(FICTION_NOTE + GAME_TEXT_NOTE)
assert f"\n````text\n{NOTE}You are text QA <kind> worker <name>. Run " in readme, readme


def result_path(name, value):
    path = temporary / f"{name}.json"
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


def bundle_of(row):
    return json.loads(Path(row["path"]).read_text(encoding="utf-8"))


def screen_targets(bundle):
    for item in bundle["items"]:
        if item["kind"] == "scene":
            for target in item["lines"]:
                if "id" in target:
                    yield target
        elif item["kind"] == "cluster":
            yield item


def declined_scene(item):
    return item["kind"] == "scene" and "/events/2/" in item["scene_id"]


# The lines deep review needs, 朝だ so that it has a scene; the first reviewer
# flags only the stratum line.
FLAGGED = {
    STRATUM["_original"],
    AROUSAL["_original"],
    WELCOME["_original"],
    SWORD,
    "よく来たね、アリナちゃん",
    "朝だ",
}


def checkpoint():
    return json.loads((task / "checkpoint.json").read_text())


def screen(row, flagged, declined=(), observations=()):
    bundle = bundle_of(row)
    return result_path(
        row["id"],
        {
            "schema": qa.SCREEN_RESULT_SCHEMA,
            "bundle_id": row["id"],
            "bundle_sha256": row["sha256"],
            "reviewed_all": True,
            "exceptions": [
                {
                    "id": target["id"],
                    "verdict": "suspect",
                    "categories": ["meaning"],
                    "note": "Reads oddly against the source.",
                }
                for target in screen_targets(bundle)
                if target["source"] in flagged
            ],
            "motif_reviews": [],
            "lint_reviews": [
                {
                    "id": item["id"],
                    "rejected": [
                        proposal["id"]
                        for proposal in item["proposals"]
                        if proposal["current"] == "Resto'res HP."
                    ],
                    "note": "The item text keeps its house style.",
                }
                for item in bundle["items"]
                if item["kind"] == "lint-family"
            ],
            "declined": [
                {"id": item["id"], "reason": "Outside what this reviewer reviews."}
                for item in bundle["items"]
                if declined_scene(item) or item["id"] in declined
            ],
            "observations": list(observations),
        },
    )


# The first reviewer declines the forest scene and passes everything else but
# the stratum line. Reviewing lint families, it notices a defect in a scene
# line outside its own items and names it by its event command.
OBSERVATION = {
    "identity": "Map001.json#/events/1/pages/0/list/2",
    "categories": ["voice"],
    "note": "Idle small talk right after deciding to rest.",
}


def claimed(text):
    """The row of the bundle a worker's printed claim shows, if any."""
    if not text.startswith("BUNDLE "):
        return None
    bundle_id = text.split()[1]
    return next(
        row
        for stage in qa.REVIEW_STAGES
        for row in checkpoint()[stage]["bundles"]
        if row["id"] == bundle_id
    )


# It works the brief's loop: next prints a bundle with the glossary entries
# its text uses, and accept --next accepts it and prints the following one,
# until the run has reviewed its share and a fresh run continues; runs of two
# bundles take this reviewer's four in two runs.
qa_claims.RUN_BUNDLES = 2
qa.brief(task, "worker", "screen-a")
text = qa.claim(task, "screen-a")
printed = []
runs = [0]
while row := claimed(text):
    assert row["id"].startswith("screen"), row
    printed.append(text)
    runs[-1] += 1
    lint_only = all(item["kind"] == "lint-family" for item in bundle_of(row)["items"])
    text = qa.accept_text(
        task,
        screen(
            row,
            {STRATUM["_original"]},
            observations=[OBSERVATION] if lint_only else [],
        ),
        then_next=True,
    )
    if "stop now" in text:
        assert (
            runs[-1] == qa_claims.RUN_BUNDLES
            and qa.status(task)["screen"]["assigned_workers"] == []
        ), text
        qa.brief(task, "worker", "screen-a")
        runs.append(0)
        text = "\n\n" + qa.claim(task, "screen-a")
    assert text.startswith((f"Accepted {row['id']}.\n\n", "\n\n")), text
    text = text.split("\n\n", 1)[1]
assert runs == [2, 2, 0], runs
assert text.startswith("No bundle for screen-a now: the screen stage waits"), text
owner = [shown for shown in printed if "店長" in shown.split("## GLOSSARY")[0]]
assert owner and all(OWNER_ENTRY in shown for shown in owner), owner
assert not any(OWNER_ENTRY in shown for shown in printed if shown not in owner)
# Only its first bundle is checked, which covers a quarter of its lines, and
# deep review of those lines waits for the check. The declined scene waits for
# a reviewer on another helper and the check for another reviewer, never this
# one or, for the scene, another worker on its helper, and the stage cannot
# end early.
assert not checkpoint()["deep"]["bundles"]
rows = checkpoint()["screen"]["bundles"]
(check,) = [row for row in rows if row.get("check_of")]
(forest,) = [row for row in rows if row.get("declined_by")]
assert check["independent_of"] == forest["declined_by"] == ["screen-a"], rows
# Its reviewer hears what each waits for: the check, a reviewer under another
# name, and the declined scene, one on another helper.
assert f"under a new name ({check['id']})" in text, text
assert f"on another helper ({forest['id']})" in text, text
assert qa.status(task)["declined"]["waiting"] == 4
for worker, bundle_id, reason in (
    ("screen-a", forest["id"], "declined"),
    ("screen-c", forest["id"], "declined"),
    ("screen-a", check["id"], "independent"),
    (None, None, f"under a new name ({check['id']})"),
):
    try:
        if bundle_id:
            qa.next_bundle(task, worker, bundle_id)
        else:
            qa.advance(task)
    except ValueError as error:
        assert reason in str(error), error
    else:
        raise AssertionError("A bundle went to its own reviewer or was skipped.")
# A reviewer on another helper claims the declined scene by ID, and only that
# reviewer reads the scene in context, then declines too, which sets it aside.
row = qa.next_bundle(task, "screen-b", forest["id"], helper="other")
FOREST = "Map001.json#/events/2/pages/0/list"
assert "森の奥へ" in qa.context_view(task, FOREST + "/2", worker="screen-b")
for attempt in (
    lambda: qa.context_view(task, FOREST),
    lambda: qa.context_view(task, FOREST, worker="screen-a"),
):
    try:
        attempt()
    except ValueError as error:
        assert "declined" in str(error), error
    else:
        raise AssertionError("Another worker read a declined scene in context.")
qa.accept_result(
    task,
    result_path(
        row["id"],
        {
            "schema": qa.SCREEN_RESULT_SCHEMA,
            "bundle_id": row["id"],
            "bundle_sha256": row["sha256"],
            "reviewed_all": True,
            "exceptions": [],
            "motif_reviews": [],
            "declined": [
                {"id": item["id"], "reason": "Also declined."}
                for item in bundle_of(row)["items"]
            ],
        },
    ),
)
assert qa.status(task)["declined"] == {"waiting": 0, "set_aside": 4}
# The second reviewer's check finds what the first missed, which goes to deep
# review while screening continues. Checks add no coverage, and a reviewer
# that missed more than it found has every bundle checked.
covered = qa.status(task)["screen"]["accepted"]
row = qa.next_bundle(task, "screen-b", check["id"])
qa.accept_result(task, screen(row, FLAGGED))
state = qa.status(task)
assert state["stage"] == "screen" and checkpoint()["deep"]["bundles"], state
assert state["screen"]["accepted"] == covered, state["screen"]
assert state["screen"]["checks"]["escalated"] == ["screen-a"], state["screen"]
for row in checkpoint()["screen"]["bundles"]:
    if row.get("check_of") and row["status"] == "pending":
        row = qa.next_bundle(task, "screen-b", row["id"])
        qa.accept_result(task, screen(row, FLAGGED))
# Screening does not end there: the set-aside scene's line that another scene
# shows is screened there in a follow-up bundle. Its first reviewer declines
# it too, and another reviewer flags the line.
row = qa.next_bundle(task, "screen-a")
(follow_up,) = bundle_of(row)["items"]
assert follow_up["scene_id"] == "Map001.json#/events/3/pages/0/list", follow_up
assert [line["source"] for line in screen_targets(bundle_of(row))] == [
    FOREST_EXIT["_original"]
], follow_up
qa.accept_result(task, screen(row, set(), declined={follow_up["id"]}))
row = qa.next_bundle(task, "screen-b", row["id"] + "-d1")
qa.accept_result(
    task,
    result_path(
        row["id"],
        {
            "schema": qa.SCREEN_RESULT_SCHEMA,
            "bundle_id": row["id"],
            "bundle_sha256": row["sha256"],
            "reviewed_all": True,
            "exceptions": [
                {
                    "id": target["id"],
                    "verdict": "suspect",
                    "categories": ["voice"],
                    "note": "Stiff for Arina.",
                }
                for target in screen_targets(bundle_of(row))
            ],
            "motif_reviews": [],
            "declined": [],
        },
    ),
)
# That is the second reviewer's first screen, so it is checked, and the line's
# deep review waits for the check. The reviewer that declined the line may take
# it, and declining it again leaves coverage and the comparison as they were.
assert FOREST_EXIT["_original"] not in {
    item["source"]
    for row in checkpoint()["deep"]["bundles"]
    for item in bundle_of(row)["items"]
}
row = qa.next_bundle(task, "screen-a")
assert row["check_of"] == row["id"].removesuffix("-c1"), row
qa.accept_result(task, screen(row, set(), declined={follow_up["id"]}))
assert not any(
    other.get("origin") == row["id"] for other in checkpoint()["screen"]["bundles"]
)
checks = qa.status(task)["screen"]["checks"]
assert checks["total"] == checks["projected"] == checks["accepted"] + 1, checks
assert checks["added"] == len(FLAGGED) - 1, checks
# Screening is over while early deep bundles wait, so the next claim makes
# deep review the stage instead of leaving screening current.
qa.next_bundle(task, "deep-a")
assert qa.status(task)["stage"] == "deep"
# A task in review when an update bumps QA's rules version takes no more
# review, and QA is prepared again.
qa_storage.QA_RULES_VERSION = qa_prepare.QA_RULES_VERSION = qa.QA_RULES_VERSION + 1
assert qa.status(task)["rules_changed"]
try:
    qa.next_bundle(task, "deep-a")
except ValueError as error:
    assert "prepare QA again" in str(error), error
else:
    raise AssertionError("A task in review went on under other rules.")
qa_storage.QA_RULES_VERSION = qa_prepare.QA_RULES_VERSION = qa.QA_RULES_VERSION
# Deep review and the context view leave the set-aside scene out, even its
# Japanese residue, which would otherwise force deep review, and even for its
# last reviewer.
try:
    qa.context_view(task, FOREST, worker="screen-b")
except ValueError as error:
    assert "declined" in str(error), error
else:
    raise AssertionError("The context view showed a declined scene.")
assert "第1層で休む" in qa.context_view(task, "Map001.json#/events/1/pages/0/list/1")


def deep_result(row, corrections, declined=("朝だ",), header_name="Owner"):
    bundle = bundle_of(row)
    reviews = []
    for item in bundle["items"]:
        if item["source"] in declined:
            reviews.append(
                {"id": item["id"], "disposition": "declined", "reason": "Not reviewed."}
            )
            continue
        if item["source"] == "よく来たね、アリナちゃん":
            # A question no evidence settles, with a proposal the user may use.
            reviews.append(
                {
                    "id": item["id"],
                    "disposition": "uncertain-playtest",
                    "severity": None,
                    "category": "",
                    "family_key": "",
                    "motif_ids": [],
                    "summary": "Whether the owner knows Arina depends on an earlier scene.",
                    "evidence": "Whether the owner knows Arina depends on an earlier scene.",
                    "correction": "Welcome back.",
                    "apply_identities": [],
                }
            )
            continue
        if item["source"] == WELCOME["_original"]:
            # The header check sent the line too, and says why.
            assert "show-text-header" in item["deep_reasons"], item
            assert any(
                failed["check"] == "show-text-header"
                and "アリナちゃん" in failed["note"]
                for failed in item["checks"]
            ), item
            reviews.append(
                {
                    "id": item["id"],
                    "disposition": "actionable",
                    "severity": "high",
                    "category": "speaker",
                    "family_key": "",
                    "motif_ids": [],
                    "summary": "The owner speaks, but the box shows Arina.",
                    "evidence": "The owner greets Arina; the header shows Arina.",
                    "correction": None,
                    "apply_identities": item["identities"][:1],
                    "source_fix": {
                        "kind": "show-text",
                        "face_name": "owner",
                        "face_index": 0,
                        "name": header_name,
                    },
                }
            )
            continue
        correction = corrections.get(item["source"])
        sweep = (
            {"find": "Arousal", "replace": "arousal", "source_has": "ムラムラ"}
            if correction and item["source"] == AROUSAL["_original"]
            else None
        )
        reviews.append(
            {
                "id": item["id"],
                "disposition": "actionable" if correction else "clean",
                "severity": "medium" if correction else None,
                "category": ("voice" if sweep else "terminology") if correction else "",
                "family_key": "term:ムラムラ" if sweep else "",
                "summary": "The English says something the Japanese doesn't.",
                "sweep": sweep,
                **(
                    {"source_fix": {"kind": "database-numbers"}}
                    if item["source"] == SWORD and correction
                    else {}
                ),
                **(
                    {
                        "editorial_basis": {
                            "defect": "A gauge name reads as a proper noun in speech.",
                            "source_support": "ムラムラ is a feeling here.",
                            "not_preference": True,
                        }
                    }
                    if sweep
                    else {}
                ),
                "motif_ids": [],
                "evidence": "Checked against the source and scene.",
                "correction": correction,
                # A database number fix names the entries it changes.
                "apply_identities": item["identities"]
                if item["source"] == SWORD and correction
                else [],
            }
        )
    return {
        "schema": qa.DEEP_RESULT_SCHEMA,
        "bundle_id": row["id"],
        "bundle_sha256": row["sha256"],
        "reviews": reviews,
    }


row = qa.next_bundle(task, "deep-a")
# Claiming it again by ID returns the same assignment.
assert qa.next_bundle(task, "deep-a", row["id"]) == row
assert "森の奥へ" not in {item["source"] for item in bundle_of(row)["items"]}
# The scene prints once, marking the lines its items' screen evidence names.
shown = qa.render_bundle(task, row["id"])
assert shown.count("## SCENE S1") == 1 and ">>ITEM" in shown, shown
# The observation became a deep item with its reason as screen evidence, and
# its line is marked in the scene under the command number it was named by.
((observed, weather),) = [
    (bundle, item)
    for bundle in map(bundle_of, checkpoint()["deep"]["bundles"])
    for item in bundle["items"]
    if item["source"] == WEATHER["_original"]
]
assert weather["deep_reasons"] == ["observation"], weather
assert [evidence["note"] for evidence in weather["screen_evidence"]] == [
    OBSERVATION["note"]
], weather
assert any(
    weather["id"] in line.get("items", []) and line["command"] == 2
    for scene in observed["scenes"].values()
    for line in scene["lines"]
    if line["source"] == WEATHER["_original"]
), observed["scenes"]
# A reviewer judges its own items in place; observing one would reopen it.
try:
    qa.accept_result(
        task,
        result_path(
            "own-line",
            {
                **deep_result(row, {}),
                "observations": [
                    {
                        **OBSERVATION,
                        "identity": bundle_of(row)["items"][0]["identities"][0],
                    }
                ],
            },
        ),
    )
except qa.QAResultError as error:
    assert "own lines" in str(error), error
else:
    raise AssertionError("An observation reopened the reviewer's own item.")
# The coordinator relays an observation on the shared line's occurrence in the
# declined scene, which stays out of deep review although the same text was
# screened in another scene.
FOREST_NOTE = "Reads as an order in the dark forest."
qa.record_observation(task, "coordinator", FOREST + "/3", ["voice"], FOREST_NOTE)
# A correction that would trip the post-apply regression is refused when it
# is submitted, so it can never reach findings or roll back an apply.
try:
    qa.accept_result(
        task,
        result_path(
            "wrong-number",
            deep_result(row, {STRATUM["_original"]: "Rest on Stratum 2"}),
        ),
    )
except qa.QAResultError as error:
    assert "visible-number-mismatch" in str(error), error
else:
    raise AssertionError("A correction that changes a number was accepted.")
# A Show Text fix's nameplate is checked the same way: one copied from the
# source's Japanese headers would roll back the whole apply.
try:
    qa.accept_result(
        task,
        result_path("japanese-name", deep_result(row, {}, header_name="店主")),
    )
except qa.QAResultError as error:
    assert "source-language-residue" in str(error), error
else:
    raise AssertionError("A Show Text fix with a Japanese nameplate was accepted.")
# A correction is rewrapped to its message's portrait width before its rows
# count, and this one needs a fourth row.
try:
    qa.accept_result(
        task,
        result_path(
            "too-tall",
            deep_result(
                row,
                {
                    STRATUM["_original"]: "Let us rest here on Stratum 1 for a while. "
                    "The long climb left every one of us tired, hungry and sore from "
                    "all the fighting, so nobody should argue."
                },
            ),
        ),
    )
except qa.QAResultError as error:
    assert "needs 4 rows; a message window shows 3" in str(error), error
else:
    raise AssertionError("A correction taller than its message window was accepted.")
# An ordinal word stands for the source's number.
qa.accept_result(
    task,
    result_path(
        "ordinal",
        deep_result(
            row,
            {
                STRATUM["_original"]: "Rest on the First Stratum",
                AROUSAL["_original"]: "The arousal won't stop.",
                # The entry's attack is 8, so the description may say so.
                SWORD: "A sword with Attack +8",
            },
        ),
    ),
)
# The declined item takes its scene to its own bundle, and only the reviewer
# on another helper that claims it reads that scene in context.
(split,) = [
    row
    for row in json.loads((task / "checkpoint.json").read_text())["deep"]["bundles"]
    if row.get("declined_by")
]
assert "## SCENE S1" in qa.render_bundle(task, split["id"])
scene = "Map001.json#/events/1/pages/0/list"
try:
    qa.context_view(task, scene, worker="deep-a")
except ValueError as error:
    assert "declined" in str(error), error
else:
    raise AssertionError("The context view showed a declined deep item's scene.")
qa.next_bundle(task, "deep-b", split["id"], helper="other")
assert "朝だ" in qa.context_view(task, scene, worker="deep-b")
qa.release_bundle(task, split["id"])
# The re-screened line opened deep review once its follow-up was screened,
# without its occurrence in the declined scene.
row = qa.next_bundle(task, "deep-a")
(item,) = bundle_of(row)["items"]
assert [identity.split("/pages")[0] for identity in item["identities"]] == [
    "Map001.json#/events/3"
], item
qa.accept_result(
    task,
    result_path(
        row["id"],
        deep_result(row, {FOREST_EXIT["_original"]: "Let's leave the forest."}),
    ),
)
assert qa.next_bundle(task, "deep-a") is None
# With no other reviewer for the declined deep item, finalize reports it as
# not reviewed only when asked to.
try:
    qa.finalize(task)
except ValueError as error:
    assert "--skip-declined" in str(error), error
else:
    raise AssertionError("Finalize skipped a declined bundle silently.")
state = qa.finalize(task, skip_declined=True)
# The sweep rule found the other dialogue lines with the word, not the label;
# its reviewer accepts one and declines the other, which a reviewer on another
# helper rejects: a sentence start keeps its capital.
assert state["stage"] == "sweep", state
assert FOREST_NOTE not in {
    evidence["note"]
    for row in checkpoint()["deep"]["bundles"]
    for item in bundle_of(row)["items"]
    for evidence in item.get("screen_evidence") or []
}
# A worker that stops answering loses its bundle to the next idle one.
workers.STALL_MINIMUM_SECONDS = 0
stalled = qa.next_bundle(task, "sweep-slow")
row = qa.next_bundle(task, "sweep-a")
workers.STALL_MINIMUM_SECONDS = 20 * 60
assert row["id"] == stalled["id"] and row["reassigned_from"] == "sweep-slow", row
(family,) = bundle_of(row)["items"]
assert sorted(row["current"] for row in family["candidates"]) == [
    "Arousal!",
    "The Arousal is building…",
], family


def sweep(row, rejected=(), declined=()):
    (family,) = bundle_of(row)["items"]
    qa.accept_result(
        task,
        result_path(
            row["id"],
            {
                "schema": qa.SWEEP_RESULT_SCHEMA,
                "bundle_id": row["id"],
                "bundle_sha256": row["sha256"],
                "reviews": [
                    {
                        "id": family["id"],
                        "rejected": [
                            candidate["id"]
                            for candidate in family["candidates"]
                            if candidate["current"] in rejected
                        ],
                        "note": "A sentence start keeps its capital."
                        if rejected
                        else "",
                    }
                ],
                "declined": [
                    {"id": candidate["id"], "reason": "Not judged."}
                    for candidate in family["candidates"]
                    if candidate["current"] in declined
                ],
            },
        ),
    )


sweep(row, declined={"Arousal!"})
row = qa.next_bundle(task, "sweep-b", helper="other")
assert [
    candidate["current"] for candidate in bundle_of(row)["items"][0]["candidates"]
] == ["Arousal!"], row
sweep(row, rejected={"Arousal!"})
qa.record_decision(
    task,
    "stratum names",
    "Strata are ordinal titles",
    "deep-a",
    source="第1層",
    translation="First Stratum",
)
# With nothing left to sweep, advance opens the editorial stage as next does.
state = qa.advance(task)
assert state["stage"] == "editorial", state


def editorial(row, verdicts, observations=()):
    reviews = []
    for item in bundle_of(row)["items"]:
        verdict, replacement = verdicts.get(item["finding"]["source"], ("accept", None))
        reviews.append(
            {
                "id": item["id"],
                "verdict": verdict,
                "note": "Checked."
                if verdict != "accept" or item.get("conflicts")
                else "",
                **({"replacement": replacement} if replacement else {}),
            }
        )
    qa.accept_result(
        task,
        result_path(
            row["id"],
            {
                "schema": qa.EDITORIAL_RESULT_SCHEMA,
                "bundle_id": row["id"],
                "bundle_sha256": row["sha256"],
                "reviews": reviews,
                "observations": list(observations),
            },
        ),
    )
    return bundle_of(row)


# The author of a voice correction, and of its sweep, never confirms it. A
# bundle holds the corrections of one set of authors, so the sweep's reviewer
# still confirms what only the deep reviewer wrote.
rows = json.loads((task / "checkpoint.json").read_text())["editorial"]["bundles"]
assert [row["authors"] for row in rows] == [["deep-a"], ["deep-a", "sweep-a"], []], rows
judged = rows[1]
state = qa.status(task)
assert state["claimable"] == 3, state
assert state["waiting"].endswith(
    f"only some reviewers that ran may claim with next ({rows[0]['id']}, {judged['id']})"
), state
assert qa.next_bundle(task, "sweep-a", rows[0]["id"])["id"] == rows[0]["id"]
qa.release_bundle(task, rows[0]["id"])
# A worker sees a decision recorded since its last bundle once, with the
# bundle it claims next.
text = qa.claim(task, "deep-a")
assert not text.startswith(f"BUNDLE {judged['id']} "), text
assert text.endswith(
    "## DECISIONS recorded since your last bundle\n"
    "- stratum names: Strata are ordinal titles (第1層 = First Stratum)\n"
), text
assert "## DECISIONS" not in qa.claim(task, "deep-a")
qa.release_bundle(task, next(row["id"] for row in rows if not row["authors"]))
try:
    qa.next_bundle(task, "deep-a", judged["id"])
except ValueError as error:
    assert "independent" in str(error), error
else:
    raise AssertionError("A correction's author claimed its editorial pass.")
# Advance names what holds the stage rather than leaving it silently.
try:
    qa.advance(task)
except ValueError as error:
    assert str(error).startswith("The editorial stage waits for 3 bundles: "), error
    assert judged["id"] in str(error), error
else:
    raise AssertionError("Advance passed over the waiting editorial bundles.")
# A revision that breaks the recorded decision comes back in a second round,
# which next opens by itself once the first is reviewed.
row = qa.next_bundle(task, "editor-a")
while row and row.get("round", 1) == 1:
    editorial(row, {STRATUM["_original"]: ("revise", "Rest on the first stratum")})
    row = qa.next_bundle(task, "editor-a")
assert qa.status(task)["editorial"]["round"] == 2
# The reviewers convince the coordinator instead: the decision changes and
# the second round accepts the revision, which then stands.
qa.record_decision(
    task,
    "stratum names",
    "Strata are ordinal titles",
    "deep-a",
    source="第1層",
    translation="first stratum",
)
# The editor also notices a defect in a line no finding touches.
(second,) = editorial(
    row,
    {},
    [
        {
            "identity": "Map001.json#/events/1/pages/0/list/4",
            "categories": ["fluency"],
            "note": "A bare fragment where Arina boasts.",
        }
    ],
)["items"]
assert any("decision" in conflict["key"] for conflict in second["conflicts"]), second
# The coordinator relays another reviewer's report on a line already corrected.
qa.record_observation(
    task,
    "coordinator",
    "Map001.json#/events/1/pages/0/list/11",
    ["voice"],
    "The urge reads as a gauge here too.",
)
# And one on the owner's greeting, whose header an earlier review fixed.
welcome_at = next(
    item["identities"][0]
    for bundle in map(bundle_of, checkpoint()["deep"]["bundles"])
    for item in bundle["items"]
    if item["source"] == WELCOME["_original"]
)
qa.record_observation(
    task, "coordinator", welcome_at, ["voice"], "The owner would not say -chan."
)
# They open a follow-up deep round before QA completes, which status names.
row = qa.next_bundle(task, "deep-a")
state = qa.status(task)
assert state["stage"] == "deep", state
assert state["follow_up"] == {"after": "editorial", "observations": 3}, state
assert sorted(item["source"] for item in bundle_of(row)["items"]) == sorted(
    [POWER["_original"], AROUSAL["_original"], WELCOME["_original"]]
), bundle_of(row)
# The greeting comes back with its earlier review's header fix, which its
# reviewer reads.
(welcome,) = [
    item for item in bundle_of(row)["items"] if item["source"] == WELCOME["_original"]
]
assert welcome["prior_review"]["source_fix"]["identity"] == welcome_at, welcome
assert f"earlier Show Text fix of {welcome_at}: Owner · owner 0" in qa.render_bundle(
    task, row["id"]
)
followed = deep_result(
    row,
    {
        POWER[
            "_original"
        ]: "My power, at a full 100%, is more than enough to beat anyone!"
    },
    declined={AROUSAL["_original"]},
)
(greeting,) = [
    review for review in followed["reviews"] if review["id"] == welcome["id"]
]
header_fix = greeting["source_fix"]
# A review that corrects only the text would drop that fix unsaid; it once
# shipped the wrong speaker.
greeting.update(
    category="voice",
    correction="Welcome, Arina.",
    apply_identities=[],
    source_fix=None,
    summary="The owner speaks, in their own box, without -chan.",
    editorial_basis={
        "defect": "A shop owner greeting a stranger uses no -chan.",
        "source_support": "The scene shows they have just met.",
        "not_preference": True,
    },
)
try:
    qa.accept_result(task, result_path("dropped-header", followed))
except qa.QAResultError as error:
    assert "fixed the Show Text header" in str(error), error
else:
    raise AssertionError("A review dropped the earlier Show Text fix unsaid.")
# One review carries both, the fix naming its occurrence itself.
greeting["source_fix"] = {**header_fix, "identity": welcome_at}
qa.accept_result(task, result_path(row["id"], followed))
# Nobody reviews the corrected line again, so its earlier review stands.
(waiting,) = [
    row
    for row in json.loads((task / "checkpoint.json").read_text())["deep"]["bundles"]
    if row["status"] == "pending"
]
row = qa.next_bundle(task, "deep-b", waiting["id"])
qa.accept_result(
    task,
    result_path(row["id"], deep_result(row, {}, declined={AROUSAL["_original"]})),
)
# Only the corrections get an editorial round, the greeting's text among
# them; earlier verdicts, its header fix's too, stand.
edited = []
for _round in range(2):
    row = qa.next_bundle(task, "editor-a")
    edited += [item["finding"] for item in bundle_of(row)["items"]]
    editorial(row, {})
assert sorted(finding["source"] for finding in edited) == sorted(
    [POWER["_original"], WELCOME["_original"]]
), edited
# With nothing left to review, next completes QA and the engine has timed it.
# The check whose reviewer declined its line is done, though it compared none.
assert qa.next_bundle(task, "editor-a") is None
state = qa.status(task)
assert state["stage"] == "complete", state
# The follow-up round is over, and the declined deep bundles set aside count
# apart from those reviewed.
assert "follow_up" not in state and state["deep"]["bundles_set_aside"] == 2, state
assert (
    not any(state["estimate"]["remaining"].values())
    and state["estimate"]["eta_seconds"] == 0
    and "editor-a" in state["estimate"]["workers"]
), state["estimate"]
findings = json.loads((task / "findings.json").read_text(encoding="utf-8"))
# Automatic lint families combine into one correction, also in the declined
# scene; the reviewed fix the reviewer rejected is left out.
assert sorted(row["correction"] for row in findings["findings"]) == [
    "A dark forest…♥ Stay close.",
    "A sword with Attack +8",
    "Ah…♥ Amazing",
    "Let's leave the forest.",
    # Wider than Arina's portrait message, so it is rewrapped there.
    "My power, at a full 100%,\nis more than enough to beat anyone!",
    "Owner · owner 0",
    "Rest on the first stratum",
    "The arousal is building…",
    "The arousal won't stop.",
    "Welcome, Arina.",
], findings["findings"]


def untranslated_sources():
    document = json.loads((task / "findings.json").read_text(encoding="utf-8"))
    return [
        row.get("plugin") or row["file"]
        for row in document["not_translated"]["sources"]
    ]


# Preparing again keeps the review and reads what was never translated again:
# the prompt now holds the text the plugin task keeps, which leaves its plugin
# out of the report and the findings.
review = (task / "checkpoint.json").read_bytes()
plugins = game / "js/plugins.js"
plugins.write_text(
    plugins.read_text(encoding="utf-8").replace("スキップしますか？", "スキップする？"),
    encoding="utf-8",
)
again, state = qa.prepare_task(
    game,
    data,
    "release",
    storage,
    screen_item_limit=3,
    fit={"widths": {"messageRows": 3}},
    kept=kept,
)
assert again == task and state["stage"] == "complete", state
assert (task / "checkpoint.json").read_bytes() == review
assert state["not_translated"] == {"total": 2, "may_show": 1}, state["not_translated"]
assert untranslated_sources() == ["Map001.json", "Synopsis.json"]
# Between preparations the report follows the plugin task's decisions from the
# settings it recorded: without its decision on the prompt, the prompt is
# listed again.
qa.refresh_kept(task, kept[:2])
assert qa.status(task)["not_translated"] == {"total": 3, "may_show": 2}
assert untranslated_sources() == ["Map001.json", "Prompt", "Synopsis.json"]
# Source fixes go through the same correction map, apply and regression the
# app runs on its disposable copy; this game is the test's own copy.
# The user chose the open question's proposal, so it applies too.
(question,) = findings["uncertain_playtests"]
assert question["summary"].startswith("Whether the owner knows Arina"), question
assert question["source"] == "よく来たね、アリナちゃん" and question["places"] == 1, (
    question
)
inventory = json.loads((task / "inventory.json").read_text(encoding="utf-8"))


def apply(document):
    return qa.apply_loaded_correction_map(
        task,
        json.loads((task / "task.json").read_text(encoding="utf-8")),
        document,
        inventory,
        dry_run_name="dry-run.json",
        regression_name="regression.json",
    )["valid"]


assert apply(
    qa.correction_map(
        task, [row["id"] for row in findings["findings"]], [question["id"]]
    )
)


def message(source):
    commands = json.loads((data / "Map001.json").read_text())["events"][1]["pages"][0]
    return next(
        command["parameters"][0]
        for command in commands["list"]
        if command.get("_original") == source
    )


assert message("よく来たね、アリナちゃん") == "Welcome back."
# The greeting's text correction applied beside its header fix (below).
assert message(WELCOME["_original"]) == "Welcome, Arina."
assert qa.game_text(data, "release") == qa.text_digest(
    qa.build_manifest(data, "release")
)
# The correction of the re-screened line applies only outside the declined scene.
assert [
    command["parameters"][0]
    for event in json.loads((data / "Map001.json").read_text())["events"][2:]
    for command in event["pages"][0]["list"]
    if command.get("_original") == FOREST_EXIT["_original"]
] == ["Let's get out of the forest.", "Let's leave the forest."]
# The declined scene still gets its automatic lint fix.
assert json.loads((data / "Map001.json").read_text())["events"][2]["pages"][0]["list"][
    1
]["parameters"] == ["A dark forest…♥ Stay close."]
# Undoing one correction puts its line back and leaves the rest.
stratum = next(
    row["id"] for row in findings["findings"] if row["source"] == STRATUM["_original"]
)
assert apply(qa.correction_map(task, [stratum], undo=True))
assert message(STRATUM["_original"]) == "Rest on Stratum 1"
assert message(AROUSAL["_original"]) == "The arousal won't stop."
headers = [
    command["parameters"]
    for command in json.loads((data / "Map001.json").read_text())["events"][1]["pages"][
        0
    ]["list"]
    if command["code"] == 101
]
assert ["owner", 0, 0, 2, "Owner"] in headers[2:], headers


def owner_headers(findings):
    """How many headers show the owner once *findings* are undone, then
    applied again."""
    counts = []
    for undo in (True, False):
        assert apply(qa.correction_map(task, findings, undo=undo))
        counts.append(
            sum(
                command["parameters"] == ["owner", 0, 0, 2, "Owner"]
                for command in json.loads((data / "Map001.json").read_text())["events"][
                    1
                ]["pages"][0]["list"]
            )
        )
    return counts


# Two findings that fix one header the same way, each from another line of its
# message, write it once: the second would find the header the first left.
report = task / "findings.json"
reported = report.read_bytes()
header_fix = next(
    row for row in json.loads(reported)["findings"] if row["kind"] == "show-text"
)
lines = {record["identity"]: record for record in inventory["records"]}
other_line = next(
    identity
    for identity, record in lines.items()
    if record["source"] == AROUSAL["_original"]
)
assert (
    qa_records._show_text_header(lines[other_line], data, lines)[0]
    == header_fix["pointer"]
)
twin = {**header_fix, "id": "header-twin", "line_identity": other_line}


def report_with(finding):
    document = json.loads(reported)
    document["findings"].append(finding)
    report.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return [header_fix["id"], finding["id"]]


assert owner_headers(report_with(twin)) == [1, 2]
# Two that disagree about the header are refused, neither left out.
try:
    qa.correction_map(
        task, report_with({**twin, "parameters": ["owner", 1, 0, 2, "Owner"]})
    )
except ValueError as error:
    assert "conflicting corrections" in str(error), error
else:
    raise AssertionError("Two different fixes of one header made one map.")
report.write_bytes(reported)


def resigned(document, operation):
    """*document* with only *operation*, checksummed again."""
    document = {**document, "operations": [operation]}
    del document["content_sha256"]
    document["content_sha256"] = qa_schema._sha256(qa_schema._canonical_bytes(document))
    return document


# A name put on a header that had none has no nameplate to check against, so
# it is read for Japanese alone, and the apply rolls back naming its finding.
owner = next(row["id"] for row in findings["findings"] if row["kind"] == "show-text")
# The undo's operation, from the applied header, applied as a fix.
named = qa.correction_map(task, [owner], undo=True)
del named["mode"]
(operation,) = named["operations"]
operation = {
    **operation,
    "identity": "",
    "replacement": [*operation["replacement"][:4], "店主"],
}
try:
    apply(resigned(named, operation))
except qa.RegressionError as error:
    assert error.failed == {owner: "introduces source-language-residue"}, error
else:
    raise AssertionError("A Japanese name on a header without one was applied.")
# A message the game no longer holds is refused, not a crash.
try:
    qa_records._show_text_header(
        {
            "file": "Map001.json",
            "source_pointer": "/events/1/pages/0/list/99/_original",
        },
        data,
        {},
    )
except qa.QAResultError as error:
    assert "no longer holds" in str(error), error
else:
    raise AssertionError("A message past the end of its list found a header.")
# Undoing a fix puts back the name the header held when reviewed, translated
# or not, so it applies, and so does the fix after it.
assert apply(resigned({**named, "mode": "undo"}, operation))
assert operation["replacement"] in [
    command["parameters"]
    for command in json.loads((data / "Map001.json").read_text())["events"][1]["pages"][
        0
    ]["list"]
]
assert apply(
    resigned(
        named,
        {
            **operation,
            "expected": operation["replacement"],
            "replacement": operation["expected"],
        },
    )
)
assert qa.status(task)["screen"]["lint"] == {"accepted": 1, "total": 1, "declined": 0}
# The declined scene and items are a coverage gap, reported once with their
# reasons.
assert [item["reasons"] for item in findings["declined"]] == [
    ["Outside what this reviewer reviews.", "Also declined."],
    ["Not reviewed."],
    ["Not reviewed.", "Not reviewed."],
], findings["declined"]
# Only the shared line's occurrence in that scene goes unreviewed.
assert sorted(
    (row["source"], row["identity"].split("/pages")[0])
    for row in findings["not_reviewed"]
) == [
    ("ここは暗い森だ…っ♥離れないで", "Map001.json#/events/2"),
    ("朝だ", "Map001.json#/events/1"),
    ("案内人", "Map001.json#/events/2"),
    ("森の奥へ", "Map001.json#/events/2"),
    ("森を抜けよう", "Map001.json#/events/2"),
], findings["not_reviewed"]
# Japanese never translated is its own gap, never a passing count: each file
# or plugin with whether players can reach it, those that may show first.
untranslated = findings["not_translated"]
assert "never translated" in untranslated["reason"], untranslated
assert [
    (row["kind"], row.get("plugin") or row["file"], row["count"], row.get("reach"))
    for row in untranslated["sources"]
] == [
    ("data", "Map001.json", 1, None),
    ("plugin", "Prompt", 1, "unknown"),
    ("custom", "Synopsis.json", 1, "unread"),
], untranslated["sources"]
# A finished task keeps its results through any update: under another rules
# version it reads as it stood and its findings still apply, while Undo still
# needs the game to hold what the apply wrote.
qa_storage.QA_RULES_VERSION = qa_prepare.QA_RULES_VERSION = qa.QA_RULES_VERSION + 1
assert not qa.status(task)["rules_changed"]
try:
    apply(qa.correction_map(task, [stratum], undo=True))
except ValueError as error:
    assert "Expected value changed" in str(error), error
else:
    raise AssertionError("A correction no longer in the game was undone.")
assert apply(qa.correction_map(task, [stratum]))
assert message(STRATUM["_original"]) == "Rest on the first stratum"
# A task prepared before tasks recorded Line widths has no layout, and its
# corrections still undo and apply, unfitted.
task_file = task / "task.json"
recorded = task_file.read_bytes()
task_file.write_text(
    json.dumps(
        {
            key: value
            for key, value in json.loads(recorded).items()
            if key not in {"layout", "rules_version"}
        }
    ),
    encoding="utf-8",
)
assert apply(qa.correction_map(task, [stratum], undo=True))
assert message(STRATUM["_original"]) == "Rest on Stratum 1"
assert apply(qa.correction_map(task, [stratum]))
assert message(STRATUM["_original"]) == "Rest on the first stratum"
task_file.write_bytes(recorded)
qa_storage.QA_RULES_VERSION = qa_prepare.QA_RULES_VERSION = qa.QA_RULES_VERSION

# Database checks send what reviewers read apart to deep review with their
# evidence: two skills that show one name, an MZ state message that prints
# without its subject, and a description its help window cuts off even
# wrapped to the Line widths.
checks_game = temporary / "checks-game"
FIRE = "敵全体に大きな火属性ダメージを与え、3ターン燃焼させる。"
# Text variables as translation writes them: MV/MZ's template literal and VX
# Ace's Ruby string. The nickname interpolates the hero's name, shows the
# ${name} of a quoted source as text, and opens a name window. Reviewers
# leave the rumor as a question without a proposal.
NICKNAME, GREETING, RUMOR = (
    "${hero}が${name}を村の老人のあだ名で呼ぶ\\\\nc<アリス>",
    "\\\\C[2]村人\\\\C[0]の挨拶",
    "\\\\C[1]噂\\\\C[0]の真相",
)
VARIABLES = [
    "`${hero}'s \\${name} \\`nickname\\`\\\\nc<Alice>`",
    '"\\\\C[2]Villager\\\\C[0]\'s greeting"',
    "`The \\`truth\\` of the \\\\C[1]rumor\\\\C[0]`",
]
(checks_game / "data").mkdir(parents=True)
(checks_game / "js").mkdir()
(checks_game / "js/rmmz_core.js").write_text("")
for name, value in {
    "Skills.json": [
        None,
        {"id": 1, "name": "Sweeping Slash", "_original": {"name": "払い斬り"}},
        {"id": 2, "name": "Sweeping Slash", "_original": {"name": "薙ぎ払い"}},
        {
            "id": 3,
            "name": "Inferno",
            "description": "Deals heavy fire damage to every enemy and burns "
            "them for three turns.",
            "_original": {"name": "業火", "description": FIRE},
        },
    ],
    "States.json": [
        None,
        {
            "id": 1,
            "name": "Illusion",
            "message4": "was freed from the Illusion.",
            "_original": {"name": "幻惑", "message4": "の幻惑が解けた"},
        },
    ],
    "Map001.json": {
        "events": [
            None,
            {
                "id": 1,
                "pages": [
                    page(
                        *(
                            {
                                "code": 122,
                                "indent": 0,
                                "parameters": [4, 4, 0, 4, operand],
                                "_original": source,
                            }
                            for source, operand in zip(
                                (NICKNAME, GREETING, RUMOR), VARIABLES
                            )
                        )
                    )
                ],
            },
        ]
    },
}.items():
    (checks_game / "data" / name).write_text(
        json.dumps(value, ensure_ascii=False), encoding="utf-8"
    )
# A scene that gives Mina, Female in the glossary, a "his", and spells out a
# word its source masks. Text QA's rules send both to deep review.
SLIP, MASK = "ミナは剣を抜いた。", "ま〇こが疼く…"
HEADER = {"code": 101, "indent": 0, "parameters": ["", 0, 0, 2, ""]}
(checks_game / "data/Map002.json").write_text(
    json.dumps(
        {
            "events": [
                None,
                {
                    "id": 1,
                    "pages": [
                        page(
                            HEADER,
                            line(SLIP, "Mina drew his sword."),
                            HEADER,
                            line(MASK, "My pussy aches..."),
                        )
                    ],
                },
            ]
        },
        ensure_ascii=False,
    ),
    encoding="utf-8",
)
(checks_game / ".dazedtl").mkdir()
(checks_game / ".dazedtl/glossary.txt").write_text(
    "# Characters\nミナ (Mina) - Female\n", encoding="utf-8"
)
CHECK_WIDTHS = {"width": 60, "faceWidth": 50, "listWidth": 30, "noteWidth": 30}


def prepare_checks(widths):
    return qa.prepare_task(
        checks_game,
        checks_game / "data",
        "release",
        temporary / "checks-storage",
        fit={"widths": widths},
    )[0]


def forced(task):
    """The Japanese of each line deep review takes, with its reasons."""
    sources = {
        cluster["representative"]: cluster["source"]
        for cluster in json.loads((task / "inventory.json").read_text())["clusters"]
    }
    return {
        sources[identity]: candidate["reasons"]
        for identity, candidate in json.loads((task / "checkpoint.json").read_text())[
            "deep"
        ]["candidate_reasons"].items()
    }


checked = prepare_checks(CHECK_WIDTHS)
reasons = forced(checked)
assert reasons == {
    "払い斬り": ["name-collision"],
    "薙ぎ払い": ["name-collision"],
    "の幻惑が解けた": ["battler-name"],
    FIRE: ["text-fit"],
    SLIP: ["gender-pronoun"],
    MASK: ["censor-mask-mismatch"],
}, reasons
for worker in ("screen-a", "screen-b"):
    row = qa.next_bundle(checked, worker)
    assert row["id"].startswith("screen"), row
    qa.accept_result(checked, screen(row, {NICKNAME, GREETING, RUMOR}))
row = qa.next_bundle(checked, "deep-a")
items = {item["source"]: item for item in bundle_of(row)["items"]}
assert set(items) == {
    "払い斬り",
    "薙ぎ払い",
    "の幻惑が解けた",
    FIRE,
    NICKNAME,
    GREETING,
    RUMOR,
    SLIP,
    MASK,
}, items
assert items[SLIP]["checks"] == [
    {
        "check": "gender-pronoun",
        "note": 'The glossary gives Mina as Female, and "his" follows the name '
        "before any other name does.",
    }
], items
assert items[MASK]["deep_reasons"] == ["censor-mask-mismatch"], items
assert items[FIRE]["checks"] == [
    {
        "check": "text-fit",
        "note": "Wrapped to the game's Line widths, this text needs 3 rows; "
        "its window shows 2.",
    }
], items
assert items["払い斬り"]["deep_reasons"] == ["name-collision"], items
assert "Skills.json 2 薙ぎ払い" in items["払い斬り"]["checks"][0]["note"], items
assert items["の幻惑が解けた"]["checks"][0]["check"] == "battler-name", items
assert "check battler-name: RPG Maker MZ" in qa.render_bundle(checked, row["id"])


# The MZ message may gain the %1 its source forgot, as a battler-name source
# fix and nothing else: not as a plain correction, with another code, or on a
# text that is no battle message.
def checked_deep(name, fixes):
    reviews = [
        {
            "id": item["id"],
            "disposition": "clean",
            "severity": None,
            "category": "",
            "family_key": "",
            "motif_ids": [],
            "evidence": "Checked against the source.",
            "correction": None,
            "apply_identities": [],
            **fixes.get(source, {}),
        }
        for source, item in items.items()
    ]
    return result_path(
        name,
        {
            "schema": qa.DEEP_RESULT_SCHEMA,
            "bundle_id": row["id"],
            "bundle_sha256": row["sha256"],
            "reviews": reviews,
        },
    )


fix = {
    "disposition": "actionable",
    "severity": "medium",
    "category": "runtime",
    "summary": "The message leaves out who was freed.",
    "correction": "%1 was freed from the Illusion.",
    "source_fix": {"kind": "battler-name"},
}
# Corrections of the text variables, written as English holds them: a
# backtick, ${...}, quote marks, #{...} and message codes with one backslash.
variable_fixes = {
    source: {**fix, "category": "meaning", "source_fix": None, "correction": text}
    for source, text in (
        (
            NICKNAME,
            "${hero} calls the old villager by the `nickname` ${name}\\nc<Alice>",
        ),
        (GREETING, '\\C[2]Villager\\C[0] says "hi" #{name}'),
    )
}


def nickname(text):
    return {NICKNAME: {**variable_fixes[NICKNAME], "correction": text}}


for name, fixes, refusal in (
    # A correction that differs only by escapes changes nothing.
    (
        "unescaped",
        nickname("${hero}'s ${name} `nickname`\\nc<Alice>"),
        "matches the current text",
    ),
    # Written as "\n", a break before "<" would open a name window.
    ("break", nickname("${hero} and the\n<old> villager\\nc<Alice>"), "name code"),
    ("name-window", nickname("${hero}'s nickname"), "runtime-token"),
    ("plain", {"の幻惑が解けた": {**fix, "source_fix": None}}, "runtime-token"),
    (
        "other-code",
        {"の幻惑が解けた": {**fix, "correction": "%2 was freed from the Illusion."}},
        "adds the one %1",
    ),
    ("name", {"払い斬り": {**fix, "correction": "%1 Sweeping Slash"}}, "check offers"),
    # The user reads one plain sentence, so a reviewer's notes go to evidence.
    (
        "wordy",
        {"の幻惑が解けた": {**fix, "summary": "Segment 1 holds \\C[2] and %1. " * 4}},
        "one plain sentence of at most 120 characters",
    ),
    # A question the user could only answer by keeping the line asks nobody:
    # the reviewer proposes the fix or reports the line as not corrected.
    (
        "no-proposal",
        {
            RUMOR: {
                "disposition": "uncertain-playtest",
                "summary": "Whether the rumor is named yet depends on the route.",
                "evidence": "Route-dependent.",
            }
        },
        "or when no correction passes apply's checks, give disposition not-corrected",
    ),
):
    try:
        qa.accept_result(checked, checked_deep(name, fixes))
    except qa.QAResultError as error:
        assert refusal in str(error), error
    else:
        raise AssertionError(f"The {name} correction was accepted.")
qa.accept_result(
    checked,
    checked_deep(
        "battler-name",
        {
            "の幻惑が解けた": fix,
            **variable_fixes,
            RUMOR: {
                "disposition": "not-corrected",
                "summary": "The rumor's name is missing.",
                "evidence": "The rumor's name needs a code no correction may add.",
            },
        },
    ),
)
assert qa.finalize(checked)["stage"] == "editorial"
row = qa.next_bundle(checked, "editor-a")
qa.accept_result(
    checked,
    result_path(
        row["id"],
        {
            "schema": qa.EDITORIAL_RESULT_SCHEMA,
            "bundle_id": row["id"],
            "bundle_sha256": row["sha256"],
            "reviews": [
                {"id": item["id"], "verdict": "accept", "note": ""}
                for item in bundle_of(row)["items"]
            ],
        },
    ),
)
assert qa.next_bundle(checked, "editor-a") is None
findings = json.loads((checked / "findings.json").read_text())["findings"]
(finding,) = [row for row in findings if row["source"] == "の幻惑が解けた"]
assert finding["source_fix"] == "battler-name", finding
# Findings keep the text variables' corrections as their reviewers wrote
# them. The game gets each escaped once, as translation writes the string, so
# none ends early or interpolates except where the game's text runs (the
# hero's name still shows, while ${name} stays text), and wrapped to the list
# width as the fitter wraps it.
corrections = {row["source"]: row["correction"] for row in findings}
assert {source: corrections[source] for source in variable_fixes} == {
    source: review["correction"] for source, review in variable_fixes.items()
}, corrections
WRITTEN = {
    NICKNAME: "${hero} calls the old villager\\nby the \\`nickname\\`"
    " \\${name}\\\\nc<Alice>",
    GREETING: '\\\\C[2]Villager\\\\C[0] says \\"hi\\" \\#{name}',
}
# The Text QA page shows a text variable's Japanese, current text and
# correction in one form, as they read, so escapes are no change: the first
# two without the script string's escapes, and the correction as the game
# gets it, wrapped to the list width.
as_read = {row["source"]: row.get("shown") for row in findings}
assert as_read == {
    "の幻惑が解けた": None,
    NICKNAME: {
        "source": "${hero}が${name}を村の老人のあだ名で呼ぶ\\nc<アリス>",
        "current": "${hero}'s ${name} `nickname`\\nc<Alice>",
        "correction": "${hero} calls the old villager\nby the `nickname`"
        " ${name}\\nc<Alice>",
    },
    GREETING: {
        "source": "\\C[2]村人\\C[0]の挨拶",
        "current": "\\C[2]Villager\\C[0]'s greeting",
        "correction": '\\C[2]Villager\\C[0] says "hi" #{name}',
    },
}, as_read
for original, quote in ((NICKNAME, "`"), (GREETING, '"')):
    assert as_read[original]["correction"] == script_strings.text(
        WRITTEN[original], quote
    ), original
# A line reported as not corrected reads the same way, and asks nothing.
report = json.loads((checked / "findings.json").read_text())
assert report["uncertain_playtests"] == [], report["uncertain_playtests"]
(question,) = report["not_corrected"]
assert question["shown"] == {
    "source": "\\C[1]噂\\C[0]の真相",
    "current": "The `truth` of the \\C[1]rumor\\C[0]",
}, question


def message4():
    return json.loads((checks_game / "data/States.json").read_text())[1]["message4"]


def variables():
    commands = json.loads((checks_game / "data/Map001.json").read_text())["events"][1]
    return [command["parameters"][4] for command in commands["pages"][0]["list"][:2]]


# Apply and undo pass the regression, which allows only that one %1, and
# write the text variables' corrections between their own quote marks.
for undo, expected, written in (
    (
        False,
        fix["correction"],
        [f"`{WRITTEN[NICKNAME]}`", f'"{WRITTEN[GREETING]}"'],
    ),
    (True, "was freed from the Illusion.", VARIABLES[:2]),
):
    assert qa.apply_loaded_correction_map(
        checked,
        json.loads((checked / "task.json").read_text(encoding="utf-8")),
        qa.correction_map(checked, [row["id"] for row in findings], undo=undo),
        json.loads((checked / "inventory.json").read_text(encoding="utf-8")),
        dry_run_name="dry-run.json",
        regression_name="regression.json",
    )["valid"]
    assert message4() == expected, message4()
    assert variables() == written, variables()
# Once the corrections are in, a later task leaves out what deep review
# settled for the same text, including the help text it kept and the text
# variables as written, while the Line widths are the same; under narrower
# ones that help text is a check again.
assert qa.apply_loaded_correction_map(
    checked,
    json.loads((checked / "task.json").read_text(encoding="utf-8")),
    qa.correction_map(checked, [row["id"] for row in findings]),
    json.loads((checked / "inventory.json").read_text(encoding="utf-8")),
    dry_run_name="dry-run.json",
    regression_name="regression.json",
)["valid"]
assert forced(prepare_checks(CHECK_WIDTHS)) == {}
skills = json.loads((checks_game / "data/Skills.json").read_text(encoding="utf-8"))
skills[3]["name"] = "Hellfire"
(checks_game / "data/Skills.json").write_text(
    json.dumps(skills, ensure_ascii=False), encoding="utf-8"
)
assert forced(prepare_checks({**CHECK_WIDTHS, "width": 56})) == {FIRE: ["text-fit"]}

# A choice's help shows in the message window beside the face of the choice's
# message: help taller than the window is a check, and a correction to it is
# fitted and spread over its comment lines, however many rows it takes.
from util import rpgmaker_qa_manifest, rpgmaker_qa_verify
from util import rpgmaker_rewrap as rewrap

help_data = temporary / "help-game/data"
help_data.mkdir(parents=True)
(help_data / "Map001.json").write_text(
    json.dumps(
        {
            "events": [
                None,
                {
                    "id": 1,
                    "pages": [
                        page(
                            {
                                "code": 101,
                                "indent": 0,
                                "parameters": ["arina", 0, 0, 2],
                            },
                            line("選んで。", "Pick one."),
                            {"code": 102, "indent": 0, "parameters": [["Stay"]]},
                            {"code": 402, "indent": 0, "parameters": [0, "Stay"]},
                            {"code": 108, "indent": 1, "parameters": ["選択肢ヘルプ"]},
                            {
                                **line(
                                    "所要時間:20分",
                                    "Takes about twenty minutes from start to end,",
                                    408,
                                ),
                                "_rows": 2,
                            },
                            {
                                "code": 408,
                                "indent": 1,
                                "parameters": ["so watch it on a first playthrough."],
                            },
                            {"code": 408, "indent": 1, "parameters": ["(1/3)"]},
                        )
                    ],
                },
            ]
        },
        ensure_ascii=False,
    ),
    encoding="utf-8",
)
help_manifest = rpgmaker_qa_manifest.build_manifest(help_data, "release")
help_verified = rpgmaker_qa_verify.verify_manifest(help_data, help_manifest)
assert help_verified["valid"], help_verified
(help_record,) = (
    record for record in help_manifest["records"] if record["event_code"] == 408
)
help_layout = {"widths": {**CHECK_WIDTHS, "faceWidth": 30, "messageRows": 2}}
assert qa._fit_checks(help_manifest, help_layout) == {
    help_record["identity"]: [
        {
            "check": "text-fit",
            "note": "Wrapped to the game's Line widths, this text needs 3 rows; "
            "its window shows 2.",
        }
    ]
}
help_rows = qa._written(
    help_record, "Twenty minutes long, so watch it on your first run.", help_layout
).split("\n")
assert len(help_rows) == 2 and max(map(len, help_rows)) <= 30, help_rows
# A shorter correction leaves the rows it no longer needs empty at the end of
# the comment, past the game's own page number, as translation writes help
# (rpgmaker_blocks.write_help); undone, its text comes back.
help_document = json.loads((help_data / "Map001.json").read_text(encoding="utf-8"))
help_list = help_document["events"][1]["pages"][0]["list"]
help_count = len(help_list)
help_operation = {
    "identity": help_record["identity"],
    "live_pointers": help_record["live_pointers"],
    "live_transform": "identity",
    "expected": help_record["live"],
    "replacement": qa._written(help_record, "Twenty minutes.", help_layout),
    "message": True,
}
for undo in (False, True):
    if undo:
        help_operation["expected"], help_operation["replacement"] = (
            help_operation["replacement"],
            help_operation["expected"],
        )
    for help_pointer, help_value in qa._operation_writes(help_document, help_operation):
        qa._set_pointer(help_document, help_pointer, help_value)
    (help_data / "Map001.json").write_text(
        json.dumps(help_document, ensure_ascii=False), encoding="utf-8"
    )
    (help_after,) = (
        record
        for record in rpgmaker_qa_manifest.build_manifest(help_data, "release")[
            "records"
        ]
        if record["event_code"] == 408
    )
    assert help_after["identity"] == help_record["identity"], help_after
    assert help_after["live"] == help_operation["replacement"], help_after
    assert len(help_list) == help_count, help_list
    if not undo:
        assert [row["parameters"][0] for row in help_list[5:8]] == [
            "Twenty minutes.",
            "(1/3)",
            "",
        ], help_list

# Help translated a Japanese row at a time around the game's own "(1/3)", as
# the scroll-pages game variant holds it, shows in one window: parts that each
# fit but together need more rows than it shows are a check, and a correction
# is refused when the help as a whole would need more rows than the window and
# its current text. Help in one part is checked as before.
pages_event = json.loads(
    (root / "tests/fixtures/game-variants/scroll-pages/variant.json").read_text(
        encoding="utf-8"
    )
)["events"][0]
pages_list = pages_event["pages"][0]["list"]
pages_layout = {"widths": {**CHECK_WIDTHS, "width": 30, "messageRows": 4}}
pages_rows = {
    "所要時間は二十分です。": "Watching the opening takes about twenty minutes from start to end.",
    "初回は見ることを推奨します。": "We strongly recommend watching it all the way through on your first run.",
    "あとで掲示板から見られます。": "You can watch it later from the notice board instead.",
}


def pages_manifest(english):
    for command in pages_list:
        original = command.get(
            "_original", command["parameters"][0] if command["parameters"] else None
        )
        if command["code"] == 408 and original in english:
            command.update(_original=original, _rows=1, parameters=[english[original]])
    # Fitted to the Line widths as Apply writes it.
    pages_document = {"events": [None, {**pages_event, "id": 1}]}
    fitted = rewrap.fit_document(
        pages_document, "Map001.json", rewrap.Layout.from_widths(pages_layout["widths"])
    )
    pages_data = temporary / "pages-game/data"
    pages_data.mkdir(parents=True, exist_ok=True)
    (pages_data / "Map001.json").write_text(
        json.dumps(pages_document, ensure_ascii=False), encoding="utf-8"
    )
    built = rpgmaker_qa_manifest.build_manifest(pages_data, "release")
    assert rpgmaker_qa_verify.verify_manifest(pages_data, built)["valid"]
    return (
        built,
        {
            record["source"]: record
            for record in built["records"]
            if record["event_code"] == 408
        },
        [misfit["reason"] for misfit in fitted.misfits],
    )


pages_built, pages_records, pages_misfits = pages_manifest(pages_rows)
# Line widths finds the same misfit.
assert pages_misfits == ["needs 7 rows; its window shows 4"], pages_misfits
pages_note = (
    "Wrapped to the game's Line widths and shown with the rest of its choice "
    "help, this text needs 7 rows; its window shows 4."
)
assert qa._fit_checks(pages_built, pages_layout) == {
    pages_records[source]["identity"]: [{"check": "text-fit", "note": pages_note}]
    for source in ("所要時間は二十分です。", "初回は見ることを推奨します。")
}, qa._fit_checks(pages_built, pages_layout)
pages_built, pages_records, pages_misfits = pages_manifest(
    {
        "所要時間は二十分です。": "About twenty minutes.",
        "初回は見ることを推奨します。": "Watch it first.",
    }
)
assert qa._fit_checks(pages_built, pages_layout) == {} and not pages_misfits
first = pages_records["所要時間は二十分です。"]
assert qa._record_problems(
    first,
    "Watching the opening takes about twenty minutes from start to end.",
    pages_layout,
) == ["needs 5 rows with the rest of its choice help; its window shows 4"]
assert (
    qa._record_problems(first, "The opening takes about twenty minutes.", pages_layout)
    == []
)
# A reviewer's refusal is screened by translation's rule, not applied.
assert qa._record_problems(
    first, "Send another batch and I'll continue.", pages_layout
) == ["reads as a refusal or a note about the task, not as game text"]
later = pages_records["あとで掲示板から見られます。"]
assert (
    qa._record_problems(
        later,
        "You can watch the opening later from the notice board in the village.",
        pages_layout,
    )
    == []
)


def pace(lanes):
    """A screen stage that reviewed bundles of ten targets in *lanes* at
    once, two minutes each, up to a minute ago, with one bundle waiting."""
    now = datetime.now(UTC)
    rows = [
        {
            "id": f"screen-{index:04d}",
            "status": "accepted",
            # Two names taking turns are still one bundle at a time.
            "assigned_to": f"rev-{index % max(2, lanes)}",
            "assigned_at": (
                now - timedelta(minutes=13 - 2 * (index // lanes))
            ).isoformat(),
            "accepted_at": (
                now - timedelta(minutes=11 - 2 * (index // lanes))
            ).isoformat(),
            "item_count": 10,
        }
        for index in range(6 * lanes)
    ]
    rows.append({"id": "screen-0099", "status": "pending", "item_count": 10})
    seen = {"bundles": 3, "seconds": 360.0, "last_seen": now.isoformat()}
    return qa._estimate(
        {
            "workers": {f"rev-{index}": seen for index in range(max(2, lanes))},
            "screen": {
                "bundles": rows,
                "total_items": 70 * lanes,
                "accepted_items": 60 * lanes,
            },
        }
    )


# Time left follows the bundles in review at once, not the names seen, and
# status says when bundles wait while reviewers take them one at a time.
alone, together = pace(1), pace(4)
assert alone["one_at_a_time"] and alone["in_review_at_once"] == 1.0, alone
assert alone["eta_seconds"] == round(alone["remaining"]["screen"] * 12), alone
assert not together["one_at_a_time"] and together["in_review_at_once"] == 4.0, together
assert together["eta_seconds"] == round(together["remaining"]["screen"] * 12 / 4), (
    together
)
print("ok")
