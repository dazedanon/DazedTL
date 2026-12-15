"""The release playtest's static checks on a generated MZ game.

Each part of the game holds one of the defects a manual QA of a released
translation found after text QA passed, beside the look-alikes each check
must leave alone.
"""

import json
import struct
import sys
import zlib
from pathlib import Path

root, temporary = map(Path, sys.argv[1:])
sys.path.insert(0, str(root / "backend/dazedtl/engine"))
sys.path.insert(0, str(root / "backend"))

from util import rpgmaker_qa as qa
from util.dazedwrap import text_cells
from util.languages import ENGLISH, reading
from util.original_values import Originals
from util.playtest import boxes as text_boxes
from util.playtest import fixes
from util.playtest import run as playtest_run
from util.playtest.checks import static_checks
from util.playtest.run import (
    block_index,
    compare,
    layout,
    layout_fit,
    layout_probes,
    merge,
    observations,
    read_stops,
    read_widths,
)
from util.rpgmaker_fonts import fallback_glyphs
from util.rpgmaker_screens import label_fits
from util.source_text import holds_source

from tests.fonts import segments

game = temporary / "game"
data = game / "data"
plugins = game / "js" / "plugins"
plugins.mkdir(parents=True)
data.mkdir()


def write(path, value):
    path.write_text(
        value if isinstance(value, str) else json.dumps(value, ensure_ascii=False),
        encoding="utf-8",
    )


def line(original, text, code=401):
    return {"code": code, "indent": 0, "parameters": [text], "_original": original}


def entry(index, **fields):
    original = fields.pop("_original", None)
    return {"id": index, **fields, **({"_original": original} if original else {})}


write(
    game / "js" / "rmmz_core.js",
    "function Window_Base() {}\nWindow_Base.prototype.refresh = function() {};\n",
)
write(
    data / "System.json",
    {
        "terms": {
            "messages": {
                "actorDamage": "%1 took %2 damage!",
                "obtainExp": "Got EXP!",
            }
        },
        # The name VarWindow draws, translated with Japanese left.
        "variables": ["", "残弾 Ammo"],
        "_original": {
            "terms": {
                "messages": {
                    "actorDamage": "%1は %2 のダメージを受けた！",
                    "obtainExp": "%1 の経験値を獲得！",
                }
            },
            "variables": {"1": "残弾"},
        },
    },
)
write(
    data / "States.json",
    [
        None,
        # Its source starts with a particle and lost the name with it.
        entry(
            1,
            message1="was caught in an Illusion!",
            message4="The Illusion wore off.",
            _original={"message1": "は幻惑に囚われた！", "message4": "の幻惑が解けた"},
        ),
    ],
)
write(
    data / "Skills.json",
    [
        None,
        entry(
            1,
            message1="Called for allies!",
            message2="",
            description="Calls allies.",
            _original={"message1": "は仲間を呼んだ！"},
        ),
        # %2 is the item's name, which this translation dropped.
        entry(
            2,
            message1="%1 uses the skill!",
            message2="",
            description="Line one\nLine two",
            _original={"message1": "%1は%2を使った！"},
        ),
    ],
)
write(
    data / "Items.json",
    [
        None,
        entry(
            1,
            name="Charm",
            description="Blocks one attack in your place.\nThen it\nshatters.",
            _original={"name": "護符", "description": "身代わりになる。"},
        ),
        entry(
            2,
            name="Herb",
            description="Heals.\nA little.",
            _original={"name": "薬草", "description": "回復する。"},
        ),
        # A plugin's help window shows all three lines.
        entry(
            3,
            name="Tonic",
            description="Restores a little HP.\nTastes bitter.\nSold everywhere.",
            _original={"name": "強壮剤", "description": "体力を回復する。"},
        ),
        # No screen the tour opened shows it.
        entry(
            4,
            name="Relic",
            description="An old relic.\nIt hums.\nNobody knows why.",
            _original={"name": "遺物", "description": "古い遺物。"},
        ),
    ],
)
write(data / "CommonEvents.json", "{ broken")
# A plugin's sound test reads its song titles from a CSV of its own.
write(data / "SoundTest.csv", "id,title\n1,夜の森の歌\n2,Town\n")
write(
    data / "Map001.json",
    {
        "events": [
            None,
            {
                "id": 1,
                "pages": [
                    # A rewrap moved \V[1] to the next line: nothing is lost.
                    {
                        "list": [
                            line("所持金は\\V[1]Gだ。\nまた来てね。", "Your money is"),
                            {
                                "code": 401,
                                "indent": 0,
                                "parameters": ["\\V[1]G. Come again."],
                            },
                            {"code": 0, "indent": 0, "parameters": []},
                        ]
                    },
                    # \N[1] dropped, Japanese left in a translated line and a placeholder.
                    {
                        "list": [
                            {
                                "code": 101,
                                "indent": 0,
                                "parameters": ["", 0, 0, 2, "Elder"],
                                "_original": "村長",
                            },
                            line("\\N[1]、よく来た！", "Welcome!"),
                            line("今日は晴れだ", "Today is 晴れ."),
                            line("◯日目", "Day ◯"),
                            # A font name is no text the player reads.
                            line("\\fn[和風]晴れの日", "\\fn[和風]A sunny day."),
                            # A message of its own whose name alone was translated.
                            {
                                "code": 101,
                                "indent": 0,
                                "parameters": ["", 0, 0, 2, "Elder"],
                                "_original": "村長",
                            },
                            {
                                "code": 401,
                                "indent": 0,
                                "parameters": ["まだ訳していない"],
                            },
                            {"code": 0, "indent": 0, "parameters": []},
                        ]
                    },
                    # A choice plugin shows comment lines under its markers,
                    # its own setting's too, as help: one never translated, one
                    # joined translation whose second line kept a name, and a
                    # note only a turned-off plugin lists.
                    {
                        "list": [
                            {"code": 108, "indent": 1, "parameters": ["選択肢ヘルプ"]},
                            {"code": 408, "indent": 1, "parameters": ["所要時間:20分"]},
                            {"code": 108, "indent": 1, "parameters": ["選択肢ヘルプ"]},
                            line("店長に会う。\n報酬あり。", "Meet the owner.", 408),
                            {"code": 408, "indent": 1, "parameters": ["Ask 店長."]},
                            {"code": 108, "indent": 1, "parameters": ["メモ"]},
                            {"code": 408, "indent": 1, "parameters": ["開発用"]},
                            {"code": 108, "indent": 1, "parameters": ["ChoiceHelp"]},
                            {"code": 408, "indent": 1, "parameters": ["報酬あり"]},
                            {"code": 0, "indent": 0, "parameters": []},
                        ]
                    },
                ],
            },
        ]
    },
)

PLUGIN_LIST = [
    {"name": "VarWindow", "status": True, "parameters": {"hudVariable": "1"}},
    {
        "name": "Dungeon",
        "status": True,
        "parameters": {
            "ShowGauge": "false",
            # Comment markers it looks for, never text it shows.
            "Choice Help Commands": json.dumps(["ChoiceHelp", "選択肢ヘルプ"]),
        },
    },
    {"name": "Broken", "status": True, "parameters": {}},
    {"name": "Gone", "status": True, "parameters": {}},
    {
        "name": "Retired",
        "status": False,
        "parameters": {"Choice Help Commands": json.dumps(["メモ"])},
    },
]
write(
    game / "js" / "plugins.js",
    "var $plugins =\n" + json.dumps(PLUGIN_LIST, ensure_ascii=False) + ";\n",
)
write(
    plugins / "Dungeon.js",
    r"""
(() => {
    const params = PluginManager.parameters("Dungeon");
    const SHOW_GAUGE = params["ShowGauge"] === "true";
    const DEBUG = false;
    const LABEL_SET = "ぁぃぅっ";
    const PORTRAIT = "立ち絵/立ち絵_服/arina_通常";
    function trap() {
        $gameMessage.add("罠にかかった！");
        $gameMessage.add(LABEL_SET.includes("x") ? "ア:Eek, a trap!" : "");
        if (SHOW_GAUGE) this.drawText("淫乱度", 0, 0, 80);
        if (DEBUG) console.log("デバッグ");
        ImageManager.loadPicture("罠の絵");
        this.setText('Check "Day ◯/30" at the top left.');
    }
    function unusedLabel() { return "未使用の文字"; }
    Window_Base.prototype.refresh = function() { trap(); };
    PluginManager.registerCommand("Dungeon", "rest", () => { $gameMessage.add("休んだ。"); });
    if (getParamString(["Title", "タイトル"])) return;
    const saved = (slot) => $gameMessage.add(`セーブ完了 (Slot ${slot})`);
})();
""",
)
write(plugins / "Broken.js", 'const message = "壊れた;\n')
write(
    plugins / "VarWindow.js",
    "/*:\n * @param hudVariable\n * @type variable\n */\n"
    "Window_Base.prototype.refresh = function() {\n"
    "    this.drawText($dataSystem.variables[1], 0, 0, 120);\n};\n",
)

# Plugin files decided players never read this string; one drawn still shows.
kept = {"file": "js/plugins/Dungeon.js", "line": 20, "kind": "template"}
report = static_checks(
    game, data, literals=[kept | {"value": "セーブ完了 (Slot ${slot})"}]
)
problems = report["problems"]
found = {
    (row["check"], row["file"], row.get("pointer") or row.get("plugin") or ""): row
    for row in problems
}
expected = {
    ("json", "data/CommonEvents.json", ""),
    ("plugin-missing", "js/plugins/Gone.js", "Gone"),
    ("plugin-syntax", "js/plugins/Broken.js", "Broken"),
    ("battler-name", "data/States.json", "/1/message1"),
    ("battler-name", "data/Skills.json", "/1/message1"),
    ("placeholder", "data/Skills.json", "/2/message1"),
    ("placeholder", "data/System.json", "/terms/messages/obtainExp"),
    ("visible-text", "data/System.json", "/variables/1"),
    ("event-codes", "data/Map001.json", "/events/1/pages/1/list/1"),
    ("visible-text", "data/Map001.json", "/events/1/pages/1/list/2/parameters/0"),
    ("placeholder-glyph", "data/Map001.json", "/events/1/pages/1/list/3/parameters/0"),
    ("untranslated", "data/Map001.json", ""),
    ("visible-text", "data/Map001.json", "/events/1/pages/2/list/4/parameters/0"),
    ("help-rows", "data/Items.json", "/1/description"),
    ("help-rows", "data/Items.json", "/3/description"),
    ("help-rows", "data/Items.json", "/4/description"),
    ("plugin-text", "js/plugins/Dungeon.js", "Dungeon"),
    ("placeholder-glyph", "js/plugins/Dungeon.js", "Dungeon"),
}
assert set(found) == expected, sorted(set(found) ^ expected)
assert report["engine"] == "MZ" and report["gaps"] == [], report
assert [
    row["pointer"] for row in found[("untranslated", "data/Map001.json", "")]["texts"]
] == [
    "/events/1/pages/1/list/6/parameters/0",
    "/events/1/pages/2/list/1/parameters/0",
    "/events/1/pages/2/list/8/parameters/0",
]

# The tour names what it sees by the blocks the static checks read: a
# message is untranslated by its text rows, though its name was translated.
assert block_index(data)["Map001.json"]["/events/1/pages/1/list"] == [
    ["message", 0, 1, 4, 0, "", 1],
    ["message", 5, 6, 6, 1, "", 1],
], block_index(data)

assert found[("plugin-syntax", "js/plugins/Broken.js", "Broken")]["line"] == 1
assert found[("event-codes", "data/Map001.json", "/events/1/pages/1/list/1")][
    "codes"
] == ["\\N[1]"]
assert (
    found[("battler-name", "data/Skills.json", "/1/message1")]["identity"]
    == "Skills.json#/1/message1"
)

# Each string with its reach; asset names, speaker tags, matchers, the console
# and parameter names are not text.
texts = {
    row["text"]: (row["reach"], row["evidence"])
    for row in found[("plugin-text", "js/plugins/Dungeon.js", "Dungeon")]["texts"]
}
assert set(texts) == {"罠にかかった！", "淫乱度", "未使用の文字", "休んだ。"}, texts
assert texts["罠にかかった！"][0] == "drawn", texts
assert texts["淫乱度"][0] == "disabled" and "SHOW_GAUGE" in texts["淫乱度"][1], texts
assert texts["未使用の文字"] == (
    "uncalled",
    "It is in unusedLabel, which nothing calls.",
), texts
assert texts["休んだ。"] == (
    "uncalled",
    "It is in the command rest, which no event calls.",
), texts
glyph = found[("placeholder-glyph", "js/plugins/Dungeon.js", "Dungeon")]
assert [row["reach"] for row in glyph["texts"]] == ["drawn"], glyph
# What the tour saw joins the problem it confirms, or stands beside them.
trap = next(
    row["line"]
    for row in found[("plugin-text", "js/plugins/Dungeon.js", "Dungeon")]["texts"]
    if row["text"] == "罠にかかった！"
)
seen = {"stop": "menu", "scene": "Scene_Item", "map": 1, "capture": "002-overflow"}
runtime = {
    "stops": [
        {"id": "title", "status": "done"},
        # A screen rebuilt without the window a list opens from.
        {
            "id": "menu",
            "status": "done",
            "missed": [
                "the equipment lists of Scene_Equip, whose commands hold no Equip"
            ],
        },
        {"id": "shop", "status": "failed", "note": "The shop did not open."},
        # The tour went on without a screen that hung the game.
        {"id": "screens", "status": "done", "stopped": ["Scene_Hang"]},
    ],
    "errors": [
        {
            **seen,
            "kind": "error",
            "message": "TypeError: x is undefined",
            "source": {"file": "js/plugins/Dungeon.js", "line": 9},
        },
        {**seen, "kind": "nwjs", "message": "require is not defined"},
        # The failed shop stop's own error is the tour's, not the game's.
        {
            **seen,
            "kind": "harness",
            "message": "shop: Cannot read properties of undefined (reading 'list')",
            "source": {"file": "js/plugins/Dungeon.js", "line": 3},
        },
        {
            **seen,
            "stop": "screen Scene_Gallery",
            "kind": "crash",
            "message": "TypeError: y",
        },
    ],
    "japanese": [
        {
            **seen,
            "text": "罠にかかった！",
            "source": {"file": "js/plugins/Dungeon.js", "line": trap},
        },
        # Drawn by a plugin from its CSV, which Plugin files does not
        # translate, and from nowhere the checks read.
        {
            **seen,
            "text": "夜の森の歌",
            "source": {"file": "js/plugins/Dungeon.js", "line": 2},
        },
        {
            **seen,
            "text": "謎の声",
            "source": {"file": "js/plugins/Dungeon.js", "line": 2},
        },
        # Text never translated is translation's: a line the static check
        # lists, and a choice's help a plugin shows from an event comment.
        {
            **seen,
            "text": "まだ訳していない",
            "data": {
                "file": "Map001.json",
                "pointer": "/events/1/pages/1/list/6",
                "last": 6,
                "untranslated": True,
            },
        },
        {
            **seen,
            "text": "所要時間:20分～",
            "data": {
                "file": "Map001.json",
                "pointer": "/events/1/pages/0/list/9",
                "untranslated": True,
                "comment": "選択肢ヘルプ",
                "shown": True,
            },
        },
    ],
    "overflow": [
        {
            **seen,
            "window": "Window_Help",
            "edge": "bottom",
            "text": "Blocks one attack",
            "data": {"file": "Items.json", "pointer": "/1/description"},
        },
        # A line of a description its window shows in full is too wide.
        {
            **seen,
            "window": "Window_Help",
            "edge": "right",
            "text": "Restores a little HP.",
            "data": {"file": "Items.json", "pointer": "/3/description"},
        },
        {
            **seen,
            "scene": "Scene_Gallery",
            "window": "Window_Help",
            "edge": "bottom",
            "text": "A long caption",
        },
    ],
    "help": ["Items.json#/1/description", "Items.json#/3/description"],
    "scenes": [{"scene": "Scene_Title"}],
    "complete": True,
}
report = merge(report, runtime, "data")
problems = {
    (row["check"], row["file"], row.get("pointer") or row.get("plugin") or ""): row
    for row in report["problems"]
}
group = problems[("plugin-text", "js/plugins/Dungeon.js", "Dungeon")]
assert group["seen"] == seen and [
    row.get("seen") for row in group["texts"] if row["line"] == trap
] == [seen], group
never = problems[("untranslated", "data/Map001.json", "")]
assert never["seen"] == seen and [
    row.get("seen") for row in never["texts"] if row["text"] == "まだ訳していない"
] == [seen], never
comment = next(
    row for row in report["problems"] if row.get("text") == "所要時間:20分～"
)
assert (comment["check"], comment["fix"]) == ("untranslated-comment", "translate"), (
    comment
)
help_rows = problems[("help-rows", "data/Items.json", "/1/description")]
# A line seen at list/9 is not the one at list/92.
apart = merge(
    {"gaps": [], "problems": [{**comment, "identity": comment["identity"] + "2"}]},
    {
        "japanese": [
            {
                **seen,
                "text": "別の行",
                "data": {"file": "Map001.json", "pointer": "/events/1/pages/0/list/9"},
            }
        ]
    },
    "data",
)
assert len(apart["problems"]) == 2, apart["problems"]
assert help_rows["seen"] == seen, help_rows
# A description's line count counts only where the tour saw it run past the
# bottom of its window: one the tour showed otherwise fits, though a line of
# it may be too wide, and one it never showed is a gap saying where to look.
assert not {
    ("help-rows", "data/Items.json", "/3/description"),
    ("help-rows", "data/Items.json", "/4/description"),
} & set(problems), problems
gallery = [row for row in report["problems"] if row["check"] == "overflow"]
assert [(row["fix"], row.get("pointer")) for row in gallery] == [
    ("text-qa", "/3/description"),
    ("game", None),
], gallery
assert problems[("runtime-error", "js/plugins/Dungeon.js", "")]["line"] == 9
assert [row["check"] for row in report["problems"]].count("runtime-error") == 1
assert len(report["gaps"]) == 7, report["gaps"]
assert "Scene_Gallery could not be opened on its own" in report["gaps"][1], report[
    "gaps"
]
assert report["gaps"][2] == (
    "menu: the tour could not show the equipment lists of Scene_Equip, "
    "whose commands hold no Equip."
), report["gaps"]
assert report["gaps"][4].endswith("on their own: Scene_Hang."), report["gaps"]
assert report["gaps"][5].endswith(": Items.json 4."), report["gaps"]
assert report["gaps"][6] == (
    "A plugin showed Japanese read from data/SoundTest.csv, which Plugin files "
    "does not translate: 夜の森の歌."
), report["gaps"]
assert [
    (row["text"], row["fix"])
    for row in report["problems"]
    if row["check"] == "seen-text"
] == [("謎の声", "plugin-files")], report["problems"]
# Every description is listed while a data file does not parse, as what it
# holds may give any entry.
assert all("given" not in row for row in report["problems"]), report["problems"]
assert report["coverage"]["reached"] == 3, report["coverage"]
observed = {row["identity"]: row for row in observations(report)}
assert observed["Items.json#/1/description"]["categories"] == ["ui"], observed
assert "Seen on Scene_Item" in observed["Items.json#/1/description"]["note"], observed
assert "Items.json#/4/description" not in observed, observed
assert comment["identity"] not in observed, observed
# A description the tour never showed is listed only when something in the
# game's events or database gives its entry; the rest are counted.
given_data = temporary / "given" / "data"
given_data.mkdir(parents=True)
long = "One.\nTwo.\nThree."


def described(count, fields=None):
    return [None] + [
        entry(
            index, name=f"E{index}", description=long, **(fields or {}).get(index, {})
        )
        for index in range(1, count + 1)
    ]


def command(code, *parameters):
    return {"code": code, "indent": 0, "parameters": list(parameters)}


def page(*commands):
    return {"pages": [{"list": [*commands, command(0)]}]}


add_skill = {"code": 43, "dataId": 2, "value": 1}
write(given_data / "Actors.json", [None, entry(1, equips=[2, 0, 1, 0, 0])])
write(
    given_data / "Classes.json",
    [None, entry(1, learnings=[{"level": 1, "skillId": 1}])],
)
write(
    given_data / "Items.json",
    described(5, {1: {"effects": [{**add_skill, "dataId": 3}]}}),
)
write(given_data / "Weapons.json", described(4))
write(given_data / "Armors.json", described(3, {1: {"traits": [add_skill]}}))
write(given_data / "Skills.json", described(6))
write(
    given_data / "Enemies.json",
    [None, entry(1, dropItems=[{"kind": 1, "dataId": 3}], actions=[{"skillId": 6}])],
)
write(
    given_data / "CommonEvents.json",
    [
        None,
        {"id": 1, "list": [command(302, 1, 1, 0, 0, False), command(605, 0, 2, 0, 0)]},
    ],
)
write(
    given_data / "Troops.json",
    [None, page(command(355, "$gameParty.gainItem($dataItems[4], 1);"))],
)
# Checking for an item gives none.
events = [
    command(126, 1, 0, 0, 1),
    command(111, 8, 5),
    command(318, 0, 1, 0, 4),
    command(319, 1, 1, 3),
    command(319, 1, 3, 2),
    command(355, "$gameActors.actor(1).learnSkill(5);"),
]
write(given_data / "Map001.json", {"events": [None, page(*events)]})


def ungiven():
    found = static_checks(given_data.parent, given_data)["problems"]
    return sorted(row["identity"] for row in found if row.get("given") is False)


nobody = [
    "Armors.json#/3/description",
    "Items.json#/5/description",
    "Skills.json#/6/description",
    "Weapons.json#/4/description",
]
assert ungiven() == nobody, ungiven()
given_report = static_checks(given_data.parent, given_data)
given_gaps = merge(given_report, {}, "data")["gaps"]
assert given_gaps == [
    (
        "Descriptions longer than the standard help window's 2 lines, which the tour "
        "never showed, so whether they fit is unchecked: Items.json 1, 2, 3, 4; "
        "Weapons.json 1, 2, 3; Armors.json 1, 2; Skills.json 1, 2, 3, 4, 5; and 4 "
        "that no event, shop, drop or database entry gives, though a plugin may."
    )
], given_gaps
only = [row for row in given_report["problems"] if row.get("given") is False]
assert merge({"gaps": [], "problems": only}, {}, "data")["gaps"][0].endswith(
    "unchecked: 4 that no event, shop, drop or database entry gives, though a plugin may."
)
# A script that gives what a value picks may give any item, weapon or armor.
write(
    given_data / "Map001.json",
    {"events": [None, page(*events, command(355, "$gameParty.gainItem(item, 1);"))]},
)
assert ungiven() == ["Skills.json#/6/description"], ungiven()
write(given_data / "Troops.json", "{ broken")
assert ungiven() == [], ungiven()
# A note cut short at a space is kept as QA keeps it, without the space, or
# its problem's label never finds it in QA's review.
(cut,) = observations(
    {"problems": [{**gallery[0], "identity": "x", "note": "a" * 479 + " b"}]}
)
assert cut["note"] == "a" * 479, cut
# A second run counts what the first found and it no longer does, and marks
# what is new; a group counts its strings one by one.
again = json.loads(json.dumps(report))
again["problems"] = [
    row for row in again["problems"] if row["check"] != "help-rows"
] + [{"kind": "fit", "check": "overflow", "file": "", "text": "A new caption"}]
plugin = next(row for row in again["problems"] if row["check"] == "plugin-text")
plugin["texts"] = plugin["texts"][1:]
assert compare(report, again) == {"fixed": 2, "new": 1}, compare(report, again)
assert [row["text"] for row in again["problems"] if row.get("new")] == ["A new caption"]
# A crash the game went on from when the tour played its stop again comes
# only now and then, and counts neither new nor fixed; one that stopped
# another stop twice stays a crash.


def crashed(*stops: tuple[str, bool]) -> list[dict]:
    errors = [
        {
            **seen,
            "stop": stop,
            "kind": "crash",
            "message": "TypeError: z",
            "source": {"file": "js/plugins/Pictures.js", "line": 4},
            **({"intermittent": True} if once else {}),
        }
        for stop, once in stops
    ]
    return merge({"gaps": [], "problems": []}, {"errors": errors}, "data")["problems"]


(sometimes,) = crashed(("battle", True))
assert sometimes["intermittent"] and sometimes["note"] == (
    "The game stopped at its error screen: TypeError: z. The game went on when "
    "the tour played that part again, so this crash comes only now and then."
), sometimes
(always,) = crashed(("battle", True), ("shop", False))
assert "intermittent" not in always and always["note"].endswith(": TypeError: z"), (
    always
)
assert compare({"problems": []}, {"problems": [sometimes]}) == {"fixed": 0, "new": 0}
assert compare({"problems": [sometimes]}, {"problems": []}) == {"fixed": 0, "new": 0}
assert compare({"problems": [sometimes]}, {"problems": [always]})["new"] == 0
assert compare({"problems": [always]}, {"problems": []})["fixed"] == 1

# Fixes go in only when the play with them in place fixed something and broke
# nothing new: no new crash, and no fewer places reached.
again["since"] = compare(report, again)
assert fixes.refusal(report, again) == "", fixes.refusal(report, again)
unchanged = {**again, "since": {"fixed": 0, "new": 1}}
assert fixes.refusal(report, unchanged).startswith("Nothing the last playtest"), (
    unchanged
)
stopping = json.loads(json.dumps(again))
stopping["problems"].append(
    {
        "kind": "crash",
        "check": "runtime-crash",
        "file": "",
        "note": "TypeError",
        "new": True,
    }
)
assert fixes.refusal(report, stopping).endswith(": TypeError"), stopping
now_and_then = json.loads(json.dumps(again))
now_and_then["problems"].append(dict(sometimes))
now_and_then["since"] = compare(report, now_and_then)
assert fixes.refusal(report, now_and_then) == "", now_and_then["since"]
fewer = {**again, "coverage": {**again["coverage"], "reached": 1}}
assert "fewer places" in fixes.refusal(report, fewer), fewer
assert "did not play" in fixes.refusal(report, {**again, "played": False})
# main.js loads them once, just before the engine sets up plugins, in MV's
# top-level form and MZ's indented one, keeping a BOM and CRLF.
mv = b"\xef\xbb\xbfPluginManager.setup($plugins);\r\nwindow.onload = run;\r\n"
loaded = fixes.with_loader(mv)
assert loaded == (b"\xef\xbb\xbf" + fixes.LOADER.encode() + b"\r\n" + mv[3:]), loaded
assert fixes.with_loader(loaded) == loaded
mz = b"    load() {\n        PluginManager.setup($plugins);\n    }\n"
assert (
    b"        " + fixes.LOADER.encode() + b"\n        PluginManager"
    in fixes.with_loader(mz)
)
# The game still runs older fixes after the working copy changed or was
# emptied, which writes nothing into it.
from dazedtl.compatibility.playtest import fixes_state

fixed = temporary / "fixed"
(fixed / "js/plugins").mkdir(parents=True)
(fixed / "js/main.js").write_bytes(fixes.with_loader(mz))
write(fixed / fixes.PLUGIN, "// An older fix\n")
# The working copy starts as the game's.
assert fixes_state(temporary, fixed, fixed) == {
    "file": str(fixed / ".dazedtl/playtest/DazedTL_Fixes.js"),
    "in_game": True,
}
(fixed / ".dazedtl/playtest/DazedTL_Fixes.js").write_text("", encoding="utf-8")
state = fixes_state(temporary, fixed, fixed)
assert not state["in_game"] and state["other_in_game"], state
for broken in (b"run();\n", mz + mz):
    try:
        fixes.with_loader(broken)
    except ValueError:
        continue
    raise AssertionError(broken)
fixes.check(fixes.TEMPLATE.encode())
try:
    fixes.check(b"(() => {\n  window.x = ;\n})();\n")
except ValueError as error:
    assert "line 2" in str(error), error
else:
    raise AssertionError("A fix that does not compile was accepted")

# Text QA takes the playtest's findings as observations when it prepares: a
# task prepared again goes on with its review and takes findings of lines it
# does not observe yet, each once, and a line its inventory lacks is left out.
qa_game = temporary / "qa-game"
(qa_game / "data").mkdir(parents=True)
write(
    qa_game / "data" / "Items.json",
    [
        None,
        entry(
            1,
            name="Charm",
            description="Blocks one attack.\nThen it\nshatters.",
            _original={"name": "護符", "description": "身代わりになる。"},
        ),
    ],
)
storage = temporary / "qa"
plain, _state = qa.prepare_task(qa_game, qa_game / "data", "database", storage)
# A reviewer observed the line for another reason, which keeps the playtest's.
qa.record_observation(
    plain, "coordinator", "Items.json#/1/description", ["fluency"], "Reads stiffly."
)
found = [
    {
        "identity": "Items.json#/1/description",
        "categories": ["ui"],
        "note": "Cut off in the item screen.",
    },
    {
        "identity": "Items.json#/9/description",
        "categories": ["ui"],
        "note": "No such item.",
    },
]
noted, _state = qa.prepare_task(
    qa_game, qa_game / "data", "database", storage, observations=found
)
same, _state = qa.prepare_task(
    qa_game, qa_game / "data", "database", storage, observations=found
)
assert plain == noted == same, (plain, noted, same)
rows = json.loads((noted / "checkpoint.json").read_text(encoding="utf-8"))[
    "observations"
]
assert [(row["worker"], row["note"]) for row in rows] == [
    ("coordinator", "Reads stiffly."),
    ("playtest", "Cut off in the item screen."),
], rows
assert "Items.json#/1/description" in qa.observed_names(noted)
# A finding no line of the task's inventory has the name of, such as
# dialogue for a database focus, is outside it rather than waiting for QA's
# next round, which could never take it; a line it holds waits.
from dazedtl.compatibility.playtest import _problem, observe, reviewing

workflow = temporary / "workflow"
workflow.mkdir()
write(workflow / "text-qa-database.json", {"task": str(noted)})
unheld = {
    "identity": "Items.json#/8/name",
    "categories": ["ui"],
    "note": "Not in the database.",
}
assert observe(workflow, "database", {"observations": [unheld]}) == 0
named = [
    *found,
    unheld,
    {**unheld, "identity": "Map001.json#/events/1"},
    {**unheld, "identity": "Items.json#/1/name"},
]
review = reviewing(workflow, "database")
review.read({row["identity"] for row in named}, {})
problems = [{"kind": "fit", "fix": "text-qa", **row} for row in named]
reviews = {row["identity"]: _problem(row, review)["review"] for row in problems}
assert reviews == {
    "Items.json#/1/description": "reviewing",
    "Items.json#/9/description": "outside",
    "Items.json#/8/name": "outside",
    "Map001.json#/events/1": "outside",
    "Items.json#/1/name": "waiting",
}, reviews

# A layout check proves a width only with lines exactly that wide, in as
# many rows as one message shows, under the face the game's actors use.
layout_data = temporary / "layout"
layout_data.mkdir()
write(
    layout_data / "Actors.json",
    [None, {"faceName": ""}, {"faceName": "face02", "faceIndex": 3}],
)
widths = read_widths({"width": 55, "faceWidth": 50, "listWidth": 70, "messageRows": 4})
probes = {probe["id"]: probe for probe in layout_probes(layout_data, widths)}
assert [len(line) for line in probes["layout-width"]["lines"]] == [55] * 4, probes
assert [len(line) for line in probes["layout-faceWidth"]["lines"]] == [50] * 4, probes
assert [len(line) for line in probes["layout-listWidth"]["lines"]] == [70] * 2, probes
assert probes["layout-faceWidth"]["face"] == ["face02", 3], probes
assert not any(
    line.endswith(" ") for probe in probes.values() for line in probe["lines"]
)
# A game translated into Japanese shows Japanese as wide as the width counts,
# full-width characters as two cells: English proved nothing about it.
japanese = layout_probes(layout_data, widths, target="Japanese")[0]["lines"]
assert [text_cells(line) for line in japanese] == [55] * 4, japanese
assert all(holds_source(line) for line in japanese), japanese
for wrong in ({"width": "55"}, {"width": 0}, {"messageRows": 4}):
    try:
        read_widths(wrong)
    except ValueError:
        continue
    raise AssertionError(f"{wrong} was accepted")

# A common event's stop keeps the event's number, given as `id`, beside the
# id that names the stop: one that lost it ran nothing and reported done.
assert read_stops([{"do": "common-event", "id": 341, "title": "Status"}]) == [
    {"do": "common-event", "id": "stop-1", "common": 341, "title": "Status"}
]

# A width fits only with headroom: on RJ01590593 59 characters drew 768 of
# 780 pixels, under one character spare, and the user kept three.
probe = {"title": "Message", "characters": 59, "lines": 4, "rows": 4}
tight = layout_fit({**probe, "widest": 768, "room": 780})
assert (
    tight["fits"],
    tight["spare"],
    tight["spareCharacters"],
    tight["suggested"],
) == (False, 12, 0, 56), tight
roomy = layout_fit({**probe, "characters": 56, "widest": 729, "room": 780})
assert roomy["fits"] and roomy["spareCharacters"] == 3, roomy
assert not layout_fit(
    {**probe, "characters": 56, "widest": 729, "room": 780, "rows": 3}
)["fits"]


# The characters the game's text draws that its font lacks: a font whose map
# holds ASCII (format 4) and ♥ (format 12), shipped as WOFF.
def groups(*ranges):
    rows = b"".join(struct.pack(">III", start, end, 200) for start, end in ranges)
    return struct.pack(">HHIII", 12, 0, 16 + len(rows), 0, len(ranges)) + rows


bmp, full = segments((0x20, 0x7E)), groups((0x2665, 0x2665))
cmap = struct.pack(">HHHHIHHI", 0, 2, 3, 1, 20, 3, 10, 20 + len(bmp)) + bmp + full
packed = zlib.compress(cmap)
font = (
    struct.pack(
        ">4sIIHHIHHIIIII",
        b"wOFF",
        0x10000,
        64 + len(packed),
        1,
        0,
        0,
        1,
        0,
        0,
        0,
        0,
        0,
        0,
    )
    + struct.pack(">4sIIII", b"cmap", 64, len(packed), len(cmap), 0)
    + packed
)
fonted = temporary / "fonted"
(fonted / "data").mkdir(parents=True)
(fonted / "fonts").mkdir()
(fonted / "fonts" / "main.woff").write_bytes(font)
write(
    fonted / "data" / "System.json",
    {
        "advanced": {
            "mainFontFilename": "main.woff",
            "fallbackFonts": "Verdana, sans-serif",
        }
    },
)
write(
    fonted / "data" / "Map001.json",
    {
        "events": [
            None,
            {
                "note": "<tag:✓>",
                "pages": [
                    {
                        "list": [
                            {"code": 101, "parameters": ["", 0, 0, 2]},
                            {"code": 401, "parameters": ["I love you❤ ♥ See you❤️"]},
                            {"code": 401, "parameters": ["\\C[2]ありがとう❤\\C[0]"]},
                            {"code": 0, "parameters": []},
                        ]
                    }
                ],
            },
        ]
    },
)
fallback = fallback_glyphs(fonted / "data")
assert fallback == {
    "fallbackFonts": "Verdana, sans-serif",
    "font": "fonts/main.woff",
    "glyphs": [{"character": "❤", "code": "U+2764", "count": 3, "counted": 2}],
}, fallback
# Translated from English, the game's Japanese is what the font must draw.
english = fallback_glyphs(fonted / "data", "English")["glyphs"]
assert {"あ", "り", "が", "と", "う"} <= {row["character"] for row in english}, english
probes = layout_probes(layout_data, widths, ["❤"])
assert [probe.get("glyphs") for probe in probes] == [["❤"], None, None], probes
(fonted / "fonts" / "main.woff").write_bytes(b"wOF2" + font[4:])
assert "WOFF2" in fallback_glyphs(fonted / "data")["unread"]
write(
    fonted / "data" / "System.json", {"advanced": {"mainFontFilename": "../../x.ttf"}}
)
assert "outside" in fallback_glyphs(fonted / "data")["unread"]

# A shortened label fits only when its screen draws the shorter text in full:
# not squeezed, and not while the game still draws the old text, which means
# the plugin draws another setting there.
menu = {
    "name": "menu",
    "file": "menu.png",
    "title": "Menu",
    "labels": [
        {"text": "Bestiary"},
        {"text": "\\C[2]Records", "squeezed": 0.9},
        {"text": "Location:", "squeezed": 0.91},
    ],
}
fits = label_fits(
    [
        {"text": text, "title": "Menu", "capture": "/qa/menu.png", "shows": shows}
        for text, shows in (
            ("Monster Compendium", ["Bestiary"]),
            ("Journey Records", ["Records"]),
            ("Location:", ["Place:"]),
            ("Objective", ["Goal"]),
        )
    ],
    {"screens": [menu]},
    "/check",
)
assert [(row["fits"], row.get("squeezed")) for row in fits] == [
    (True, None),
    (False, 0.9),
    (False, 0.91),
    (False, None),
], fits
assert (
    fits[1]["note"] == "The game draws Records squeezed to 90% of the width it needs."
)
assert fits[2]["note"] == (
    "The game still draws Location: there, squeezed to 91% of the width it needs, "
    "not Place:."
), fits
assert fits[3]["capture"] == str(Path("/check") / "menu.png"), fits

# An English game translated into Japanese: its translation, which keeps an
# abbreviation such as HP, is no English left, nor are the identifiers its
# plugin code is full of or DazedTL's own update check; a word or phrase is.
english = temporary / "english-game"
(english / "data").mkdir(parents=True)
(english / "js" / "plugins").mkdir(parents=True)
write(english / "js" / "rmmz_core.js", (game / "js" / "rmmz_core.js").read_text())
write(english / "data" / "System.json", {"terms": {"messages": {}}})
write(
    english / "data" / "Items.json",
    [
        None,
        entry(
            1,
            name="ポーション",
            description="HPを50回復する。",
            _original={"name": "Potion", "description": "Restores 50 HP."},
        ),
        entry(
            2,
            name="エーテル",
            description="Restores some MP.",
            _original={"name": "Ether", "description": "Restores some MP."},
        ),
    ],
)
words = "Words"
write(
    english / "js" / "plugins.js",
    "var $plugins =\n"
    + json.dumps(
        [
            {"name": words, "status": True, "parameters": {}},
            {"name": "TranslationUpdateCheck", "status": True, "parameters": {}},
        ]
    )
    + ";\n",
)
write(
    english / "js" / "plugins" / f"{words}.js",
    "Window_Base.prototype.refresh = function() {\n"
    '    AudioManager.playBgm("Town");\n'
    '    this.drawText("Welcome home!", 0, 0);\n'
    "};\n",
)
write(
    english / "js" / "plugins" / "TranslationUpdateCheck.js",
    'Window_Base.prototype.refresh = function() { this.drawText("Update available", 0, 0); };\n',
)
with reading(ENGLISH):
    english_report = static_checks(english, english / "data")
left = {
    (row["check"], row.get("pointer") or row.get("plugin") or "")
    for row in english_report["problems"]
    if row["kind"] == "japanese"
}
assert left == {("visible-text", "/2/description"), ("plugin-text", words)}, left
literals = next(
    row["texts"] for row in english_report["problems"] if row["check"] == "plugin-text"
)
assert [text["text"] for text in literals] == ["Welcome home!"], literals
assert (
    next(
        row["note"]
        for row in english_report["problems"]
        if row["check"] == "visible-text"
    )
    == "English is left in this translated text."
)

# A Japanese game translated into Chinese: a plugin setting and a custom data
# file keep no source, so their hanzi read as Japanese never translated until
# read against the game's original files, as Text QA's list reads them.
chinese = temporary / "chinese-game"


def chinese_game(folder, greeting, quest):
    (folder / "data").mkdir(parents=True)
    (folder / "js" / "plugins").mkdir(parents=True)
    write(folder / "js" / "rmmz_core.js", (game / "js" / "rmmz_core.js").read_text())
    write(folder / "data" / "System.json", {"terms": {"messages": {}}})
    write(folder / "data" / "Quests.json", {"quests": [{"title": quest}]})
    write(
        folder / "js" / "plugins.js",
        "var $plugins =\n"
        + json.dumps(
            [{"name": "Greeting", "status": True, "parameters": {"Text": greeting}}],
            ensure_ascii=False,
        )
        + ";\n",
    )
    write(
        folder / "js" / "plugins" / "Greeting.js",
        'const text = PluginManager.parameters("Greeting").Text;\n'
        "Window_Base.prototype.refresh = function() { this.drawText(text, 0, 0); };\n"
        'DataManager._databaseFiles.push({ name: "$dataQuests", src: "Quests.json" });\n',
    )


chinese_game(chinese, "欢迎来到魔法世界！", "寻找魔王")
chinese_game(temporary / "chinese-original", "ようこそ、魔法の世界へ！", "魔王をさがせ")
with reading("Japanese", "Simplified Chinese"):
    unread = static_checks(chinese, chinese / "data")
    against = static_checks(
        chinese,
        chinese / "data",
        originals=Originals(temporary / "chinese-original"),
    )
never = [row for row in unread["problems"] if row["check"] == "untranslated"]
assert sorted(text["text"] for row in never for text in row["texts"]) == [
    "寻找魔王",
    "欢迎来到魔法世界！",
], never
never = [row for row in against["problems"] if row["check"] == "untranslated"]
assert never == [], never

# Every text box: the layout check showed three, so a plugin's help window
# narrower than the item screen's cut its descriptions unseen. Each box the
# window measured reads in characters at its entry's width; the narrowest
# box of an entry is its budget; a narrower box and one nothing could show
# are named with why.
help_box = {
    "scene": "Scene_Item",
    "window": "Window_Help",
    "area": "listWidth",
    "room": 774,
    "sample": 813,
    "font": "GameFont 28",
    "shown": True,
    "why": "new",
    "capture": "001-box",
    "line": {"text": "Restores 50 HP.", "pixels": 182, "spare": 592},
}
runtime = {
    "stops": [
        {"id": "boxes-map", "status": "done"},
        {"id": "boxes-screens", "status": "done", "stopped": ["Scene_Broken"]},
    ],
    "crashes": [{"stop": "boxes-screens", "note": "The game stopped: no quest."}],
    "boxes": [
        {**help_box, "id": "Scene_Item/Window_Help/listWidth"},
        {**help_box, "id": "Scene_Codex/Window_CodexHelp/listWidth", "room": 366},
        {
            "id": "Scene_Options/Window_Options",
            "scene": "Scene_Options",
            "window": "Window_Options",
            "room": 232,
            "sample": 1164,
            "shown": True,
            "why": "new",
            "line": {"text": "Command Remember", "pixels": 247, "spare": -15},
        },
        {
            "id": "Scene_Battle",
            "scene": "Scene_Battle",
            "seen": False,
            "why": "No troop.",
        },
    ],
}
plan = {
    "names": [{"speaker": "Chief"}],
    "areas": ["listWidth", "noteWidth"],
    "sample": {"": {"cells": 100}, "listWidth": {"cells": 70}},
}
found = text_boxes.report(
    runtime,
    plan,
    {"listWidth": 70, "noteWidth": 75},
    text_boxes.Record(None),
    3,
    {"001-box": Path("/check/captures/001-box.jpg")},
    Path("/check"),
)
rows = {row["id"]: row for row in found["boxes"]}
assert found["budgets"]["listWidth"] == {
    "box": "Scene_Codex/Window_CodexHelp/listWidth",
    "characters": 31,
    "suggested": 28,
    "boxes": 2,
}, found["budgets"]
assert found["budgets"]["noteWidth"]["seen"] is False, found["budgets"]
narrower = {key: row.get("narrower") for key, row in rows.items()}
assert {
    key: {name: value[name] for name in value if name != "note"}
    for key, value in narrower.items()
    if value
} == {
    "Scene_Item/Window_Help/listWidth": {"characters": 66, "width": 70},
    "Scene_Codex/Window_CodexHelp/listWidth": {"characters": 31, "width": 70},
    "Scene_Options/Window_Options": {"room": 232, "pixels": 247},
}, narrower
# Kept relative to the report, as a moved workspace keeps it.
assert rows["Scene_Item/Window_Help/listWidth"]["capture"] == "captures/001-box.jpg"
unseen = {key: row["why"] for key, row in rows.items() if row.get("seen") is False}
assert unseen == {
    "Scene_Battle": "No troop.",
    "Scene_Broken": "The game stopped: no quest.",
    "Scene_Map/names": "The game's messages name speakers, and the check found no "
    "name box that shows them.",
}, unseen
# A probe of a budget's own box counts the room inside the window's padding,
# so its smaller suggestion is the budget's; one below the smallest Line
# width says so.
held = [{**rows["Scene_Item/Window_Help/listWidth"], "characters": 19}]
assert (
    text_boxes.budgets(
        held, ["listWidth"], 3, probes={"Scene_Item/Window_Help/listWidth": 15}
    )["listWidth"]["suggested"]
    == 15
)
assert "start at 20" in text_boxes.budgets(held, ["listWidth"], 3)["listWidth"]["note"]
# A survey the time cap stopped, after the item screen: it says so, lists no
# box past it as fitting, and its record answers no later ask.
stopped = {
    **runtime,
    "stops": [
        {"id": "boxes-map", "status": "done"},
        {
            "id": "boxes-screens",
            "status": "failed",
            "note": "The playtest ran out of time.",
        },
    ],
    "crashes": [],
}
cut = text_boxes.report(
    stopped, plan, {"listWidth": 70}, text_boxes.Record(None), 3, {}, Path("/check")
)
assert cut["unfinished"] and "ran out of time" in cut["budgets"]["listWidth"]["note"], (
    cut
)
assert any(
    row["id"] == "boxes-screens" and row["seen"] is False for row in cut["boxes"]
), cut["boxes"]

# Asked again with nothing changed, the check opens no box; once the game
# changes, it plays again with the record's proof, which the window compares
# each box with before it shows it (harness/page.js `due`).
plays = []


def fake_tour(data, out, stops, minutes, log, stopped, standard, boxes):
    plays.append(boxes["proven"])
    (out / "captures").mkdir(parents=True, exist_ok=True)
    (out / "captures" / "001-box.jpg").write_bytes(b"jpeg")
    box = {**help_box, "id": "Scene_Item/Window_Help/listWidth"}
    if len(plays) > 1:
        box = {**box, "shown": False}
        del box["capture"]
    return {
        # The first play runs out of time on the screens.
        "stops": [
            {
                "id": stop["id"],
                "status": "failed"
                if len(plays) == 1 and stop["id"] == "boxes-screens"
                else "done",
            }
            for stop in stops
        ],
        "layout": [],
        "boxes": [box],
        "captures": [{"name": "001-box", "file": "captures/001-box.jpg"}],
    }


record = temporary / "workspace" / "layout-boxes.json"
asked = read_widths({"width": 55, "listWidth": 70})
real_tour = playtest_run.tour
playtest_run.tour = fake_tour
try:
    checks = [
        layout(
            game,
            data,
            temporary / f"layout-{number}",
            asked,
            lambda _: None,
            record=record,
        )
        for number in range(3)
    ]
    write(data / "Items.json", [None, entry(1, name="Potion", description="Heals.")])
    checks.append(
        layout(game, data, temporary / "layout-3", asked, lambda _: None, record=record)
    )
finally:
    playtest_run.tour = real_tour
assert len(plays) == 3 and plays[0] == {}, plays
assert plays[1]["Scene_Item/Window_Help/listWidth"]["room"] == 774, plays
assert [(check["shown"], check["skipped"]) for check in checks] == [
    (1, 0),
    (0, 1),
    (0, 1),
    (0, 1),
], checks
assert checks[0]["unfinished"] and not checks[1].get("answered"), checks[:2]
assert checks[2]["answered"] and "Nothing changed" in checks[2]["boxes"][0]["why"]
# A box skipped as proven keeps the record's capture, copied into its report,
# which keeps it when a later check replaces the record's.
kept = temporary / "layout-3" / checks[3]["boxes"][0]["capture"]
assert kept.parent == temporary / "layout-3" / "captures" and kept.is_file(), kept
# The playtest reads a game with the lines its user edited by hand on Lines
# (util/hand_edits): one that keeps source text, as the edit wrote it, is
# not text left, and without its edit it is.
from util import hand_edits

sunny = "/events/1/pages/1/list/2/parameters/0"


def sunny_left(number):
    played = playtest_run.run(
        game, data, temporary / f"edited-{number}", log=lambda _: None
    )
    return any(
        row["check"] == "visible-text" and row.get("pointer") == sunny
        for row in played["problems"]
    )


playtest_run.tour = lambda *_stops, **_more: {"unavailable": "Not played."}
try:
    assert sunny_left(0)
    hand_edits.write(
        game,
        {
            "line": {
                "file": "Map001.json",
                "source": "今日は晴れだ",
                "text": "Today is 晴れ.",
            }
        },
    )
    assert not sunny_left(1)
finally:
    playtest_run.tour = real_tour
    hand_edits.write(game, {})
print("ok")
