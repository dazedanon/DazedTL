import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import vm from "node:vm";
import { root } from "../scripts/dependencies.mjs";

const page = fs.readFileSync(
  path.join(root, "backend/dazedtl/engine/util/playtest/harness/page.js"),
  "utf8",
);

/** The release playtest's page script in a game made of the few engine
 * classes its hooks change, with one help window on screen and the game's
 * own `globals`, such as its map and message. */
function game(
  globals: Record<string, unknown> = {},
  blocks: Record<string, unknown> = {},
  boxes: Record<string, unknown> = {},
  stops: unknown[] = [],
) {
  const listeners: Record<string, ((event: unknown) => void)[]> = {};
  let frame = 0;
  // Glyphs of 26-pixel text reach 6 pixels below their baseline; each
  // character takes 10 pixels.
  class Bitmap {
    height = 72;
    fontFace = "GameFont";
    fontSize = 26;
    outlineWidth = 3;
    context = {
      save() {},
      restore() {},
      measureText: () => ({ actualBoundingBoxDescent: 6 }),
    };
    _makeFontNameText() {
      return "26px GameFont";
    }
    measureTextWidth(text: string) {
      return String(text).length * 10;
    }
    drawText(..._values: unknown[]) {}
  }
  class Sprite {
    visible = true;
    worldVisible = true;
    worldAlpha = 1;
    children: Sprite[] = [];
    bitmap: Bitmap | null;
    constructor(bitmap: Bitmap | null = null) {
      this.bitmap = bitmap;
    }
    getBounds() {
      return { x: 0, y: 0, width: 100, height: 72 };
    }
  }
  class Window_Base {
    contents = new Bitmap();
    lines: string[] = [];
    constructor() {
      this.initialize();
    }
    initialize() {
      this.createContents();
    }
    createContents() {
      this.contents = new Bitmap();
    }
    contentsWidth() {
      return 400;
    }
    contentsHeight() {
      return 72;
    }
    // Draws each line 36 pixels below the last, as MZ does once it reads
    // the line's end, within the `width` MZ may give it.
    drawTextEx(text: string, x: number, y: number, width = 0) {
      const state = {
        x,
        y,
        startX: x,
        width,
        height: 36,
        drawing: true,
        text,
        index: 0,
        buffer: "",
      };
      const lines = text.split("\n");
      lines.forEach((line, at) => {
        this.processCharacter(state);
        this.contents.drawText(line);
        state.buffer = line;
        state.x = x + line.length * 10;
        state.index += line.length + 1;
        this.flushTextState(state);
        if (at < lines.length - 1) this.processNewLine(state);
        state.buffer = "";
        state.y += 36;
      });
    }
    textSizeEx(text: string) {
      return {
        width: Math.max(...text.split("\n").map((line) => line.length * 10)),
      };
    }
    convertEscapeCharacters(text: string) {
      return text;
    }
    resetFontSettings() {}
    flushTextState(_state: object) {}
    processCharacter(_state: object) {}
    processNewLine(_state: object) {}
  }
  // A list of `rows` rows whose window shows two, as MV and MZ count them.
  class Window_Selectable extends Window_Base {
    rows = 1;
    maxRows() {
      return this.rows;
    }
    maxPageRows() {
      return 2;
    }
  }
  class Window_Help extends Window_Base {
    // Gear help as a plugin may draw it, as Arina's does: the description's
    // first line, then a line of the plugin's own.
    setItem(item: { id: number; description: string; stats?: string }) {
      this.setText(
        item.stats
          ? `${item.description.split("\n")[0]}\n${item.stats}`
          : item.description,
      );
    }
    setText(text: string) {
      this.drawTextEx(text, 0, 0);
    }
  }
  // A window whose contents fit its glyphs rather than its line, as
  // Keke_PredictionSystem's action view sizes them.
  class Window_ActView extends Window_Base {
    contentsHeight() {
      return 33;
    }
  }
  class Window_Message extends Window_Base {
    startMessage() {}
    newPage(_state: object) {}
  }
  class Window_ChoiceList extends Window_Selectable {
    start() {}
  }
  class Window_BattleLog extends Window_Base {
    addText() {}
  }
  const help = new Window_Help();
  const hidden = new Window_Help();
  const action = new Window_ActView();
  const message = new Window_Message();
  const shown = new Sprite(help.contents);
  const unseen = new Sprite(hidden.contents);
  unseen.worldVisible = false;
  const scene = Object.assign(new Sprite(), {
    constructor: { name: "Scene_Item" },
    children: [
      shown,
      unseen,
      new Sprite(action.contents),
      new Sprite(message.contents),
    ],
  });
  // A choice open with help (MPP_ChoiceEX), which the message window shows.
  const $gameMessage = { isBusy: () => false, isChoiceHelp: () => true };
  // What the page sends the main process, as plain data the way IPC copies
  // it; a plan without `stops` leaves only the hooks running.
  const sent: { type: string; value: Record<string, unknown> }[] = [];
  const context: Record<string, unknown> = {
    dazedtlHarness: {
      // A Japanese game's source text (util/playtest/checks.reading).
      plan: () => ({
        stops,
        blocks,
        source: { pattern: "[ぁ-ゔァ-ヴ一-龠々〆〤]", placeholders: true },
        boxes,
      }),
      send: (type: string, value: Record<string, unknown>) =>
        sent.push({ type, value: structuredClone(value) }),
    },
    console: { ...console, error() {} },
    document: {},
    KeyboardEvent: class {},
    Element: class {},
    Bitmap,
    Window_Base,
    Window_Selectable,
    Window_Help,
    Window_Message,
    Window_ChoiceList,
    Window_BattleLog,
    $gameMessage,
    Spriteset_Battle: class {},
    SceneManager: {
      _scene: scene,
      isSceneChanging: () => false,
      snap: () => ({
        canvas: { toDataURL: () => "data:image/jpeg;base64,AA==" },
      }),
    },
    Graphics: {
      width: 816,
      height: 624,
      // Each look at the clock is a new frame.
      get frameCount() {
        return frame++;
      },
    },
    DataManager: {
      isSkill: () => false,
      isItem: () => true,
      isWeapon: () => false,
      isArmor: () => false,
    },
    addEventListener(type: string, listener: (event: unknown) => void) {
      (listeners[type] ||= []).push(listener);
    },
    setTimeout,
    ...globals,
  };
  context.window = context;
  vm.runInNewContext(page, context);
  for (const listener of listeners.load) listener({});
  const playtest = context.__playtest as {
    look(): Promise<void>;
    boxes: { open(): void; close(): Promise<void> };
  };
  /** A window the player sees. */
  const show = <T extends Window_Base>(window_: T) => {
    scene.children.push(new Sprite(window_.contents));
    return window_;
  };
  return {
    playtest,
    sent,
    help,
    hidden,
    action,
    message,
    show,
    Window_Base,
    Window_Selectable,
    Window_Help,
    Window_Message,
    Window_ChoiceList,
  };
}

test("the playtest records text that runs past a window players see", async () => {
  const { playtest, sent, help, hidden, action, message, Window_Base } = game();
  // A three-line description in a two-line help window, attributed to its
  // database entry, and a sentence too wide for it.
  help.setItem({
    id: 21,
    description: "Blocks one attack.\nThen it\nshatters.",
  });
  help.setText("x".repeat(45));
  // Gear help whose description fits, beside a line of stats too wide for
  // the window: shortening the description would not fix those.
  help.setItem({
    id: 22,
    description: "A black collar.\nHP never runs out.\nA reward.",
    stats: "Effect: " + "y".repeat(40),
  });
  // A hidden window, a pass that only measures, and Japanese drawn on it.
  hidden.setText("One\nTwo\nThree 呪い");
  const measure = new Window_Base();
  measure.drawTextEx("One\nTwo\nThree", 0, 72);
  // Glyphs that fit a window sized to them, and the empty line after them.
  action.drawTextEx("Attack\n", 0, 0);
  // A choice's help starts its first page, then needs another: its first
  // rows are gone before the player reads them.
  const helpText = "Row one\nRow two\nRow three";
  message.newPage({ index: 0, x: 0, y: 0, height: 36, text: helpText });
  message.newPage({ index: 16, x: 0, y: 72, height: 36, text: helpText });
  await playtest.look();
  const events = (type: string) =>
    sent.filter((event) => event.type === type).map((event) => event.value);
  assert.deepEqual(
    events("overflow").map((event) => [
      event.edge,
      event.data ?? null,
      event.capture,
    ]),
    [
      [
        "bottom",
        { file: "Items.json", pointer: "/21/description" },
        "001-overflow",
      ],
      ["right", null, "001-overflow"],
      ["right", null, "001-overflow"],
      ["bottom", null, "001-overflow"],
    ],
  );
  // Which entries a help window showed, for the static line count; routine,
  // so it takes no capture of its own.
  assert.deepEqual(
    events("help").map((event) => event.data),
    [
      { file: "Items.json", pointer: "/21/description" },
      { file: "Items.json", pointer: "/22/description" },
    ],
  );
  assert.equal(events("japanese").length, 0);
  assert.equal(events("capture").length, 1);
});

test("the playtest records rows cut off below a list only when it can't scroll", async () => {
  const { playtest, sent, show, Window_Selectable } = game();
  // A brief a plugin draws in a list of one row, as QuestSystem's
  // commission brief does: the player never sees its last row.
  show(new Window_Selectable()).drawTextEx("One\nTwo\nThree", 0, 0);
  // A list with more rows than its window shows, which the player scrolls.
  const list = show(new Window_Selectable());
  list.rows = 5;
  list.drawTextEx("Four\nFive\nSix", 0, 0);
  await playtest.look();
  assert.deepEqual(
    sent
      .filter((event) => event.type === "overflow")
      .map((event) => [event.value.edge, event.value.text]),
    [["bottom", "One\nTwo\nThree"]],
  );
});

test("the playtest measures a row's right edge by its last visible glyph", async () => {
  const { playtest, sent, show, Window_Base } = game();
  // A row padded with spaces past the window's edge, as a brief padded for
  // a plugin that wraps by character is: nothing visible crosses the edge.
  show(new Window_Base()).drawTextEx(`Brief${" ".repeat(40)}`, 0, 0);
  // Glyphs past the edge still overflow, spaces after them or not.
  show(new Window_Base()).drawTextEx(`${"x".repeat(41)}   `, 0, 0);
  await playtest.look();
  assert.deepEqual(
    sent
      .filter((event) => event.type === "overflow")
      .map((event) => [event.value.edge, event.value.x]),
    [["right", 410]],
  );
});

test("the playtest records a label drawn past what its window shows", async () => {
  const { playtest, sent, show, Window_Base } = game();
  // A menu command a plugin draws with no room, as the player saw
  // "Special Settin" cut off at its window's edge.
  show(new Window_Base()).contents.drawText(
    "Special Settings " + "x".repeat(30),
    0,
    0,
  );
  // A label squeezed into its room, a price set against the right edge and
  // one centred: all of each shows.
  const fits = show(new Window_Base());
  fits.contents.drawText("y".repeat(60), 0, 0, 400, 36);
  fits.contents.drawText("100 G", 0, 36, 400, 36, "right");
  fits.contents.drawText("Title", 0, 72, 400, 36, "center");
  // A status window that grew after drawing its contents: the bitmap still
  // cuts its lines off at its old width.
  const grown = show(new Window_Base());
  grown.contents.width = 300;
  grown.drawTextEx("z".repeat(35), 0, 0);
  await playtest.look();
  assert.deepEqual(
    sent
      .filter((event) => event.type === "overflow")
      .map((event) => [event.value.edge, event.value.x]),
    [
      ["right", 470],
      ["right", 350],
    ],
  );
});

test("the playtest names the event command whose text a window draws", async () => {
  // A translated message and its choices, then the help a plugin shows in
  // the message window for each choice, as MPP_ChoiceEX does, from an
  // event comment the engine never translated.
  const list = [
    { code: 101, parameters: ["", 0, 0, 2, ""] },
    { code: 401, parameters: ["Pick one."], _original: "選んで。" },
    {
      code: 102,
      parameters: [["見る", "Skip"], -1, 0, 1, 0],
      _original: ["見る", "飛ばす"],
    },
    { code: 402, parameters: [0, "見る"] },
    { code: 108, parameters: ["選択肢ヘルプ"] },
    { code: 408, parameters: ["\\>所要時間:20分"] },
    { code: 408, parameters: ["初回は\\c[3]推奨\\C[0]します。"] },
  ];
  let texts = ["Pick one."];
  const interpreter = { _list: list, _index: 2, isRunning: () => true };
  const {
    playtest,
    sent,
    show,
    Window_Base,
    Window_Message,
    Window_ChoiceList,
  } = game(
    {
      $dataMap: { events: [null, { id: 1, pages: [{ list }] }] },
      $gameMap: {
        mapId: () => 1,
        _interpreter: interpreter,
        events: () => [],
        _commonEvents: [],
      },
      $gameParty: { inBattle: () => false },
      $gameTroop: {},
      $gameMessage: {
        allText: () => texts.join("\n"),
        isBusy: () => true,
        speakerName: () => "",
        choices: () => ["見る", "Skip"],
      },
    },
    // The list's text blocks, as the playtest reads them before it plays.
    {
      "Map001.json": {
        "/events/1/pages/0/list": [
          ["message", 0, 1, 1, 0, "", 1],
          ["help", 4, 5, 6, 1, "選択肢ヘルプ", 1],
        ],
      },
    },
  );
  const message = show(new Window_Message());
  const choices = show(new Window_ChoiceList());
  // A map's HUD draws its own text while the message is open.
  const hud = show(new Window_Base());
  message.startMessage();
  choices.start();
  choices.contents.drawText("見る");
  hud.contents.drawText("現在地");
  texts = list.slice(5).map((command) => String(command.parameters[0]));
  message.startMessage();
  message.contents.drawText("所要時間:20分");
  message.contents.drawText("推奨");
  await playtest.look();
  const drawn = Object.fromEntries(
    sent
      .filter((event) => event.type === "japanese")
      .map((event) => [event.value.text, event.value.data ?? null]),
  );
  const page = "/events/1/pages/0/list";
  const help = {
    file: "Map001.json",
    pointer: `${page}/5`,
    last: 6,
    untranslated: true,
    comment: "選択肢ヘルプ",
    shown: true,
  };
  assert.deepEqual(drawn, {
    見る: { file: "Map001.json", pointer: `${page}/2/parameters/0/0` },
    現在地: null,
    "所要時間:20分": help,
    推奨: help,
  });
  // A placeholder glyph in the choice's help, then the same glyph in the
  // message's own line: two lines to fix, so two records.
  list[5].parameters[0] = "\\>所要時間:20分◯";
  texts = list.slice(5).map((command) => String(command.parameters[0]));
  message.startMessage();
  message.contents.drawText("◯");
  await playtest.look();
  list[1].parameters[0] = "Pick one. ◯";
  texts = ["Pick one. ◯"];
  message.startMessage();
  message.contents.drawText("◯");
  await playtest.look();
  assert.deepEqual(
    sent
      .filter((event) => event.type === "japanese" && event.value.glyph)
      .map((event) => event.value.data?.pointer),
    [`/events/1/pages/0/list/5`, `/events/1/pages/0/list/1`],
  );
});

test("a text box keeps its own room and tightest line, shown again only once it changed", async () => {
  // The layout check showed three text boxes, and a box narrower than the
  // width its text was fitted to, such as a plugin's, went unseen.
  const plan = {
    // The prose each box's room is counted in, as util/playtest/boxes
    // plans it, and the game's fitted lines by their words.
    sample: {
      "": { lines: ["x".repeat(100)] },
      noteWidth: { lines: ["x".repeat(40)] },
    },
    fitted: {
      "abittermedicine.": "noteWidth",
      "averybittermedicine.": "noteWidth",
      "apill.": "noteWidth",
      "itworks.": "noteWidth",
    },
  };
  function survey(note: string, proven = {}) {
    const run = game({}, {}, { ...plan, proven });
    run.playtest.boxes.open();
    // The item screen's help, whose text MV lets run to its contents' edge.
    const help = run.show(new run.Window_Help());
    help.setItem({ id: 1, description: "Restores 50 HP to one ally." });
    // A plugin's note window, which MZ gives 200 of its 400 pixels.
    run.show(new run.Window_Base()).drawTextEx(`${note}\nIt works.`, 8, 0, 200);
    // A list's row squeezed into its slot, and one never translated.
    const list = run.show(new run.Window_Selectable());
    list.contents.drawText("Village Chief Hildegard", 0, 0, 180);
    list.contents.drawText("ポーション", 0, 36, 180);
    return { ...run, help };
  }
  const boxes = (run: ReturnType<typeof game>) =>
    Object.fromEntries(
      run.sent
        .filter((event) => event.type === "box")
        .map((event) => [event.value.id as string, event.value]),
    );
  const first = survey("A bitter medicine.");
  // Text past a window's edge: the playtest's overflow and the box name
  // the same window, at the same width.
  first.help.setText("y".repeat(45));
  await first.playtest.look();
  await first.playtest.boxes.close();
  const found = boxes(first);
  const pick = (box: Record<string, unknown>) => [
    box.area ?? null,
    box.room,
    box.line,
    box.sample,
    box.shown,
  ];
  assert.deepEqual(pick(found["Scene_Item/Window_Help/listWidth"]), [
    "listWidth",
    400,
    { text: "Restores 50 HP to one ally.", pixels: 270, spare: 130 },
    1000,
    true,
  ]);
  assert.deepEqual(pick(found["Scene_Item/Window_Base/noteWidth"]), [
    "noteWidth",
    200,
    { text: "A bitter medicine.", pixels: 180, spare: 20 },
    400,
    true,
  ]);
  // The tightest translated row, never the Japanese one.
  assert.deepEqual(pick(found["Scene_Item/Window_Selectable"]), [
    null,
    180,
    { text: "Village Chief Hildegard", pixels: 230, spare: -50 },
    1000,
    true,
  ]);
  const overflow = first.sent.find((event) => event.type === "overflow");
  assert.deepEqual(
    [overflow?.value.window, overflow?.value.width],
    ["Window_Help", found["Scene_Item/Window_Help"].room],
  );
  assert.equal(
    (found["Scene_Item/Window_Help"].line as { spare: number }).spare,
    -50,
  );
  // Asked again, only a box whose tightest line changed is captured again:
  // a tighter one, then a fix's looser one, whose capture the record's
  // would not show, then a tighter one again.
  const proven: Record<string, unknown> = {};
  const prove = (run: Record<string, Record<string, unknown>>) => {
    for (const [id, box] of Object.entries(run))
      if (box.shown)
        proven[id] = { room: box.room, font: box.font, line: box.line };
  };
  prove(found);
  const shownAgain: unknown[][] = [];
  for (const note of [
    "A very bitter medicine.",
    "A pill.",
    "A bitter medicine.",
  ]) {
    const again = survey(note, proven);
    await again.playtest.boxes.close();
    const run = boxes(again);
    prove(run);
    shownAgain.push(
      Object.values(run)
        .filter((box) => box.shown)
        .map((box) => [box.id, box.why, !!box.capture]),
    );
  }
  const note = "Scene_Item/Window_Base/noteWidth";
  assert.deepEqual(shownAgain, [
    [[note, "tighter line", true]],
    [[note, "line", true]],
    [[note, "tighter line", true]],
  ]);
});

/** One stop of the tour in a game of menu screens it plays with its keys:
 * the menu holds `menu` commands, and the equip screen the game's `equip`
 * commands, or none when a plugin rebuilt it without them (null), as
 * EquipScene_Extension does. Each screen's OK opens the list after the one
 * that takes input and cancel goes back, past its first list to the scene
 * beneath, as MZ's pop does, which quits the game with nothing beneath.
 * A plugin adds SceneGlossary's screen, which reads the glossary its opener
 * chose and stops the game without one, as Triacontane's does.
 * Returns the stop's result, the slots whose equipment list the tour
 * showed, and whether the game quit. */
async function menuStop(
  stop: Record<string, unknown>,
  equip: string[] | null,
  menu: string[] = [],
) {
  const shown = new Set<number>();
  let quit = false;
  // A common event a menu command started, which waits on the map for OK,
  // as one showing a picture does, and one that locks the menu.
  let event = false;
  let locked = false;
  const reserved: number[] = [];
  type Scene = { key(name: string): void };
  let current: Scene;
  const stack: (new () => Scene)[] = [];
  const pop = () => {
    const below = stack.pop();
    if (below) current = new below();
    else quit = true;
  };
  class List {
    active = false;
    index = 0;
    count: number;
    constructor(count: number) {
      this.count = count;
    }
    maxItems() {
      return this.count;
    }
    select(index: number) {
      this.index = index;
    }
    activate() {
      this.active = true;
    }
    isOpenAndActive() {
      return this.active;
    }
  }
  class Scene_Map {
    // MZ's map starts with no scene beneath it.
    constructor() {
      stack.length = 0;
    }
    key(name: string) {
      if (name === "Enter") event = false;
      else if (name === "Escape" && !event && !locked)
        SceneManager.push(Scene_Menu);
    }
  }
  class Scene_Menu {
    _commandWindow = Object.assign(new List(menu.length), {
      _list: menu.map((symbol) => ({ symbol, enabled: true })),
    });
    constructor() {
      this._commandWindow.active = true;
    }
    isBusy() {
      return false;
    }
    key(name: string) {
      const symbol = menu[this._commandWindow.index];
      if (name === "Escape") pop();
      else if (symbol === "equip") SceneManager.push(Scene_Equip);
      // TorigoyaMZ_CommonMenu's commands run a common event on the map.
      else if (symbol === "event" || symbol === "lock") {
        event ||= symbol === "event";
        locked ||= symbol === "lock";
        SceneManager.goto(Scene_Map);
      }
    }
  }
  class Scene_Base {}
  let glossary: { BackPicture: string } | undefined;
  class Scene_Glossary extends Scene_Base {
    // "Cannot read properties of undefined (reading 'BackPicture')" when
    // no glossary was chosen.
    background = glossary!.BackPicture;
    key(name: string) {
      if (name === "Escape") pop();
    }
  }
  // A plugin's screen it also names by an older name, as one global holding
  // the other's class.
  class Scene_KeyConfig_MA extends Scene_Base {
    key(name: string) {
      if (name === "Escape") pop();
    }
  }
  // A screen known only by a global holding a class the plugin keeps to itself.
  const Scene_Remap = class Scene_RemapBase extends Scene_Base {
    key(name: string) {
      if (name === "Escape") pop();
    }
  };
  class Scene_Equip {
    _commandWindow = equip
      ? Object.assign(new List(equip.length), {
          findSymbol: (symbol: string) => equip.indexOf(symbol),
        })
      : undefined;
    _slotWindow = new List(2);
    _itemWindow = Object.assign(new List(3), {
      select: (index: number) => {
        this._itemWindow.index = index;
        if (this._itemWindow.active) shown.add(this._slotWindow.index);
      },
    });
    constructor() {
      (this._commandWindow ?? this._slotWindow).active = true;
    }
    isBusy() {
      return false;
    }
    key(name: string) {
      const lists = [
        this._commandWindow,
        this._slotWindow,
        this._itemWindow,
      ].filter((list): list is List => !!list);
      const at = lists.findIndex((list) => list.active);
      const from = lists[at];
      if (name === "Enter" && from !== this._itemWindow) {
        if (from === this._commandWindow && equip?.[from.index] !== "equip")
          return;
        from.active = false;
        lists[at + 1].active = true;
      } else if (name === "Escape") {
        from.active = false;
        if (at === 0) pop();
        else lists[at - 1].active = true;
      }
    }
  }
  const SceneManager = {
    _stack: stack,
    get _scene() {
      return current;
    },
    isSceneChanging: () => false,
    push(Scene: new () => Scene) {
      stack.push(current.constructor as new () => Scene);
      current = new Scene();
    },
    goto: (Scene: new () => Scene) => (current = new Scene()),
    snap: () => ({
      canvas: { toDataURL: () => "data:image/jpeg;base64,AA==" },
    }),
  };
  current = new Scene_Map();
  // A clock eight frames on at each look, so the tour's waits pass quickly.
  let frame = 0;
  const { sent } = game(
    {
      Scene_Map,
      Scene_Menu,
      Scene_Equip,
      Scene_Base,
      Scene_Glossary,
      Scene_KeyConfig_MA,
      Scene_KeyConfig: Scene_KeyConfig_MA,
      Scene_Remap,
      SceneManager,
      Graphics: {
        width: 816,
        height: 624,
        get frameCount() {
          return (frame += 8);
        },
      },
      KeyboardEvent: class {
        type: string;
        init: { key: string };
        constructor(type: string, init: { key: string }) {
          this.type = type;
          this.init = init;
        }
      },
      document: {
        dispatchEvent: (event: { type: string; init: { key: string } }) => {
          if (event.type === "keydown" && !quit) current.key(event.init.key);
        },
      },
      $gameMap: { mapId: () => 1, isEventRunning: () => event },
      $gamePlayer: { isTransferring: () => false },
      // The game's one common event, 341, waits on the map for OK.
      $dataCommonEvents: Object.assign([], { 341: { id: 341, list: [] } }),
      $gameTemp: {
        reserveCommonEvent(id: number) {
          reserved.push(id);
          event = true;
        },
      },
      // SceneGlossary's choice of glossary, by type or else by place.
      $gameParty: {
        members: () => [],
        clearGlossaryIndex() {},
        setSelectedGlossaryType: (_type: number | null, index: number) =>
          (glossary = [{ BackPicture: "" }][index]),
      },
      $dataActors: [],
      $dataItems: [],
      $dataWeapons: [],
      $dataArmors: [],
      $dataSkills: [],
    },
    {},
    {},
    [stop],
  );
  const deadline = Date.now() + 30_000;
  while (!sent.some((event) => event.type === "done")) {
    assert.ok(Date.now() < deadline, "The tour did not finish its stop.");
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  const result = sent.find((event) => event.type === "stop")!.value;
  return { stop: result, shown: [...shown], quit, event, reserved };
}

const equipStop = (commands: string[] | null) =>
  menuStop(
    { id: "stop-1", do: "scene", scene: "Scene_Equip", seconds: 5 },
    commands,
  );

test("the tour shows every equipment list of a standard equip screen and of one rebuilt without its commands", async () => {
  for (const commands of [["equip", "optimize", "clear"], null]) {
    const { stop, shown } = await equipStop(commands);
    assert.equal(stop.status, "done", String(stop.note));
    assert.equal(stop.missed, undefined);
    assert.deepEqual(shown, [0, 1]);
  }
  // Commands without Equip: the stop goes on and names what it missed.
  const { stop, shown } = await equipStop(["optimize", "clear"]);
  assert.equal(stop.status, "done");
  assert.deepEqual(stop.missed, [
    "the equipment lists of Scene_Equip, whose commands hold no Equip",
  ]);
  assert.deepEqual(shown, []);
});

test("the screens stop opens SceneGlossary's screen on the game's first glossary, as its menu command does, and a screen under two names once", async () => {
  const { stop, quit } = await menuStop({ id: "screens" }, null);
  assert.equal(quit, false);
  assert.equal(stop.status, "done", String(stop.note));
  assert.equal(stop.note, "Scene_Glossary, Scene_KeyConfig_MA, Scene_Remap");
  assert.deepEqual(stop.screens, [
    "Scene_Glossary",
    "Scene_KeyConfig_MA",
    "Scene_Remap",
  ]);
});

test("the menu stop plays a command's common event and returns to a menu it opened by force without quitting the game", async () => {
  // The first command's event waits for OK on the map; the second's locks
  // the menu, so the tour opens it itself, and leaving that menu must find
  // the map beneath it.
  const { stop, shown, quit, event } = await menuStop({ id: "menu" }, null, [
    "event",
    "lock",
    "equip",
  ]);
  assert.equal(quit, false);
  assert.equal(event, false);
  assert.equal(stop.status, "done", String(stop.note));
  assert.equal(stop.note, "Scene_Equip");
  assert.deepEqual(shown, [0, 1]);
});

test("a common-event stop runs the event it names and fails on one the game lacks", async () => {
  const ran = await menuStop(
    { id: "stop-1", do: "common-event", common: 341, seconds: 5 },
    null,
  );
  assert.equal(ran.stop.status, "done", String(ran.stop.note));
  assert.deepEqual(ran.reserved, [341]);
  assert.equal(ran.event, false);
  const missing = await menuStop(
    { id: "stop-1", do: "common-event", common: 342, seconds: 5 },
    null,
  );
  assert.equal(missing.stop.status, "failed");
  assert.equal(missing.stop.note, "The game has no common event 342.");
  assert.deepEqual(missing.reserved, []);
});

test("the playtest names the plugin whose code stopped an MV game", () => {
  // MV's engine shows the error it caught by its name and message alone.
  const Graphics = { width: 816, height: 624, frameCount: 0, printError() {} };
  const SceneManager = {
    _scene: null,
    catchException(problem: Error) {
      Graphics.printError(problem.name, problem.message);
    },
  };
  const { sent } = game({ Graphics, SceneManager });
  const problem = new TypeError("Cannot read properties of null");
  problem.stack = [
    `TypeError: ${problem.message}`,
    "    at Scene_Battle.start (game://game/js/plugins/MOG_ActorPictureCM.js:12:5)",
    "    at SceneManager.changeScene (game://game/js/rpg_managers.js:1990:23)",
  ].join("\n");
  SceneManager.catchException(problem);
  const crash = sent.find(
    (event) => event.type === "error" && event.value.kind === "crash",
  );
  assert.deepEqual(crash?.value.source, {
    file: "js/plugins/MOG_ActorPictureCM.js",
    line: 12,
    column: 5,
  });
});

const harnessMain = path.join(
  root,
  "backend/dazedtl/engine/util/playtest/harness/main.cjs",
);

type Harness = {
  take(type: string, value: Record<string, unknown>): void;
  recover(note: string, step: string): boolean;
  plan(): { from: number };
  finish(end: { note?: string; timedOut?: boolean }): void;
};

/** The playtest's main-process side for a tour of `stops`, as the launcher
 * runs it, with the notes it restarted the game for and the runtime.json it
 * writes. */
function mainSide(stops: string[], out: string) {
  const restarts: string[] = [];
  const run = {
    plan: { stops: stops.map((id) => ({ id })) },
    out,
    size: [816, 624],
    say() {},
    fileName: (name: string) => name,
    restart: (note: string) => restarts.push(note),
  };
  let side: Harness | undefined;
  const load = createRequire(harnessMain);
  vm.runInNewContext(fs.readFileSync(harnessMain, "utf8"), {
    __dirname: path.dirname(harnessMain),
    require: (name: string) =>
      name.endsWith("launcher.cjs")
        ? {
            launch: (setup: (value: typeof run) => Harness) =>
              (side = setup(run)),
          }
        : load(name),
  });
  return {
    side: side!,
    restarts,
    runtime: () =>
      JSON.parse(fs.readFileSync(path.join(out, "runtime.json"), "utf8")),
  };
}

test("a stop that stopped the game is played once more, and a crash the replay does not meet comes only now and then", (t) => {
  const out = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-playtest-"));
  t.after(() => fs.rmSync(out, { recursive: true, force: true }));
  const { side, restarts, runtime } = mainSide(
    ["title", "battle", "shop", "end"],
    out,
  );
  const note = "The game stopped: TypeError: x";
  /** Plays the stop `index`, which stops the game when `crashes`. */
  const play = (index: number, id: string, crashes: boolean) => {
    side.take("start", { index, id });
    if (crashes)
      side.take("error", {
        kind: "crash",
        message: "TypeError: x",
        stop: id,
        source: { file: "js/plugins/Pictures.js", line: 9 },
      });
    side.take("stop", {
      index,
      id,
      ...(crashes
        ? { status: "failed", note, crashed: true }
        : { status: "done" }),
    });
    if (crashes) assert.equal(side.recover(note, id), true);
  };
  play(0, "title", false);
  // The battle stops the game once, then plays through.
  play(1, "battle", true);
  assert.equal(side.plan().from, 1);
  play(1, "battle", false);
  // The shop stops it every time, so the tour goes on without it.
  play(2, "shop", true);
  assert.equal(side.plan().from, 2);
  play(2, "shop", true);
  assert.equal(side.plan().from, 3);
  play(3, "end", false);
  side.take("done", {});
  side.finish({});
  assert.equal(restarts.length, 3);
  const report = runtime();
  assert.deepEqual(
    report.stops.map((stop: { status: string }) => stop.status),
    ["done", "done", "failed", "done"],
  );
  assert.deepEqual(report.crashes, [
    { stop: "battle", note, intermittent: true },
    { stop: "shop", note },
  ]);
  assert.deepEqual(
    report.errors.map((error: { stop: string; intermittent?: boolean }) => [
      error.stop,
      error.intermittent ?? false,
    ]),
    [
      ["battle", true],
      ["shop", false],
    ],
  );
});
