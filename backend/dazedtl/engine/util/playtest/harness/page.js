// The release playtest inside the game's page: hooks that record what the
// game shows, and the tour that plays it. rpgmaker_window/launcher.cjs runs
// this before the game's own scripts, and everything it records goes to
// harness/main.cjs as it happens, through the launcher's bridge.
//
// Works on RPG Maker MV and MZ. It never writes the game folder: the page
// runs in a session of its own, so saves and options stay there.
"use strict";
(() => {
  // Glyphs Japanese text uses for a hidden word, as in "Day ◯/30".
  const PLACEHOLDER = /[◯〇]|○○/;
  // Errors from a plugin that needs NW.js, which this browser lacks.
  const NEEDS_NWJS =
    /\b(?:require|nw|process|global|__dirname|__filename)\b is not defined|reading '(?:Window|App|Shell|Clipboard)'/;
  const ENGINE_SCENES = new Set([
    "Scene_Base",
    "Scene_Boot",
    "Scene_Title",
    "Scene_Message",
    "Scene_Map",
    "Scene_MenuBase",
    "Scene_Menu",
    "Scene_ItemBase",
    "Scene_Item",
    "Scene_Skill",
    "Scene_Equip",
    "Scene_Status",
    "Scene_Options",
    "Scene_File",
    "Scene_Save",
    "Scene_Load",
    "Scene_GameEnd",
    "Scene_Shop",
    "Scene_Name",
    "Scene_Debug",
    "Scene_Battle",
    "Scene_Gameover",
  ]);
  const KEYS = {
    ok: [13, "Enter"],
    cancel: [27, "Escape"],
    up: [38, "ArrowUp"],
    down: [40, "ArrowDown"],
    left: [37, "ArrowLeft"],
    right: [39, "ArrowRight"],
  };
  const CAPTURE_LIMIT = 80;
  const TEXT_LIMIT = 200;

  const bridge = window.dazedtlHarness;
  const seen = new Set();
  const state = {
    stop: "boot",
    crashed: "",
    captures: 0,
    scenes: new Set(),
    help: null,
    item: null,
    message: null,
    // The choice list window on screen.
    choices: null,
    messages: 0,
    // Choice lists shown, and the last one whose help the tour showed.
    choiceLists: 0,
    helped: 0,
    pending: [],
    backdrop: null,
    // Game updates a frame: the tour plays text and battles faster.
    speed: 1,
    // Text the tour measures, which the game never shows.
    measuring: false,
  };
  const send = (type, value) => bridge.send(type, value);
  /** Names what the tour does now, which a crash or hang interrupts. */
  function doing(stop) {
    state.stop = stop;
    bridge.send("step", stop);
  }
  const clip = (text) =>
    String(text).length > TEXT_LIMIT
      ? String(text).slice(0, TEXT_LIMIT) + "…"
      : String(text);

  // ---------------------------------------------------------------- where

  function sceneName() {
    const scene = window.SceneManager && SceneManager._scene;
    return scene ? scene.constructor.name : "";
  }

  function mapId() {
    try {
      return window.$gameMap ? $gameMap.mapId() : 0;
    } catch {
      return 0;
    }
  }

  /** The file and line in a stack that drew something: the first plugin's,
   * or else the engine's, past this script. */
  function source(stack) {
    let engine = null;
    for (const line of String(stack).split("\n").slice(1)) {
      const match = /\/(js\/[^\s?#)]+\.js)(?:\?[^:\s)]*)?:(\d+):(\d+)/.exec(
        line,
      );
      if (!match || match[1].includes("/libs/")) continue;
      const found = {
        file: decodeURIComponent(match[1]),
        line: Number(match[2]),
        column: Number(match[3]),
      };
      if (found.file.startsWith("js/plugins/")) return found;
      engine ||= found;
    }
    return engine;
  }

  function where(extra = {}) {
    return { stop: state.stop, scene: sceneName(), map: mapId(), ...extra };
  }

  /** The event command list an interpreter runs, as a JSON pointer into its
   * data file, found by the identity of the list the engine parsed. */
  function listPointer(list) {
    try {
      if (window.$dataMap && $dataMap.events)
        for (const event of $dataMap.events)
          if (event)
            for (let page = 0; page < event.pages.length; page++)
              if (event.pages[page].list === list)
                return {
                  file: `Map${String($gameMap.mapId()).padStart(3, "0")}.json`,
                  pointer: `/events/${event.id}/pages/${page}/list`,
                };
      for (const common of window.$dataCommonEvents || [])
        if (common && common.list === list)
          return { file: "CommonEvents.json", pointer: `/${common.id}/list` };
      for (const troop of window.$dataTroops || [])
        if (troop)
          for (let page = 0; page < troop.pages.length; page++)
            if (troop.pages[page].list === list)
              return {
                file: "Troops.json",
                pointer: `/${troop.id}/pages/${page}/list`,
              };
    } catch {
      // A plugin's own data layout leaves the message unplaced.
    }
    return null;
  }

  /** The interpreters that run now, the innermost first. */
  function running() {
    const found = [];
    const add = (interpreter) => {
      while (interpreter) {
        found.push(interpreter);
        interpreter = interpreter._childInterpreter;
      }
    };
    try {
      if (window.$gameTroop && $gameParty.inBattle())
        add($gameTroop._interpreter);
      if (window.$gameMap) {
        add($gameMap._interpreter);
        for (const event of $gameMap.events()) add(event._interpreter);
        for (const common of $gameMap._commonEvents || [])
          add(common._interpreter);
      }
    } catch {
      return [];
    }
    return found
      .reverse()
      .filter(
        (interpreter) =>
          interpreter._list &&
          interpreter.isRunning &&
          interpreter.isRunning(),
      );
  }

  /** Whether a text holds every line of these commands, and one at least. */
  function holds(text, commands) {
    const lines = commands
      .map((command) => squash(command.parameters && command.parameters[0]))
      .filter(Boolean);
    const whole = squash(text);
    return lines.length > 0 && lines.every((line) => whole.includes(line));
  }

  // The text blocks of each event command list, by data file and list
  // pointer, as DazedTL read them from the game's data before it played
  // (util/rpgmaker_blocks.py): each its kind, first command (-1 for rows
  // without one), first and last text row, whether no translation holds its
  // rows, and a comment's marker and whether a plugin shows it.
  let blockIndex = null;

  function textBlocks(list) {
    const found = listPointer(list);
    if (!found) return null;
    blockIndex ||= bridge.plan().blocks || {};
    const blocks = (blockIndex[found.file] || {})[found.pointer];
    return blocks ? { found, blocks } : null;
  }

  /** A block's text rows, as the interpreter's list holds them. */
  function blockRows(list, block) {
    return list.slice(block[2], block[3] + 1);
  }

  /** Where a block is, as a data source: its first text row, the last, and
   * `untranslated` when no translation holds its rows. */
  function placed({ found }, block) {
    const [kind, , first, last, untranslated, marker, shown] = block;
    return {
      file: found.file,
      pointer: `${found.pointer}/${first}`,
      last,
      ...(untranslated && { untranslated: true }),
      ...((kind === "help" || kind === "comment") && {
        comment: marker,
        ...(shown && { shown: true }),
      }),
    };
  }

  /** The event command whose text the message on screen shows: its Show
   * Text's block, or a comment a plugin shows in the message window, as
   * MPP_ChoiceEX shows a choice's help there. A message whose text no
   * command holds, as a script may add, has the Show Text it follows
   * straight on, if any. */
  function messageSource() {
    const text = $gameMessage.allText();
    let started = null;
    for (const interpreter of running()) {
      const list = interpreter._list;
      const blocks = textBlocks(list);
      if (!blocks) continue;
      const at = Math.min(interpreter._index, list.length - 1);
      const message = blocks.blocks
        .filter((block) => block[0] === "message" && block[1] >= 0 && block[1] <= at)
        .pop();
      if (message) {
        if (holds(text, blockRows(list, message))) return placed(blocks, message);
        if (
          !started &&
          list
            .slice(message[1] + 1, at)
            .every((command) => command && [401, 102].includes(command.code))
        )
          started = placed(blocks, message);
      }
      for (const block of blocks.blocks)
        if (
          (block[0] === "help" || block[0] === "comment") &&
          holds(text, blockRows(list, block))
        )
          return placed(blocks, block);
    }
    return started;
  }

  /** The choice of a Show Choices command that a line the choice list
   * draws comes from, the command nearest the interpreter's place first. */
  function choiceSource(window_, text) {
    const drawn = squash(text);
    if (!drawn) return null;
    for (const interpreter of running()) {
      const list = interpreter._list;
      let best = null;
      list.forEach((command, index) => {
        if (!command || command.code !== 102) return;
        const choices = (command.parameters && command.parameters[0]) || [];
        const choice = choices.findIndex((value) =>
          squash(shown(window_, value)).includes(drawn),
        );
        const distance = Math.abs(index - interpreter._index);
        if (choice >= 0 && (!best || distance < best.distance))
          best = { index, choice, command, distance };
      });
      const found = best && listPointer(list);
      if (found)
        return {
          file: found.file,
          pointer: `${found.pointer}/${best.index}/parameters/0/${best.choice}`,
          ...(!("_original" in best.command) && { untranslated: true }),
        };
    }
    return null;
  }

  /** The database field a help window shows. */
  function helpSource(item) {
    if (!item || !window.DataManager) return null;
    const file = DataManager.isSkill(item)
      ? "Skills.json"
      : DataManager.isItem(item)
        ? "Items.json"
        : DataManager.isWeapon(item)
          ? "Weapons.json"
          : DataManager.isArmor(item)
            ? "Armors.json"
            : "";
    return file ? { file, pointer: `/${item.id}/description` } : null;
  }

  // Text without its escape codes, as \C[2] or the engine's converted form,
  // and with its spacing evened out.
  const plain = (text) =>
    String(text)
      .replace(/[\x1b\\](?:[A-Za-z]+(?:\[[^\]]*\])?|.)/g, "")
      .replace(/\s+/g, " ")
      .trim()
      .toLowerCase();
  // Text without its escape codes or any spacing, as a plugin that wraps
  // lines changes it, to find one text inside another.
  const squash = (text) => plain(text || "").replace(/ /g, "");

  /** A text as a window draws it, its escape codes converted. */
  function shown(window_, text) {
    try {
      return window_.convertEscapeCharacters(String(text || ""));
    } catch {
      // A plugin's escape code that fails here is compared as written.
      return String(text || "");
    }
  }

  /** Whether a line a help window drew is its entry's description: its
   * words in order, as a plugin that wraps, shrinks or trims the description
   * draws them, and not text a plugin adds, such as a line of stats. */
  function fromDescription(line, help) {
    const drawn = plain(line);
    if (!drawn) return false;
    let source = help.description;
    try {
      source = help.window.convertEscapeCharacters(source);
    } catch {
      // A plugin's escape code that fails here is compared as written.
    }
    source = plain(source);
    if (source.includes(drawn)) return true;
    const words = drawn.split(" ");
    let at = 0;
    for (const word of source.split(" "))
      if (word === words[at] && ++at === words.length) return true;
    return false;
  }

  /** The line of a window's text that was drawing. */
  function lineAt(textState) {
    const text = String(textState.text || "");
    let at = Math.min(Math.max((textState.index || 0) - 1, 0), text.length - 1);
    // MZ draws a line when it reaches the line's end.
    if (text[at] === "\n") at--;
    const start = text.lastIndexOf("\n", at) + 1;
    const end = text.indexOf("\n", start);
    return text.slice(start, end < 0 ? text.length : end);
  }

  // ---------------------------------------------------------------- errors

  function error(kind, message, stack = "") {
    const text = clip(message);
    const nwjs = NEEDS_NWJS.test(text);
    const key = "error " + text + " " + state.stop;
    if (seen.has(key)) return;
    seen.add(key);
    send(
      "error",
      where({
        kind: nwjs ? "nwjs" : kind,
        message: text,
        stack: clip(String(stack).split("\n").slice(0, 6).join("\n")),
        source: source(stack),
      }),
    );
  }

  window.addEventListener(
    "error",
    (event) => {
      // A file an element could not load, such as a script or an image.
      // The playtest blocks the network, so what the game asks of other
      // sites, such as a web font a style imports, never loads.
      const target = event.target;
      if (target instanceof Element) {
        const url = String(target.src || target.href || "");
        const local = url.match(/^game:\/\/game\/(.*)$/);
        if (local)
          error("load", "Failed to load: " + decodeURIComponent(local[1]));
        return;
      }
      error(
        "error",
        event.message || "Script error",
        event.error && event.error.stack ? event.error.stack : "",
      );
    },
    true,
  );
  window.addEventListener("unhandledrejection", (event) => {
    const reason = event.reason;
    error(
      "rejection",
      reason && reason.message ? reason.message : String(reason),
      reason && reason.stack ? reason.stack : "",
    );
  });
  const consoleError = console.error.bind(console);
  console.error = (...values) => {
    consoleError(...values);
    const first = values.find((value) => value instanceof Error);
    error(
      "console",
      values
        .map((value) => (value && value.message) || String(value))
        .join(" "),
      first ? first.stack : new Error().stack,
    );
  };

  // ---------------------------------------------------------------- hooks

  function after(owner, name, run) {
    const original = owner && owner[name];
    if (typeof original !== "function") return;
    owner[name] = function (...values) {
      const result = original.apply(this, values);
      try {
        run.call(this, values, result);
      } catch {
        // A hook never breaks the game it watches.
      }
      return result;
    };
  }

  function before(owner, name, run) {
    const original = owner && owner[name];
    if (typeof original !== "function") return;
    owner[name] = function (...values) {
      try {
        run.call(this, values);
      } catch {
        // A hook never breaks the game it watches.
      }
      return original.apply(this, values);
    };
  }

  // The source language's text, and whether its placeholder glyphs read as
  // missing characters, from the plan (util/playtest/run.reading).
  let reading = null;
  function sourceReading() {
    reading ||= {
      source: new RegExp(bridge.plan().source.pattern),
      placeholders: bridge.plan().source.placeholders,
    };
    return reading;
  }

  /** Source text or a placeholder glyph the game draws, once per screen. */
  function drawn(text, bitmap) {
    if (state.measuring) return;
    if (typeof text !== "string" && typeof text !== "number") return;
    text = String(text);
    const language = sourceReading();
    const placeholder = language.placeholders && PLACEHOLDER.test(text);
    if (text.replace(/\s/g, "").length < 2 && !placeholder) return;
    const left = language.source.test(text);
    if (!left && !placeholder) return;
    const stack = new Error().stack;
    const help =
      state.help && bitmap === state.help.window.contents ? state.help : null;
    // Another window may draw while a message is open, as a map's HUD does,
    // so the message's command is the source only of text the message
    // holds.
    const message =
      !help &&
      state.message &&
      window.$gameMessage &&
      $gameMessage.isBusy() &&
      squash(text) &&
      state.message.said.includes(squash(text))
        ? state.message
        : null;
    const choice =
      !help &&
      !message &&
      state.choices &&
      bitmap === state.choices.contents &&
      window.$gameMessage &&
      $gameMessage.isBusy()
        ? choiceSource(state.choices, text)
        : null;
    // A glyph a message draws is one finding per message, as the same glyph
    // in another command is a different line to fix; text no command holds
    // is one finding per screen.
    const data =
      (help && help.source) || (message && message.source) || choice || null;
    const key =
      "draw " +
      sceneName() +
      " " +
      (data ? `${data.file}#${data.pointer} ` : "") +
      text.replace(/\d+/g, "#");
    if (seen.has(key) || state.pending.some((row) => row.key === key)) return;
    state.pending.push({
      type: "japanese",
      key,
      bitmap,
      event: where({
        text: clip(text),
        glyph: !left,
        source: source(stack),
        ...(message && message.source && { data: message.source }),
        ...(help && help.source && { data: help.source }),
        ...(choice && { data: choice }),
      }),
    });
  }

  /** Text that runs past its window's contents. */
  function overflow(window_, textState, edge) {
    if (
      state.measuring ||
      !window_.contents ||
      /NameBox/.test(window_.constructor.name)
    )
      return;
    const text = window_._playtestText || textState.text || "";
    const key =
      "overflow " +
      window_.constructor.name +
      " " +
      edge +
      " " +
      String(text).replace(/\d+/g, "#");
    if (seen.has(key) || state.pending.some((row) => row.key === key)) return;
    // Text a plugin draws beside a description, such as a line of stats,
    // is not the description, so shortening it would fix nothing.
    const help =
      state.help &&
      state.help.window === window_ &&
      state.help.source &&
      fromDescription(lineAt(textState), state.help)
        ? state.help.source
        : null;
    const message =
      /Message/.test(window_.constructor.name) && state.message
        ? state.message.source
        : null;
    state.pending.push({
      type: "overflow",
      key,
      bitmap: window_.contents,
      event: where({
        window: window_.constructor.name,
        edge,
        text: clip(text),
        width: Math.round(window_.contentsWidth()),
        height: Math.round(window_.contentsHeight()),
        x: Math.round(textState.x),
        y: Math.round(textState.y + (textState.height || 0)),
        ...((help || message) && { data: help || message }),
        source: source(new Error().stack),
      }),
    });
  }

  /** A database entry a help window shows, kept once it is on screen, so a
   * description's line count counts only where the tour saw it cut off. */
  function described(window_, source) {
    const key = `help ${source.file}#${source.pointer}`;
    if (seen.has(key) || state.pending.some((row) => row.key === key)) return;
    state.pending.push({
      type: "help",
      key,
      bitmap: window_.contents,
      event: { data: source },
    });
  }

  /** How far down the contents the glyphs of a line reach, as
   * Bitmap.drawText centres them in the line: a window may size its contents
   * to the glyphs rather than the line, as Keke_PredictionSystem's action
   * view does. The line's own bottom where the glyphs can't be measured. */
  function inkBottom(bitmap, text, textState) {
    const line = textState.height || 0;
    try {
      const context = bitmap.context;
      context.save();
      context.font = bitmap._makeFontNameText();
      const descent = context.measureText(text).actualBoundingBoxDescent;
      context.restore();
      if (!Number.isFinite(descent)) return textState.y + line;
      return (
        textState.y +
        line / 2 +
        bitmap.fontSize * 0.35 +
        descent +
        (bitmap.outlineWidth || 0) / 2
      );
    } catch {
      return textState.y + line;
    }
  }

  /** Whether a window is a list with more rows than it shows, whose rows
   * below it the player scrolls to; a list whose rows can't be counted is
   * taken to scroll. */
  function scrolls(window_) {
    if (!(window.Window_Selectable && window_ instanceof Window_Selectable))
      return false;
    try {
      return !(window_.maxRows() <= window_.maxPageRows());
    } catch {
      return true;
    }
  }

  /** Where the last visible glyph of `text` ends, with the text drawn up to
   * `x`: spaces after it, such as a row padded for a plugin that wraps by
   * character, show nothing past it. `x` where they can't be measured. */
  function inkRight(bitmap, text, x) {
    const visible = text.replace(/\s+$/, "");
    if (visible === text) return x;
    try {
      return x - bitmap.measureTextWidth(text) + bitmap.measureTextWidth(visible);
    } catch {
      return x;
    }
  }

  /** The width of a window's contents its text may reach before the player
   * loses it: the room the window lays text out in, or less where its
   * contents bitmap is narrower, as after the window grew without new
   * contents, since the bitmap cuts off what it can't hold. */
  function visibleWidth(window_) {
    const width = window_.contentsWidth();
    const contents = window_.contents;
    return contents && contents.width > 0 ? Math.min(width, contents.width) : width;
  }

  /** Text a window drew past its contents; `text` is what it drew, and
   * nothing drawn, as at a closing line break, can't run past them. */
  function checkBounds(textState, drew, text) {
    if (!drew || this._playtestMeasuring || !/\S/.test(text)) return;
    const width = visibleWidth(this);
    const height = this.contentsHeight();
    // A window too small for a line only stands in for drawing elsewhere.
    if (width < 24 || height < 12) return;
    const right = inkRight(this.contents, text, textState.x);
    if (right > width + 2)
      overflow(this, { ...textState, x: right }, "right");
    // A list that scrolls shows its rows below the window when the player
    // scrolls to them, and a message goes on in a new page; a list that
    // can't scroll, such as a plugin's brief, cuts them off.
    else if (
      textState.y + (textState.height || 0) > height + 2 &&
      inkBottom(this.contents, text, textState) > height + 2 &&
      !scrolls(this) &&
      !(window.Window_Message && this instanceof Window_Message)
    )
      overflow(this, textState, "bottom");
  }

  /** Where text drawn in one call shows on its bitmap: its start and the
   * width of its ink, as MV/MZ squeeze it into its room (maxWidth) and
   * `align` places it there; MV reads a missing room as 0xffffffff, which
   * squeezes nothing. Null for text with nothing to see. */
  function inkSpan(bitmap, [text, x, y, maxWidth, lineHeight, align]) {
    const shown = String(text ?? "");
    const visible = shown.replace(/\s+$/, "");
    if (!/\S/.test(visible)) return null;
    let ink = bitmap.measureTextWidth(visible);
    let left = Number(x) || 0;
    if (maxWidth > 0 && maxWidth < 0xffffff) {
      if (align === "center")
        left += Math.max(0, (maxWidth - bitmap.measureTextWidth(shown)) / 2);
      else if (align === "right")
        left += Math.max(0, maxWidth - bitmap.measureTextWidth(shown));
      ink = Math.min(ink, maxWidth);
    }
    return {
      text: shown,
      left,
      ink,
      y: Number(y) || 0,
      height: Number(lineHeight) || Math.round((bitmap.fontSize || 28) * 1.25),
    };
  }

  /** Text a window draws in one call into its own contents, as a command's
   * name or a plugin's line of stats, that runs past what the player sees:
   * drawn with a room it is squeezed into it, so only its start and that
   * room can take it past. */
  function plainBounds(bitmap, values) {
    const window_ = boxes.owners.get(bitmap);
    if (
      !window_ ||
      window_.contents !== bitmap ||
      boxes.depth ||
      window_._playtestMeasuring ||
      state.measuring
    )
      return;
    const width = visibleWidth(window_);
    // A window too small for a line only stands in for drawing elsewhere.
    if (width < 24) return;
    const span = inkSpan(bitmap, values);
    if (span && span.left + span.ink > width + 2)
      overflow(
        window_,
        {
          text: span.text,
          index: span.text.length,
          x: Math.round(span.left + span.ink),
          y: span.y,
          height: span.height,
        },
        "right",
      );
  }

  // Text drawn on bitmaps no window holds, as a sprite's or a picture's
  // label, by bitmap, which the window checks never see; each capture
  // sends where it shows for the captures' scan (util/screen_scan).
  const SPRITE_TEXTS = 40;
  const spriteTexts = new WeakMap();

  /** Notes text drawn on a bitmap no window holds. */
  function spriteText(bitmap, values) {
    if (state.measuring || boxes.owners.get(bitmap)) return;
    const span = inkSpan(bitmap, values);
    if (!span) return;
    const found = spriteTexts.get(bitmap) || [];
    if (found.length >= SPRITE_TEXTS) return;
    found.push({
      text: clip(span.text),
      x: span.left,
      y: span.y,
      width: span.ink,
      height: span.height,
    });
    spriteTexts.set(bitmap, found);
  }

  /** What a capture shows, for its scan: each open window's frame and
   * padding, and where each sprite's text shows beside its sprite's frame,
   * all in screen pixels. */
  function layoutNow() {
    const found = { windows: [], texts: [] };
    const round = (values) => values.map((value) => Math.round(value));
    const stack = scene() ? [scene()] : [];
    while (stack.length && found.texts.length < 200) {
      const node = stack.pop();
      if (!node || node.visible === false) continue;
      const t = node.worldTransform;
      if (window.Window && node instanceof Window) {
        if (t && node.worldVisible && node.openness >= 255 && node.width > 0)
          found.windows.push({
            window: node.constructor.name,
            frame: round([t.tx, t.ty, node.width * t.a, node.height * t.d]),
            padding: Math.round((Number(node.padding) || 0) * t.a),
          });
      } else {
        const texts = node.bitmap && spriteTexts.get(node.bitmap);
        if (texts && t && node.worldVisible && node.worldAlpha > 0.05) {
          const frame = node._frame || {
            x: 0,
            y: 0,
            width: node.bitmap.width,
            height: node.bitmap.height,
          };
          const ax = ((node.anchor && node.anchor.x) || 0) * frame.width;
          const ay = ((node.anchor && node.anchor.y) || 0) * frame.height;
          const place = (px, py) => {
            const lx = px - frame.x - ax;
            const ly = py - frame.y - ay;
            return [t.a * lx + t.c * ly + t.tx, t.b * lx + t.d * ly + t.ty];
          };
          const [fx, fy] = place(frame.x, frame.y);
          const [gx, gy] = place(frame.x + frame.width, frame.y + frame.height);
          for (const row of texts) {
            const [x0, y0] = place(row.x, row.y);
            const [x1, y1] = place(row.x + row.width, row.y + row.height);
            found.texts.push({
              text: row.text,
              sprite: node.constructor.name,
              rect: round([x0, y0, x1 - x0, y1 - y0]),
              frame: round([fx, fy, gx - fx, gy - fy]),
            });
          }
        }
      }
      if (node.children) stack.push(...node.children);
    }
    return found;
  }

  // ---------------------------------------------------------------- boxes
  // ---------------------------------------------------------------- boxes

  // The layout check's text boxes (util/playtest/boxes.py): each window a
  // screen draws text in, apart for each Line widths entry its text is
  // fitted to. A box keeps the room its window gives a line, its tightest
  // translated line and how to show that line again for its capture.
  const BOX_CAPTURES = 160;
  // The rows of one list the survey shows, which bounds a huge database.
  const ROW_LIMIT = 1000;
  // The screens the survey opens before the ones plugins add; the title
  // comes last, since a game's own title may not lead back.
  const BOX_SCENES = [
    "Scene_Menu",
    "Scene_Item",
    "Scene_Skill",
    "Scene_Equip",
    "Scene_Status",
    "Scene_Options",
    "Scene_Save",
    "Scene_GameEnd",
    "Scene_Shop",
    "Scene_Battle",
  ];
  const boxes = {
    // Whether what windows of `scene` draw is recorded.
    on: false,
    scene: "",
    found: new Map(),
    // Each window's contents, and its place among the windows of its class
    // its screen made, which names it across runs.
    owners: new WeakMap(),
    ordinals: new WeakMap(),
    counts: new WeakMap(),
    origins: new WeakMap(),
    // The line each text a window lays out is on, and the text it lays out.
    lines: new WeakMap(),
    current: new WeakMap(),
    // Shows again what draws now, for its capture.
    context: null,
    // Inside text a window lays out itself, whose characters are its lines.
    depth: 0,
    // Each message the survey shows, which captures the lines it showed.
    show: 0,
    // Whether the screen's first capture was taken.
    opened: false,
    captures: 0,
    fitted: null,
  };

  const isMessage = (window_) =>
    !!window.Window_Message && window_ instanceof Window_Message;
  // Text without its escape codes, its spacing evened out.
  const bare = (text) =>
    String(text)
      .replace(/[\x1b\\](?:[A-Za-z]+(?:\[[^\]]*\])?|.)/g, "")
      .replace(/\s+/g, " ")
      .trim();

  /** Every window the scene shows, wherever it sits in the scene's tree. */
  function windows(root, found = []) {
    for (const child of (root && root.children) || []) {
      if (window.Window && child instanceof Window) found.push(child);
      windows(child, found);
    }
    return found;
  }

  /** Notes a window's contents, its place among the windows of its class
   * its screen made, and the plugin it comes from. */
  function own(window_) {
    if (window_.contents) boxes.owners.set(window_.contents, window_);
    if (boxes.ordinals.has(window_) || !scene()) return;
    const counts = boxes.counts.get(scene()) || new Map();
    boxes.counts.set(scene(), counts);
    const name = window_.constructor.name;
    boxes.ordinals.set(window_, counts.get(name) || 0);
    counts.set(name, (counts.get(name) || 0) + 1);
    const plugin = origin();
    if (plugin) boxes.origins.set(window_, plugin);
  }

  /** The calls that led here, deeper than an error's own stack keeps, as a
   * window's making runs through this page's hooks first. */
  function deepStack() {
    const limit = Error.stackTraceLimit;
    Error.stackTraceLimit = 40;
    try {
      return String(new Error().stack);
    } finally {
      Error.stackTraceLimit = limit;
    }
  }

  /** The plugin a window being made comes from: the first plugin in the
   * calls that construct it, as its class's or a plugin's change to it;
   * none for an engine window a plugin only opens or draws in. */
  function origin() {
    for (const line of deepStack().split("\n").slice(1)) {
      const file = /\/(js\/[^\s?#)]+\.js)/.exec(line);
      // This page's own calls name no game file.
      if (!file) continue;
      const called = /^\s*at (new \S+|\S+)/.exec(line)?.[1] || "";
      // Only the calls that make the window: its constructor and the
      // initialize and createContents it runs.
      if (!/^new |\.(initialize|createContents)$/.test(called)) return null;
      if (file[1].startsWith("js/plugins/")) return decodeURIComponent(file[1]);
    }
    return null;
  }

  /** A box's name: its screen, its window, the second of a class on one
   * screen numbered, and the Line widths entry its text is fitted to. */
  function boxId(window_, area) {
    const ordinal = boxes.ordinals.get(window_) || 0;
    return [
      boxes.scene,
      window_.constructor.name + (ordinal ? `#${ordinal + 1}` : ""),
      area,
    ]
      .filter(Boolean)
      .join("/");
  }

  /** Whether a line reads as translated: letters, and no source text. */
  function translatedLine(text) {
    const shown = bare(text);
    return (
      shown.replace(/\s/g, "").length >= 2 &&
      /\p{L}/u.test(shown) &&
      !sourceReading().source.test(shown)
    );
  }

  /** The Line widths entry a line is fitted to (util/rpgmaker_rewrap's
   * Box.area): a message's by its face, a help window's description, and
   * the game's other fitted text by its words; none for text DazedTL never
   * fits, such as a name or a menu's command. */
  function areaOf(window_, line) {
    if (isMessage(window_))
      return $gameMessage.faceName() ? "faceWidth" : "width";
    const help = state.help;
    if (
      help &&
      help.window === window_ &&
      help.source &&
      fromDescription(line, help)
    )
      return "listWidth";
    boxes.fitted ||= new Map(
      Object.entries((bridge.plan().boxes || {}).fitted || {}),
    );
    return boxes.fitted.get(squash(line)) || null;
  }

  /** The room a window gives a line it starts at `start`: the width it
   * gives the line (MZ), else up to its contents' right edge, where the
   * line is cut. MV draws a line a character at a time, a pixel or two
   * wider than a window it sized to the line, as its name box, measures
   * the line, so its padding holds them. */
  function roomOf(window_, start, width) {
    const contents = window_.contentsWidth();
    return Math.floor(width > 0 ? Math.min(width, contents - start) : contents - start);
  }

  /** Counts a line a window drew and keeps its tightest translated line,
   * with what shows it again and the plugin whose code drew it. */
  function keep(window_, area, text, width, room, kind, font = null) {
    const id = boxId(window_, area);
    let box = boxes.found.get(id);
    if (!box) {
      box = {
        id,
        scene: boxes.scene,
        window: window_.constructor.name,
        ...(area && { area }),
        owner: window_,
        lines: 0,
        widest: -Infinity,
        plugin: boxes.origins.get(window_) || drawnBy(window_.constructor.name),
      };
      boxes.found.set(id, box);
    }
    box.lines++;
    const translated = translatedLine(text);
    // Until a translated line shows, its widest line, shown again for its
    // capture as a translated one is.
    if (!box.line && width > box.widest)
      Object.assign(box, {
        widest: width,
        room,
        kind,
        font,
        show: boxes.context,
        shown: boxes.show,
        late: boxes.opened,
        capture: null,
      });
    // A line as tight as the kept one replaces it when only it can be shown
    // again, as a list's row draws first while its screen is set up.
    if (
      !translated ||
      (box.line &&
        (room - width > box.line.spare ||
          (room - width === box.line.spare && (box.show || !boxes.context))))
    )
      return;
    Object.assign(box, {
      room,
      kind,
      font,
      line: { text: clip(bare(text)), pixels: width, spare: room - width },
      show: boxes.context,
      shown: boxes.show,
      // Drawn after the screen's first capture, which may not show it.
      late: boxes.opened,
      capture: null,
    });
  }

  /** The plugin whose code of a window's own class drew what it draws now,
   * as one that redraws an engine window's rows; not one that only passes
   * every window's drawing on. */
  function drawnBy(name) {
    for (const line of deepStack().split("\n").slice(1)) {
      const file = /\/(js\/plugins\/[^\s?#)]+\.js)/.exec(line);
      const called = /^\s*at (\S+)/.exec(line)?.[1] || "";
      if (file && called.startsWith(`${name}.`))
        return decodeURIComponent(file[1]);
    }
    return null;
  }

  /** A text a window draws in one call, such as a list's row or a label,
   * in the room the call gives it. */
  function label(bitmap, [text, x, , maxWidth]) {
    const window_ = boxes.owners.get(bitmap);
    if (!window_ || state.measuring || sceneName() !== boxes.scene) return;
    const shown = String(text ?? "");
    if (!/\S/.test(shown)) return;
    const limit = window_.contentsWidth() - (Number(x) || 0);
    keep(
      window_,
      null,
      shown,
      Math.ceil(bitmap.measureTextWidth(shown)),
      Math.floor(maxWidth > 0 && maxWidth < limit ? maxWidth : limit),
      "label",
      [bitmap.fontFace, bitmap.fontSize],
    );
  }

  /** Follows a window laying out text from its first character. */
  function follow(window_, textState) {
    if (
      boxes.lines.has(textState) ||
      textState.drawing === false ||
      window_._playtestMeasuring ||
      state.measuring
    )
      return;
    boxes.lines.set(textState, {
      start: textState.startX ?? textState.left ?? textState.x ?? 0,
      from: textState.index || 0,
      width: textState.width,
    });
    boxes.current.set(window_, textState);
  }

  /** The line a window's text is on, as a new line starts or it ends. */
  function endLine(window_, textState) {
    const line = textState && boxes.lines.get(textState);
    if (!line || sceneName() !== boxes.scene) return;
    const text = String(textState.text || "");
    const at = text.indexOf("\n", line.from);
    const segment = text.slice(line.from, at < 0 ? text.length : at);
    line.from = at < 0 ? text.length : at + 1;
    if (!bare(segment)) return;
    keep(
      window_,
      areaOf(window_, segment),
      segment,
      Math.ceil(textState.x - line.start),
      roomOf(window_, line.start, line.width),
      "text",
    );
  }

  /** Keeps a bitmap's font and colors while `run` measures with it. */
  function keepFont(bitmap, run) {
    const fields = [
      "fontFace",
      "fontSize",
      "fontBold",
      "fontItalic",
      "textColor",
      "outlineColor",
      "outlineWidth",
    ];
    const saved = fields.map((field) => bitmap[field]);
    try {
      return run();
    } finally {
      fields.forEach((field, at) => (bitmap[field] = saved[at]));
    }
  }

  /** How wide a window draws a line, its codes as the window draws them:
   * MZ measures it, MV draws it below its contents. */
  function lineWidth(window_, text) {
    state.measuring = true;
    try {
      return keepFont(window_.contents, () =>
        Math.ceil(
          window_.textSizeEx
            ? window_.textSizeEx(text).width
            : window_.drawTextEx(text, 0, window_.contents.height),
        ),
      );
    } finally {
      state.measuring = false;
    }
  }

  /** About how wide a line draws in a window's own font, without laying it
   * out: picking what to show runs no message code, such as a pause. */
  function plainWidth(window_, text) {
    let shown = String(text || "");
    try {
      shown = window_.convertEscapeCharacters(shown);
    } catch {
      // A plugin's escape code that fails here is measured as written.
    }
    const icons = (shown.match(/\x1bI\[\d+\]/gi) || []).length;
    return keepFont(window_.contents, () => {
      window_.resetFontSettings();
      return (
        window_.contents.measureTextWidth(bare(shown)) +
        icons * ((window.ImageManager && ImageManager.iconWidth) || 32)
      );
    });
  }

  /** The widest of the layout check's prose lines in a box's font, as long
   * as the box's Line widths entry, which turns its room into the
   * characters that entry counts. */
  function sampleWidth(box) {
    const samples = (bridge.plan().boxes || {}).sample || {};
    const lines = (samples[box.area || ""] || samples[""] || {}).lines || [];
    const window_ = box.owner;
    const contents = window_.contents;
    if (box.kind === "label" && box.font)
      return keepFont(contents, () => {
        [contents.fontFace, contents.fontSize] = box.font;
        return Math.max(
          0,
          ...lines.map((line) => Math.ceil(contents.measureTextWidth(line))),
        );
      });
    keepFont(contents, () => {
      window_.resetFontSettings();
      box.font = [contents.fontFace, contents.fontSize];
    });
    return Math.max(0, ...lines.map((line) => lineWidth(window_, line)));
  }

  /** Why a box is shown again, or "" when the record proved it as it is:
   * new, its room or font changed, a line tighter than the one proven, or
   * another tightest line, as after a fix, whose capture the record's
   * would not show. */
  function due(box, proven) {
    if (!proven) return "new";
    if (proven.room !== box.room) return "room";
    if (proven.font !== (box.font || []).join(" ")) return "font";
    const line = box.line || null;
    const was = proven.line || null;
    if (line && (!was || line.spare < was.spare)) return "tighter line";
    if (line?.text !== was?.text || line?.spare !== was?.spare) return "line";
    return "";
  }

  /** One capture of the box survey, of `bitmap` or the screen now. */
  function boxShot(bitmap) {
    if (boxes.captures >= BOX_CAPTURES) return null;
    try {
      const data = (bitmap || SceneManager.snap()).canvas.toDataURL(
        "image/jpeg",
        0.82,
      );
      const name = `${String(++boxes.captures).padStart(3, "0")}-box`;
      send("capture", { name, stop: state.stop, scene: sceneName(), data });
      return name;
    } catch {
      return null;
    }
  }

  const provenBoxes = () => (bridge.plan().boxes || {}).proven || {};

  /** Captures the boxes whose tightest line the message on screen shows,
   * while it shows, when they are due. */
  function captureShown() {
    const proven = provenBoxes();
    const showing = [...boxes.found.values()].filter(
      (box) => box.shown === boxes.show && !box.sent,
    );
    for (const box of showing) box.sample = sampleWidth(box);
    if (!showing.some((box) => due(box, proven[box.id]))) return;
    const capture = boxShot();
    for (const box of showing) box.capture = capture;
  }

  /** Captures each due box of a screen whose tightest line has no capture
   * yet: the screen shown again as it drew the line, the screen now, or as
   * it opened. A screen whose state does not last, as a battle's turn,
   * captures each part while it holds. */
  async function captureDue(name, opened) {
    const proven = provenBoxes();
    let still = null;
    for (const box of boxes.found.values()) {
      if (box.scene !== name || box.sent || box.capture) continue;
      try {
        box.sample = sampleWidth(box);
      } catch {
        box.sample = 0;
      }
      if (!due(box, proven[box.id])) continue;
      if (box.show)
        try {
          box.show();
          await frames(3);
          await steady();
          box.capture = boxShot();
        } catch {
          // The box is sent without a capture.
        }
      else if (box.late) {
        await steady();
        box.capture = boxShot();
      } else box.capture = still ||= boxShot(opened);
    }
  }

  /** Waits while a window of the screen opens or closes, whose text a
   * capture would not show yet. */
  const steady = () =>
    until(
      () =>
        !windows(scene()).some((window_) => window_._opening || window_._closing),
      2,
    );

  /** Sends what a screen's boxes hold, each due one with a capture of its
   * tightest line, as `captureDue` or a message the survey showed took. */
  async function finish(name, opened) {
    await captureDue(name, opened);
    const proven = provenBoxes();
    for (const box of boxes.found.values()) {
      if (box.scene !== name || box.sent) continue;
      box.sent = true;
      const why = due(box, proven[box.id]);
      const capture = box.capture;
      send("box", {
        id: box.id,
        scene: box.scene,
        window: box.window,
        ...(box.area && { area: box.area }),
        ...(box.plugin && { plugin: box.plugin }),
        room: box.room,
        sample: box.sample,
        font: (box.font || []).join(" "),
        lines: box.lines,
        ...(box.line && { line: box.line }),
        shown: !!why,
        ...(why && { why }),
        ...(why && capture && { capture }),
      });
    }
  }

  /** A box, or a screen of boxes, the survey could not show, with why. */
  function unseen(id, why) {
    send("box", { id, scene: id.split("/")[0], seen: false, why });
  }

  /** Shows each row of a list in turn, with its help, as the survey reads
   * them; `ready` sets the screen up for the list first, as its category. */
  function rowsNow(list, ready = () => {}) {
    if (!list || !list.maxItems) return;
    const count = Math.min(list.maxItems(), ROW_LIMIT);
    for (let index = 0; index < count; index++) {
      const show = () => {
        ready();
        list.select(index);
        // MZ scrolls a list to its cursor only when asked, drawing the rows
        // it scrolls to.
        if (list.ensureCursorVisible) list.ensureCursorVisible(false);
        if (list._helpWindow && list.updateHelp) list.updateHelp();
      };
      boxes.context = show;
      try {
        show();
      } catch {
        // A row a plugin can't show stays unseen.
      }
    }
    boxes.context = null;
  }

  /** The rows of each list a screen shows, the way the player reaches
   * them: the engine's own screens by their categories, others as open. */
  const surveyors = {
    Scene_Item(current) {
      const categories = current._categoryWindow;
      const list = current._itemWindow;
      for (let at = 0; categories && at < categories.maxItems(); at++) {
        const ready = () => {
          categories.select(at);
          list.setCategory(categories.currentSymbol());
        };
        ready();
        rowsNow(list, ready);
      }
    },
    Scene_Skill(current) {
      const types = current._skillTypeWindow;
      const list = current._itemWindow;
      for (let at = 0; types && at < types.maxItems(); at++) {
        const ready = () => {
          types.select(at);
          list.setStypeId(types.currentExt());
        };
        ready();
        rowsNow(list, ready);
      }
    },
    Scene_Equip(current) {
      const slots = current._slotWindow;
      const list = current._itemWindow;
      rowsNow(slots);
      for (let at = 0; slots && at < slots.maxItems(); at++) {
        const ready = () => {
          slots.select(at);
          list.setSlotId(at);
          list.show();
        };
        ready();
        rowsNow(list, ready);
      }
    },
    Scene_Shop(current) {
      const ready = () => {
        if (!current._buyWindow.visible) current.commandBuy();
      };
      ready();
      rowsNow(current._buyWindow, ready);
    },
  };

  /** The rows of every list a screen shows open. */
  function surveyRows(current) {
    for (const window_ of windows(current))
      if (
        window.Window_Selectable &&
        window_ instanceof Window_Selectable &&
        window_.visible &&
        window_.isOpen()
      )
        rowsNow(window_);
  }

  /** The battle's text boxes at its commands: the party's and an actor's,
   * and the skill and item lists with their help. */
  async function surveyBattle(config) {
    const troop = firstTroop();
    if (!troop) return unseen("Scene_Battle", "The game has no troop with enemies.");
    if (!$gameParty.members().length && $dataActors[1]) $gameParty.addActor(1);
    backdrop(config);
    startBattle(troop.id);
    try {
      if (!(await until(() => isScene("Scene_Battle"), 20)))
        return unseen("Scene_Battle", "The battle did not start.");
      const current = scene();
      const asks = () =>
        current._partyCommandWindow.active || current._actorCommandWindow.active;
      // Its start messages, as "A slime appeared!", wait for OK.
      for (let wait = 0; wait < 40 && !asks() && !state.crashed; wait++)
        if ($gameMessage.isBusy()) await press("ok");
        else await frames(15);
      if (!asks())
        return unseen("Scene_Battle", "The battle did not ask for commands.");
      await frames(10);
      const opened = SceneManager.snap();
      boxes.opened = true;
      // Each part is captured while it holds: the turn moves on.
      rowsNow(current._partyCommandWindow);
      await captureDue("Scene_Battle", opened);
      if (current._partyCommandWindow.active) {
        current.commandFight();
        await until(() => current._actorCommandWindow.active, 10);
        await frames(4);
      }
      const actor = current._actorCommandWindow;
      rowsNow(actor);
      await captureDue("Scene_Battle", opened);
      for (const [symbol, list, open, close] of [
        ["skill", current._skillWindow, "commandSkill", "onSkillCancel"],
        ["item", current._itemWindow, "commandItem", "onItemCancel"],
      ]) {
        const at = actor.findSymbol(symbol);
        if (at < 0 || !list) continue;
        const ready = () => {
          if (list.visible) return;
          actor.select(at);
          current[open]();
        };
        ready();
        rowsNow(list, ready);
        await captureDue("Scene_Battle", opened);
        current[close]();
      }
      await finish("Scene_Battle", opened);
    } finally {
      state.backdrop = null;
      if (isScene("Scene_Battle") && !state.crashed) {
        BattleManager.abort();
        await until(() => !isScene("Scene_Battle"), 15);
      }
    }
  }

  /** Opens screen `name` the way the game does: a shop with goods to
   * sell, and SceneGlossary's screen, which reads the glossary its opener
   * chose and stops the game without one, on the game's first glossary,
   * as its menu command and GLOSSARY_CALL choose it. */
  function openScreen(name) {
    if (name === "Scene_Glossary" && $gameParty.setSelectedGlossaryType) {
      $gameParty.clearGlossaryIndex();
      $gameParty.setSelectedGlossaryType(null, 0);
    }
    SceneManager.push(window[name]);
    if (name === "Scene_Shop") SceneManager.prepareNextScene(goods(), false);
  }

  /** Opens one screen with every list's rows shown in turn and sends its
   * boxes; a screen that would not open is a box unseen. */
  async function survey(name, config) {
    const stop = state.stop;
    // A screen that stops the game keeps its name, so the tour goes on
    // without it (harness/main.cjs `recover`).
    doing(`screen ${name}`);
    boxes.on = true;
    boxes.opened = false;
    boxes.scene = name;
    try {
      if (name === "Scene_Battle") return await surveyBattle(config);
      if (typeof window[name] !== "function")
        return unseen(name, `The game has no ${name}.`);
      openScreen(name);
      if (!(await until(() => isScene(name), 10)))
        return unseen(
          name,
          `${name} did not open; the game showed ${sceneName() || "nothing"}.`,
        );
      await settle();
      const opened = SceneManager.snap();
      boxes.opened = true;
      try {
        (surveyors[name] || surveyRows)(scene());
      } catch (problem) {
        unseen(`${name}/rows`, `Its lists could not be shown: ${problem.message}`);
      }
      boxes.context = null;
      await finish(name, opened);
    } finally {
      boxes.on = false;
      boxes.context = null;
      // A screen that stopped the game keeps its name for the restart.
      if (!state.crashed) {
        doing(stop);
        await back();
      }
    }
  }

  /** Back to the map the survey opened a screen from, the way it came. */
  async function back() {
    if (isScene("Scene_Map")) return;
    if (!SceneManager.isSceneChanging() && SceneManager._stack.length)
      SceneManager.pop();
    if (await until(() => isScene("Scene_Map"), 5)) await settle();
    else await leave("Scene_Map");
  }

  /** Shows a message the survey sets up and captures the boxes whose
   * tightest line it shows, then closes it. */
  async function present(setup, ready, close = () => {}) {
    const message = scene()._messageWindow;
    if (!message) return false;
    await until(
      () =>
        !$gameMessage.isBusy() &&
        !$gameMap.isEventRunning() &&
        message.isClosed(),
      20,
    );
    boxes.show++;
    setup();
    const shown = await fast(() => until(ready, 20));
    if (shown) {
      await frames(4);
      captureShown();
    }
    close();
    message.pause = false;
    message.terminateMessage();
    await until(() => !$gameMessage.isBusy() && message.isClosed(), 5);
    return shown;
  }

  /** Whether the message window finished drawing its text. */
  const messageDrawn = () => {
    const message = scene()._messageWindow;
    return message.isOpen() && !message._textState && message.pause;
  };

  /** The candidate whose `texts` draw widest in `window_`, by its
   * translated texts: before a game is translated, by its source text, so
   * its box still shows. */
  function widest(candidates, window_, texts) {
    const translated = candidates.filter((candidate) =>
      texts(candidate).some(translatedLine),
    );
    let best = null;
    let most = -1;
    for (const candidate of translated.length ? translated : candidates) {
      const shown = texts(candidate).filter((text) =>
        translated.length ? translatedLine(text) : bare(text),
      );
      const width = Math.max(-1, ...shown.map((text) => plainWidth(window_, text)));
      if (width > most) [best, most] = [candidate, width];
    }
    return best;
  }

  /** The message whose widest translated row draws widest, as its Show Text
   * shows it: beside its face for `faceWidth`. */
  async function showMessage(candidates) {
    const message = scene()._messageWindow;
    const chosen =
      message && widest(candidates, message, (candidate) => candidate.rows);
    if (!chosen) return;
    await present(() => {
      const [face, index] = chosen.face || ["", 0];
      $gameMessage.setFaceImage(face, index);
      $gameMessage.setBackground(chosen.background || 0);
      $gameMessage.setPositionType(chosen.position ?? 2);
      if ($gameMessage.setSpeakerName)
        $gameMessage.setSpeakerName(chosen.speaker || "");
      for (const row of chosen.rows) $gameMessage.add(row);
    }, messageDrawn);
  }

  /** The speaker whose name draws widest, in the name box: MZ's, or one a
   * plugin adds, by the speaker or the name code its messages give. */
  async function showName(names) {
    const box = windows(scene()).find((window_) =>
      /NameBox/i.test(window_.constructor.name),
    );
    const chosen =
      box && widest(names, box, (name) => [name.speaker || name.name]);
    if (!chosen || (chosen.speaker && !$gameMessage.setSpeakerName)) return;
    await present(() => {
      $gameMessage.setFaceImage("", 0);
      if ($gameMessage.setSpeakerName)
        $gameMessage.setSpeakerName(chosen.speaker || "");
      $gameMessage.add(chosen.code || "…");
    }, messageDrawn);
  }

  /** The choice list whose widest choice draws widest. */
  async function showChoices(sets) {
    const message = scene()._messageWindow;
    const list =
      scene()._choiceListWindow || (message && message._choiceWindow);
    const chosen = list && widest(sets, list, (set) => set.choices);
    if (!chosen) return;
    await present(
      () => {
        $gameMessage.setChoices(
          chosen.choices,
          chosen.defaultType ?? 0,
          chosen.cancelType ?? -1,
        );
        $gameMessage.setChoiceBackground(chosen.background ?? 0);
        $gameMessage.setChoicePositionType(chosen.positionType ?? 2);
      },
      () => list.isOpen() && list.active,
      () => {
        list.deactivate();
        list.close();
        $gameMessage.clear();
      },
    );
  }

  function install() {
    // MZ pauses while the page lacks focus; this page never has it.
    SceneManager.isGameActive = () => true;
    // Faster play runs more game updates for each frame drawn, as the
    // engine itself does to catch up after a slow frame.
    if (SceneManager.determineRepeatNumber) {
      const repeat = SceneManager.determineRepeatNumber;
      SceneManager.determineRepeatNumber = function (...values) {
        return repeat.apply(this, values) * state.speed;
      };
    } else
      before(SceneManager, "updateMain", function () {
        if (this._accumulator !== undefined && this._deltaTime)
          this._accumulator += (state.speed - 1) * this._deltaTime;
      });
    // MV's engine shows the error it caught without the error itself, whose
    // stack names the plugin that threw it.
    let caught = null;
    before(SceneManager, "catchException", ([problem]) => {
      caught = problem;
    });
    after(Graphics, "printError", ([name, message, cause]) => {
      const thrown = cause || (caught?.message === message ? caught : null);
      const stack = thrown?.stack;
      caught = null;
      state.crashed = `${name}: ${message}`;
      error("crash", `${name}: ${message}`, stack || "");
    });
    after(Graphics, "printLoadingError", ([url]) =>
      error("load", `Failed to load: ${url}`),
    );
    after(SceneManager, "stop", () => {
      state.crashed ||= "The game stopped.";
    });
    after(Bitmap.prototype, "drawText", function (values) {
      drawn(values[0], this);
      plainBounds(this, values);
      spriteText(this, values);
      if (boxes.on && !boxes.depth) label(this, values);
    });
    // A bitmap cleared shows none of the text drawn on it before.
    after(Bitmap.prototype, "clear", function () {
      spriteTexts.delete(this);
    });
    after(Bitmap.prototype, "clearRect", function ([x, y, width, height]) {
      const found = spriteTexts.get(this);
      if (found)
        spriteTexts.set(
          this,
          found.filter(
            (row) =>
              row.x + row.width <= x ||
              row.x >= x + width ||
              row.y + row.height <= y ||
              row.y >= y + height,
          ),
        );
    });
    // Which window a bitmap is the contents of, for the layout check's
    // boxes, and the lines of the text a window lays out itself.
    after(Window_Base.prototype, "initialize", function () {
      own(this);
    });
    after(Window_Base.prototype, "createContents", function () {
      own(this);
    });
    before(Window_Base.prototype, "processCharacter", function ([textState]) {
      if (boxes.on && textState) follow(this, textState);
    });
    before(Window_Base.prototype, "processNewLine", function ([textState]) {
      if (boxes.on) endLine(this, textState);
    });
    before(Window_Message.prototype, "onEndOfText", function () {
      if (boxes.on) endLine(this, this._textState);
    });
    const updateMessage = Window_Message.prototype.updateMessage;
    if (typeof updateMessage === "function")
      Window_Message.prototype.updateMessage = function (...values) {
        boxes.depth++;
        try {
          return updateMessage.apply(this, values);
        } finally {
          boxes.depth--;
        }
      };
    // Which database entry a help window draws, set before it draws.
    const setItem = Window_Help.prototype.setItem;
    Window_Help.prototype.setItem = function (item) {
      state.item = {
        window: this,
        source: helpSource(item),
        description: String((item && item.description) || ""),
      };
      try {
        return setItem.call(this, item);
      } finally {
        state.item = null;
      }
    };
    before(Window_Help.prototype, "setText", function () {
      const item = state.item && state.item.window === this ? state.item : null;
      state.help = {
        window: this,
        source: item && item.source,
        description: item ? item.description : "",
      };
      if (item && item.source) described(this, item.source);
    });
    // A pass that only measures, MZ's drawing false or MV's text drawn below
    // the contents, can't overflow.
    const drawTextEx = Window_Base.prototype.drawTextEx;
    Window_Base.prototype.drawTextEx = function (text, x, y, ...rest) {
      const measuring = this._playtestMeasuring;
      const textBefore = this._playtestText;
      const laying = boxes.current.get(this);
      this._playtestMeasuring =
        measuring || (this.contents && y >= this.contents.height);
      this._playtestText = text;
      boxes.current.delete(this);
      boxes.depth++;
      try {
        return drawTextEx.call(this, text, x, y, ...rest);
      } finally {
        // The text's last line ends with it.
        if (boxes.on) endLine(this, boxes.current.get(this));
        boxes.depth--;
        if (laying) boxes.current.set(this, laying);
        else boxes.current.delete(this);
        this._playtestMeasuring = measuring;
        this._playtestText = textBefore;
      }
    };
    if (Window_Base.prototype.flushTextState) {
      // MZ draws a line's text at once, from the buffer the flush empties.
      before(Window_Base.prototype, "flushTextState", function ([textState]) {
        this._playtestFlushed = String(textState.buffer || "");
      });
      after(Window_Base.prototype, "flushTextState", function ([textState]) {
        checkBounds.call(
          this,
          textState,
          textState.drawing !== false,
          this._playtestFlushed,
        );
      });
    } else
      after(
        Window_Base.prototype,
        "processNormalCharacter",
        function ([textState]) {
          const text = String(textState.text || "");
          checkBounds.call(
            this,
            textState,
            true,
            text[textState.index - 1] || "",
          );
        },
      );
    before(Window_Message.prototype, "startMessage", function () {
      state.messages++;
      const speaker = $gameMessage.speakerName
        ? $gameMessage.speakerName()
        : "";
      state.message = {
        source: messageSource(),
        // What the message window and its name box draw.
        said: squash(shown(this, `${$gameMessage.allText()}\n${speaker}`)),
      };
      // The opening played again after a crash was counted the first time.
      if (state.stop === "resume") return;
      send(
        "message",
        where({
          text: clip($gameMessage.allText()),
          ...(state.message.source && { data: state.message.source }),
        }),
      );
    });
    // The choice list draws its choices as it starts.
    before(Window_ChoiceList.prototype, "start", function () {
      state.choices = this;
    });
    // A choice's help (MPP_ChoiceEX) shows in the message window, which
    // starts a new page when the help needs more rows than it shows: the
    // rows before it are gone before the player reads them.
    before(Window_Message.prototype, "newPage", function ([textState]) {
      if (
        textState &&
        textState.index > 0 &&
        $gameMessage.isChoiceHelp &&
        $gameMessage.isChoiceHelp()
      )
        overflow(this, textState, "bottom");
    });
    after(Window_ChoiceList.prototype, "start", () => {
      state.choiceLists++;
      if (state.stop !== "resume")
        send("choice", where({ choices: $gameMessage.choices().map(clip) }));
    });
    // MZ names the background in Sprite_Battleback, MV in Spriteset_Battle.
    const backdrops = window.Sprite_Battleback
      ? Sprite_Battleback.prototype
      : Spriteset_Battle.prototype;
    for (const [name, at] of [
      ["battleback1Name", 0],
      ["battleback2Name", 1],
    ]) {
      const original = backdrops[name];
      if (typeof original === "function")
        backdrops[name] = function (...values) {
          return state.backdrop && !$gameMap[name]()
            ? state.backdrop[at]
            : original.apply(this, values);
        };
    }
    after(Window_BattleLog.prototype, "addText", ([text]) => {
      send("battle", where({ text: clip(text) }));
    });
  }

  // Before main.js, so this runs ahead of the engine's own load handler,
  // which boots the game.
  window.addEventListener(
    "load",
    () => {
      try {
        install();
      } catch (problem) {
        error(
          "harness",
          "The playtest could not hook the game: " + problem.message,
          problem.stack,
        );
      }
      // The tour waits for the game to start, and starts where the plan
      // says: past the stops an earlier window played.
      tour(bridge.plan()).catch((problem) =>
        send("stop", {
          id: state.stop,
          status: "failed",
          note: problem.message,
          crashed: true,
        }),
      );
    },
    true,
  );

  // ---------------------------------------------------------------- timing

  function frames(count = 1) {
    const target = (Graphics.frameCount || 0) + count;
    const started = Date.now();
    return new Promise((resolve) => {
      const check = () =>
        (Graphics.frameCount || 0) >= target ||
        Date.now() - started > count * 100 + 1000
          ? resolve()
          : setTimeout(check, 8);
      check();
    });
  }

  async function until(test, seconds) {
    const deadline = Date.now() + seconds * 1000;
    while (Date.now() < deadline) {
      if (state.crashed) throw new Crash(state.crashed);
      try {
        if (test()) return true;
      } catch {
        // Not ready yet.
      }
      await frames(1);
    }
    return false;
  }

  class Crash extends Error {}

  // ---------------------------------------------------------------- input

  function key(name, type) {
    const [code, keyName] = KEYS[name];
    const event = new KeyboardEvent(type, {
      key: keyName,
      bubbles: true,
      cancelable: true,
    });
    Object.defineProperty(event, "keyCode", { get: () => code });
    Object.defineProperty(event, "which", { get: () => code });
    document.dispatchEvent(event);
  }

  async function press(name) {
    await flush();
    key(name, "keydown");
    await frames(3);
    key(name, "keyup");
    await frames(3);
  }

  // ---------------------------------------------------------------- captures

  /** Whether a bitmap is on screen: a visible sprite in the scene shows it,
   * such as a window's contents, inside the screen. */
  function onScreen(bitmap) {
    if (!bitmap) return true;
    const stack = scene() ? [scene()] : [];
    while (stack.length) {
      const node = stack.pop();
      if (
        node.bitmap === bitmap &&
        node.worldVisible &&
        node.worldAlpha > 0.05
      ) {
        const bounds = node.getBounds();
        if (
          bounds.width > 0 &&
          bounds.x < Graphics.width &&
          bounds.y < Graphics.height &&
          bounds.x + bounds.width > 0 &&
          bounds.y + bounds.height > 0
        )
          return true;
      }
      if (node.visible !== false && node.children) stack.push(...node.children);
    }
    return false;
  }

  /** One capture of the screen, named for what it shows, or none once the
   * run holds its limit or the screen can't be read. */
  function snapshot(kind) {
    if (state.captures >= CAPTURE_LIMIT) return null;
    try {
      // Lossless, so the scan reads glyph edges as the player sees them.
      const data = SceneManager.snap().canvas.toDataURL("image/png");
      const name = `${String(++state.captures).padStart(3, "0")}-${kind}`;
      let layout = null;
      try {
        layout = layoutNow();
      } catch {
        // A scene the layout can't read still gets its picture.
      }
      send("capture", {
        name,
        stop: state.stop,
        scene: sceneName(),
        data,
        ...(layout && { layout }),
      });
      return name;
    } catch {
      return null;
    }
  }

  /** Records what the tour found since it last looked, once it is on
   * screen, with one capture of the screen; a finding on a bitmap nobody
   * sees is dropped. The tour looks before it changes anything. */
  async function flush() {
    if (!state.pending.length) return;
    // A fade in or out shows nothing yet.
    for (
      let wait = 0;
      wait < 30 && scene() && scene()._fadeDuration > 0;
      wait++
    )
      await frames(1);
    await frames(2);
    const shown = state.pending
      .splice(0, state.pending.length)
      .filter((row) => !seen.has(row.key) && onScreen(row.bitmap));
    if (!shown.length) return;
    // An entry a help window shows is no finding, so it takes no capture.
    const finding = shown.find((row) => row.type !== "help");
    const name = finding ? snapshot(finding.type) : null;
    for (const row of shown) {
      seen.add(row.key);
      send(row.type, { ...row.event, ...(name && { capture: name }) });
    }
  }

  function visited() {
    const name = sceneName();
    if (name && !state.scenes.has(name)) {
      state.scenes.add(name);
      state.pending.push({
        type: "scene",
        key: "scene " + name,
        bitmap: null,
        event: where(),
      });
    }
  }

  // ---------------------------------------------------------------- scenes

  const scene = () => SceneManager._scene;
  // A plugin may name a screen by a global holding a class of another name.
  const isScene = (name) =>
    !!scene() &&
    !SceneManager.isSceneChanging() &&
    (scene().constructor.name === name || scene().constructor === window[name]);

  /** The windows of the current scene that take input now. */
  function activeWindows() {
    const layer = scene() && scene()._windowLayer;
    return layer
      ? layer.children.filter(
          (child) =>
            window.Window_Selectable &&
            child instanceof Window_Selectable &&
            child.active &&
            child.visible &&
            child.isOpen(),
        )
      : [];
  }

  async function settle(seconds = 10) {
    await until(
      () =>
        scene() &&
        !SceneManager.isSceneChanging() &&
        scene().isStarted?.() !== false &&
        scene().isActive?.() !== false,
      seconds,
    );
    await frames(10);
    visited();
  }

  /** Shows each row of a list once, so a help window draws every entry. */
  async function everyRow(list) {
    if (!list || !list.maxItems) return 0;
    const count = list.maxItems();
    for (let index = 0; index < count; index++) {
      await flush();
      list.select(index);
      if (list.ensureCursorVisible) list.ensureCursorVisible(false);
      if (list.callUpdateHelp) list.callUpdateHelp();
      await frames(1);
    }
    return count;
  }

  /** Leaves the current scene the way the player does, then by force. */
  async function leave(target = "Scene_Map") {
    for (let tries = 0; tries < 12 && !isScene(target); tries++) {
      await press("cancel");
      await frames(8);
    }
    if (!isScene(target)) {
      // A screen opened by force keeps the map beneath it, as one the
      // player opens does: the map starts with no scene beneath, and
      // leaving a screen with nothing beneath quits the game.
      if (target !== "Scene_Map" && !SceneManager._stack.length)
        SceneManager._stack.push(Scene_Map);
      SceneManager.goto(window[target]);
      await settle();
    }
  }

  /** Whether a window takes input, once it has opened and the scene has
   * faded in. */
  async function takesInput(window_) {
    await flush();
    return until(() => window_.isOpenAndActive() && !scene().isBusy(), 5);
  }

  /** Chooses a command by its symbol, with the arrow keys where possible. */
  async function choose(window_, symbol) {
    const index = window_.findSymbol(symbol);
    if (index < 0) return false;
    await takesInput(window_);
    window_.select(index);
    await frames(2);
    await press("ok");
    return true;
  }

  /** Opens each entry of a menu in turn and shows every row of the list it
   * fills, such as each item category's items. */
  async function eachEntry(menu, list) {
    for (let index = 0; index < menu.maxItems(); index++) {
      menu.select(index);
      await press("ok");
      await everyRow(list);
      await press("cancel");
    }
  }

  /** Shows every row of each list a menu screen holds, as a player scrolls
   * through them, and returns the part of the screen it could not reach, or
   * null. A plugin may rebuild a screen without one of its standard
   * windows, as EquipScene_Extension drops the equip screen's commands and
   * opens on its slots: the tour then starts from the list the screen opens
   * on, or shows the lists that take input. */
  async function exploreScene(name) {
    const current = scene();
    let missed = null;
    if (name === "Scene_Item" && current._categoryWindow) {
      await eachEntry(current._categoryWindow, current._itemWindow);
    } else if (name === "Scene_Skill" && current._skillTypeWindow) {
      await eachEntry(current._skillTypeWindow, current._itemWindow);
    } else if (name === "Scene_Equip" && current._slotWindow) {
      const commands = current._commandWindow;
      const slots = commands
        ? await choose(commands, "equip")
        : await takesInput(current._slotWindow);
      if (slots) await eachEntry(current._slotWindow, current._itemWindow);
      else
        missed = `the equipment lists of ${name}, whose ${commands ? "commands hold no Equip" : "slots never took input"}`;
    } else if (name === "Scene_Options" && current._optionsWindow) {
      await everyRow(current._optionsWindow);
    } else {
      for (const list of activeWindows()) await everyRow(list);
    }
    await frames(10);
    return missed;
  }

  /** A stop's result with the parts of screens it could not reach, which
   * the report lists among its gaps. */
  function reached(result, missed) {
    return missed.length ? { ...result, missed } : result;
  }

  // ---------------------------------------------------------------- stops

  const stops = {};

  stops.title = async () => {
    const ready = await until(
      () =>
        scene() && !/Boot/.test(sceneName()) && !SceneManager.isSceneChanging(),
      60,
    );
    if (!ready)
      return { status: "failed", note: "The game did not finish starting." };
    await settle();
    return { status: "done", note: sceneName() };
  };

  stops["new-game"] = async () => {
    if (isScene("Scene_Title") && scene()._commandWindow) {
      await until(
        () => scene()._commandWindow.isOpen() && scene()._commandWindow.active,
        20,
      );
      await choose(scene()._commandWindow, "newGame");
    } else if (!isScene("Scene_Map")) {
      await press("ok");
    }
    const ok = await until(() => isScene("Scene_Map"), 30);
    await settle();
    return ok
      ? { status: "done" }
      : {
          status: "failed",
          note: `New Game led to ${sceneName()}, not a map.`,
        };
  };

  /** Plays through what the game shows by itself: messages, the first
   * choice of each list, inputs and battles, until the player can move. */
  /** Runs a part of the tour with the game four times as fast. */
  async function fast(run) {
    const speed = state.speed;
    state.speed = 4;
    try {
      return await run();
    } finally {
      state.speed = speed;
    }
  }

  /** Rests on each choice of a list that shows help (MPP_ChoiceEX) until
   * its help has drawn, once a list, so the help is seen and its fit checked:
   * picking a choice at once shows none. */
  async function showHelp(list) {
    if (
      state.helped === state.choiceLists ||
      !$gameMessage.isChoiceHelp ||
      !$gameMessage.isChoiceHelp()
    )
      return;
    state.helped = state.choiceLists;
    const box = scene()._messageWindow;
    for (let index = 0; index < list.maxItems(); index++) {
      list.select(index);
      // Drawn once it ends, or stays where it is, as at a pause.
      for (let wait = 0, still = 0, at = -1; wait < 120 && still < 10; wait++) {
        await frames(1);
        const now = box && box._textState ? box._textState.index : -1;
        still = now === at ? still + 1 : 0;
        at = now;
      }
      await flush();
    }
  }

  function play(seconds, quiet = 60) {
    return fast(() => playing(seconds, quiet));
  }

  async function playing(seconds, quiet) {
    const deadline = Date.now() + seconds * 1000;
    const first = state.messages;
    let calm = 0;
    let idle = 0;
    while (Date.now() < deadline) {
      const messages = state.messages - first;
      if (state.crashed) throw new Crash(state.crashed);
      visited();
      const name = sceneName();
      if (SceneManager.isSceneChanging()) {
        await frames(2);
      } else if (name === "Scene_Battle") {
        await battle(30);
      } else if (name === "Scene_Name") {
        scene().onInputOk();
        await frames(10);
      } else if (name === "Scene_Gameover") {
        return {
          messages,
          calm: false,
          note: "Play ended in a game over.",
        };
      } else if (window.$gameMessage && $gameMessage.isBusy()) {
        calm = 0;
        const list = activeWindows().find((window_) =>
          /Choice/.test(window_.constructor.name),
        );
        if (list) {
          await showHelp(list);
          list.select(0);
        }
        await press("ok");
      } else if (
        name === "Scene_Map" &&
        !$gameMap.isEventRunning() &&
        !$gamePlayer.isTransferring()
      ) {
        if (++calm >= quiet) return { messages, calm: true };
        await flush();
        await frames(1);
      } else if (name !== "Scene_Map") {
        // A scene a plugin opened, such as a tutorial page.
        await frames(30);
        await press("ok");
        await frames(10);
        if (sceneName() === name) await press("cancel");
      } else {
        // An event may wait for OK without a message, such as over a
        // picture; OK starts nothing while an event runs.
        if (++idle % 30 === 0) await press("ok");
        calm = 0;
        await frames(2);
      }
    }
    return { messages: state.messages - first, calm: false };
  }

  /** Plays the event running on the map as the player answers it, and
   * ends it if it runs on past `seconds`: the rest of the tour needs the map
   * to itself, as when the player can move. */
  async function finishEvent(seconds) {
    const result = await play(seconds);
    if (!result.calm && isScene("Scene_Map")) {
      $gameMessage.clear();
      $gameMap._interpreter.clear();
      await frames(10);
    }
    return result;
  }

  stops.opening = async (options) => {
    const result = await finishEvent(options.opening || 120);
    if (result.calm)
      return {
        status: "done",
        note: `${result.messages} messages until the player could move.`,
      };
    return {
      status: "done",
      note:
        result.note ||
        `${result.messages} messages, then the tour ended the opening event to go on.`,
    };
  };

  /** Starts a battle with the engine's own Battle Processing command, which
   * plugins extend. */
  function startBattle(troopId) {
    const interpreter = new Game_Interpreter();
    interpreter.setup(
      [
        { code: 301, indent: 0, parameters: [0, troopId, true, true] },
        { code: 0, indent: 0, parameters: [] },
      ],
      0,
    );
    interpreter.executeCommand();
  }

  /** One of every item, weapon and armor, and each actor's skill types'
   * skills, so every description draws once; only in memory and the tour's
   * own save. */
  function stock() {
    if (!$gameParty.members().length && $dataActors[1]) $gameParty.addActor(1);
    for (const [list, amount] of [
      [$dataItems, 1],
      [$dataWeapons, 1],
      [$dataArmors, 1],
    ])
      for (const item of list)
        if (item && item.name && $gameParty.numItems(item) < 1)
          $gameParty.gainItem(item, amount);
    for (const actor of $gameParty.members()) {
      // MV lists an actor's skill types only as added ones.
      const types = new Set(
        actor.skillTypes ? actor.skillTypes() : actor.addedSkillTypes(),
      );
      for (const skill of $dataSkills)
        if (
          skill &&
          skill.name &&
          types.has(skill.stypeId) &&
          !actor.isLearnedSkill(skill.id)
        )
          actor.learnSkill(skill.id);
    }
  }

  stops.menu = async () => {
    stock();
    SceneManager.push(Scene_Menu);
    if (
      !(await until(
        () =>
          isScene("Scene_Menu") &&
          (!scene()._commandWindow || scene()._commandWindow.active),
        20,
      ))
    )
      return { status: "failed", note: "The menu did not open." };
    await settle();
    if (!scene()._commandWindow)
      return {
        status: "skipped",
        note: "The menu has no command window to open its screens from.",
      };
    const opened = [];
    const missed = [];
    const symbols = scene()
      ._commandWindow._list.map((command, index) => ({ ...command, index }))
      .filter(
        (command) =>
          command.enabled &&
          !["save", "gameEnd", "formation"].includes(command.symbol),
      );
    for (const command of symbols) {
      if (!isScene("Scene_Menu")) {
        await leave("Scene_Menu");
        if (!isScene("Scene_Menu")) {
          SceneManager.push(Scene_Menu);
          await settle();
        }
      }
      const menu = scene();
      menu._commandWindow.activate();
      menu._commandWindow.select(command.index);
      await press("ok");
      await frames(4);
      if (
        isScene("Scene_Menu") &&
        menu._statusWindow &&
        menu._statusWindow.active
      ) {
        menu._statusWindow.select(0);
        await press("ok");
      }
      if (
        !(await until(
          () => !isScene("Scene_Menu") && !SceneManager.isSceneChanging(),
          5,
        ))
      )
        continue;
      await settle();
      // A command that runs a common event, as TorigoyaMZ_CommonMenu's do,
      // goes to the map, where the event may open a screen of its own.
      for (
        let wait = 0;
        wait < 60 && isScene("Scene_Map") && $gameMap.isEventRunning();
        wait++
      )
        await frames(1);
      await settle();
      if (isScene("Scene_Map")) {
        await finishEvent(30);
        continue;
      }
      const name = sceneName();
      opened.push(name);
      const part = await exploreScene(name);
      if (part && !missed.includes(part)) missed.push(part);
      await leave("Scene_Menu");
    }
    await leave("Scene_Map");
    return reached(
      { status: "done", note: [...new Set(opened)].join(", ") },
      missed,
    );
  };

  stops["save-load"] = async () => {
    if (!$gameSystem.isSaveEnabled()) $gameSystem.enableSave();
    const at = { map: $gameMap.mapId(), x: $gamePlayer.x, y: $gamePlayer.y };
    SceneManager.push(Scene_Save);
    if (
      !(await until(
        () => isScene("Scene_Save") && scene()._listWindow.active,
        20,
      ))
    )
      return { status: "failed", note: "The save screen did not open." };
    await settle();
    const list = scene()._listWindow;
    if (list.selectSavefile) list.selectSavefile(1);
    else list.select(0);
    await press("ok");
    if (!(await until(() => isScene("Scene_Map"), 20)))
      return { status: "failed", note: "Saving did not return to the map." };
    await settle();
    SceneManager.push(Scene_GameEnd);
    await until(
      () => isScene("Scene_GameEnd") && scene()._commandWindow.active,
      20,
    );
    await settle();
    await choose(scene()._commandWindow, "toTitle");
    if (
      !(await until(
        () =>
          isScene("Scene_Title") &&
          scene()._commandWindow &&
          scene()._commandWindow.active,
        30,
      ))
    )
      return {
        status: "failed",
        note: "Game End did not return to the title.",
      };
    await settle();
    const title = scene()._commandWindow;
    if (!(await choose(title, "continue")))
      return { status: "failed", note: "The title has no Continue." };
    if (
      !(await until(
        () => isScene("Scene_Load") && scene()._listWindow.active,
        20,
      ))
    )
      return {
        status: "failed",
        note:
          "The load screen did not open from the title's Continue" +
          (DataManager.isAnySavefileExists()
            ? ` (${title._list.map((command) => command.symbol + (command.enabled ? "" : " off")).join(", ")}).`
            : ", because the game found no save after saving."),
      };
    await settle();
    const load = scene()._listWindow;
    if (load.selectSavefile) load.selectSavefile(1);
    else load.select(0);
    await press("ok");
    if (!(await until(() => isScene("Scene_Map"), 30)))
      return { status: "failed", note: "Loading did not reach the map." };
    await settle();
    const back =
      $gameMap.mapId() === at.map &&
      $gamePlayer.x === at.x &&
      $gamePlayer.y === at.y;
    return back
      ? { status: "done" }
      : {
          status: "failed",
          note: "The loaded game is not where it was saved.",
        };
  };

  /** Every named item, weapon and armor as a shop's goods. */
  function goods() {
    const found = [];
    for (const [type, list] of [
      [0, $dataItems],
      [1, $dataWeapons],
      [2, $dataArmors],
    ])
      for (const item of list)
        if (item && item.name) found.push([type, item.id, 0, 0]);
    return found;
  }

  stops.shop = async () => {
    openScreen("Scene_Shop");
    if (
      !(await until(() => isScene("Scene_Shop") && activeWindows().length, 20))
    )
      return { status: "failed", note: "The shop did not open." };
    await settle();
    // A plugin may open the shop on its list of goods.
    if (
      scene()._buyWindow.active ||
      (await choose(scene()._commandWindow, "buy"))
    ) {
      await frames(4);
      await everyRow(scene()._buyWindow);
      await press("cancel");
    }
    await frames(4);
    if (
      isScene("Scene_Shop") &&
      scene()._commandWindow.active &&
      (await choose(scene()._commandWindow, "sell"))
    ) {
      const categories = scene()._categoryWindow;
      for (
        let index = 0;
        categories && index < categories.maxItems();
        index++
      ) {
        categories.select(index);
        await press("ok");
        await everyRow(scene()._sellWindow);
        await press("cancel");
      }
    }
    await leave("Scene_Map");
    return { status: "done", note: `${goods().length} goods` };
  };

  /** Fights with the first command of each window, or a skill now and then,
   * until the battle ends or time runs out. */
  function battle(seconds) {
    return fast(() => fighting(seconds));
  }

  async function fighting(seconds) {
    const deadline = Date.now() + seconds * 1000;
    let turn = 0;
    while (isScene("Scene_Battle") || SceneManager.isSceneChanging()) {
      if (state.crashed) throw new Crash(state.crashed);
      if (Date.now() > deadline) {
        BattleManager.abort();
        await until(() => !isScene("Scene_Battle"), 15);
        return false;
      }
      const current = scene();
      if (!current || !current._partyCommandWindow) {
        await frames(4);
        continue;
      }
      visited();
      if (current._partyCommandWindow.active) {
        await choose(current._partyCommandWindow, "fight");
      } else if (current._actorCommandWindow.active) {
        turn++;
        const skill =
          turn % 3 === 0 &&
          current._actorCommandWindow.findSymbol("skill") >= 0;
        if (skill) {
          await choose(current._actorCommandWindow, "skill");
          await frames(4);
          if (current._skillWindow.active) {
            await everyRow(current._skillWindow);
            const usable = [
              ...Array(current._skillWindow.maxItems()).keys(),
            ].find((index) =>
              current._skillWindow.isEnabled(
                // MV's skill list has no itemAt.
                current._skillWindow.itemAt
                  ? current._skillWindow.itemAt(index)
                  : current._skillWindow._data[index],
              ),
            );
            if (usable === undefined) await press("cancel");
            else {
              current._skillWindow.select(usable);
              await press("ok");
            }
          }
        } else if (!(await choose(current._actorCommandWindow, "attack")))
          await press("ok");
      } else if (activeWindows().length) {
        await press("ok");
      } else {
        // Battle text and cut-ins may wait for OK, as messages do.
        await press("ok");
        await frames(4);
      }
    }
    return true;
  }

  /** A battle the tour starts on a map that names no background shows one
   * the game ships, or none, never the engine's default the game may lack. */
  function backdrop(options) {
    state.backdrop = options.battlebacks || ["", ""];
  }

  /** The first troop with an enemy that has a name. */
  const firstTroop = () =>
    $dataTroops.find(
      (row) =>
        row &&
        row.members &&
        row.members.some(
          (member) =>
            $dataEnemies[member.enemyId] && $dataEnemies[member.enemyId].name,
        ),
    );

  stops.battle = async (options) => {
    const troop = firstTroop();
    if (!troop)
      return { status: "skipped", note: "The game has no troop with enemies." };
    if (!$gameParty.members().length && $dataActors[1]) $gameParty.addActor(1);
    backdrop(options);
    startBattle(troop.id);
    if (!(await until(() => isScene("Scene_Battle"), 20)))
      return { status: "failed", note: "The battle did not start." };
    await settle();
    const ended = await battle(options.battle || 60);
    state.backdrop = null;
    await settle();
    return {
      status: "done",
      note: `Troop ${troop.id}${ended ? "" : ", stopped after the time allowed"}`,
    };
  };

  /** The screens plugins add, but one other screens build on, such as a
   * custom menu framework's, which shows nothing of its own, those in
   * `skip`, such as one that stopped the game before it started again, and
   * a second name a plugin gives a screen, which opens as the first. */
  function pluginScenes(skip = []) {
    const classes = Object.getOwnPropertyNames(window).filter(
      (name) =>
        /^Scene_/.test(name) &&
        !ENGINE_SCENES.has(name) &&
        typeof window[name] === "function" &&
        window[name].prototype instanceof Scene_Base,
    );
    return classes.filter(
      (name) =>
        !skip.includes(name) &&
        !(
          window[name].name !== name &&
          classes.includes(window[name].name) &&
          window[window[name].name] === window[name]
        ) &&
        !classes.some(
          (other) =>
            other !== name && window[other].prototype instanceof window[name],
        ),
    );
  }

  stops.screens = async (config) => {
    const opened = [];
    const names = pluginScenes(config.skip).filter(
      (name) => !state.scenes.has(name),
    );
    for (const name of names) {
      const stop = state.stop;
      // A screen that fails keeps its name here, so its errors and a crash
      // name it.
      doing(`screen ${name}`);
      openScreen(name);
      if (await until(() => isScene(name), 10)) {
        await settle();
        await exploreScene(name);
        opened.push(name);
      }
      doing(stop);
      await leave("Scene_Map");
    }
    return {
      status: "done",
      note: opened.length
        ? opened.join(", ")
        : "No plugin defines a screen of its own.",
      screens: names,
    };
  };

  // The layout check's text boxes on the map: the windows the map shows of
  // its own, such as a HUD, then the message window with and without a
  // face, the name box and the choice list, each showing the game's
  // tightest translated line for it.
  stops["boxes-map"] = async (config) => {
    const plan = config.boxes || {};
    boxes.on = true;
    boxes.opened = false;
    boxes.scene = "Scene_Map";
    try {
      // Drawn again, as they drew before their text counted.
      for (const window_ of windows(scene()))
        if (
          !isMessage(window_) &&
          window_.visible &&
          window_.openness > 0 &&
          typeof window_.refresh === "function"
        )
          try {
            window_.refresh();
          } catch {
            // A window that can't draw again has no box.
          }
      const opened = SceneManager.snap();
      boxes.opened = true;
      const messages = plan.messages || {};
      await showMessage(messages.width || []);
      await showMessage(messages.faceWidth || []);
      await showName(plan.names || []);
      await showChoices(plan.choices || []);
      await finish("Scene_Map", opened);
    } finally {
      boxes.on = false;
    }
    return { status: "done" };
  };

  // Every other screen's text boxes: the engine's, the battle's at its
  // commands, each a plugin adds, then the title's.
  stops["boxes-screens"] = async (config) => {
    stock();
    const done = new Set([...(config.surveyed || []), ...(config.skip || [])]);
    const opened = [];
    for (const name of [
      ...BOX_SCENES,
      ...pluginScenes(config.skip),
      "Scene_Title",
    ]) {
      if (done.has(name)) continue;
      await survey(name, config);
      opened.push(name);
      send("surveyed", { scene: name });
    }
    return { status: "done", note: opened.join(", ") };
  };

  stops.end = async () => {
    SceneManager.push(Scene_GameEnd);
    await until(
      () => isScene("Scene_GameEnd") && scene()._commandWindow.active,
      20,
    );
    await choose(scene()._commandWindow, "toTitle");
    const ok = await until(() => isScene("Scene_Title"), 30);
    await settle();
    return ok
      ? { status: "done" }
      : { status: "failed", note: "Game End did not return to the title." };
  };

  /** A stop the assistant asked for. */
  async function custom(step, options) {
    if (!isScene("Scene_Map")) await leave("Scene_Map");
    for (const [id, value] of Object.entries(step.switches || {}))
      $gameSwitches.setValue(Number(id), !!value);
    for (const [id, value] of Object.entries(step.variables || {}))
      $gameVariables.setValue(Number(id), value);
    const missed = [];
    if (step.do === "map") {
      $gamePlayer.reserveTransfer(step.map, step.x || 0, step.y || 0, 2, 0);
      await until(
        () =>
          isScene("Scene_Map") &&
          $gameMap.mapId() === step.map &&
          !$gamePlayer.isTransferring(),
        30,
      );
    } else if (step.do === "event") {
      if (step.map && $gameMap.mapId() !== step.map) {
        $gamePlayer.reserveTransfer(step.map, step.x || 0, step.y || 0, 2, 0);
        await until(
          () =>
            isScene("Scene_Map") &&
            $gameMap.mapId() === step.map &&
            !$gamePlayer.isTransferring(),
          30,
        );
      }
      const event = $gameMap.event(step.event);
      if (!event)
        return {
          status: "failed",
          note: `Map ${$gameMap.mapId()} has no event ${step.event}.`,
        };
      event.start();
    } else if (step.do === "common-event") {
      if (!$dataCommonEvents[step.common])
        return {
          status: "failed",
          note: `The game has no common event ${step.common}.`,
        };
      $gameTemp.reserveCommonEvent(step.common);
    } else if (step.do === "battle") {
      backdrop(options);
      startBattle(step.troop);
      await until(() => isScene("Scene_Battle"), 20);
      await battle(options.battle || 60);
      state.backdrop = null;
    } else if (step.do === "scene") {
      if (typeof window[step.scene] !== "function")
        return { status: "failed", note: `The game has no ${step.scene}.` };
      openScreen(step.scene);
      if (await until(() => isScene(step.scene), 10)) {
        await settle();
        const part = await exploreScene(step.scene);
        if (part) missed.push(part);
      }
      await leave("Scene_Map");
    } else if (step.do === "script") {
      await new Function(step.script)();
    } else if (step.do === "text") {
      return await showText(step);
    } else {
      return { status: "failed", note: `Unknown stop: ${step.do}` };
    }
    const result = await play(step.seconds || 60, 30);
    return reached(
      { status: "done", note: `${result.messages} messages` },
      missed,
    );
  }

  /** Shows a layout check's lines in the window it names, measures them
   * against the room that window gives text, and captures the screen. */
  async function showText(step) {
    let shown;
    let left;
    let right = 0;
    if (step.window === "help") {
      SceneManager.push(Scene_Item);
      if (!(await until(() => isScene("Scene_Item"), 10)))
        return { status: "failed", note: "The item screen did not open." };
      await settle();
      shown = scene()._helpWindow;
      if (!shown)
        return { status: "failed", note: "The item screen has no help window." };
      shown.setText(step.lines.join("\n"));
      // MZ draws help text inside its item padding; MV inside its text padding.
      left = right = shown.itemPadding ? shown.itemPadding() : shown.textPadding();
    } else {
      // A closed window places itself for the next message, face or none.
      await until(
        () =>
          !$gameMessage.isBusy() &&
          !$gameMap.isEventRunning() &&
          scene()._messageWindow.isClosed(),
        20,
      );
      const [face, index] = step.face || ["", 0];
      $gameMessage.setFaceImage(face, index);
      if ($gameMessage.setSpeakerName) $gameMessage.setSpeakerName(step.speaker || "");
      for (const line of step.lines) $gameMessage.add(line);
      const drawn = await fast(() =>
        until(() => {
          const message = scene()._messageWindow;
          return message.isOpen() && !message._textState && message.pause;
        }, 20),
      );
      shown = scene()._messageWindow;
      if (!drawn)
        return { status: "failed", note: "The message did not finish drawing." };
      // MZ reads the text state; MV and plugins that wrap it with
      // `function () { ... arguments ... }` pass it on or ignore it.
      left = shown.newLineX({ rtl: false });
    }
    await frames(4);
    const measure = (line) =>
      Math.ceil(shown.textSizeEx ? shown.textSizeEx(line).width : shown.textWidth(line));
    const widest = Math.max(...step.lines.map(measure));
    const room = Math.floor(shown.contentsWidth() - left - right);
    const rows = Math.floor(shown.contentsHeight() / shown.lineHeight());
    // The characters the game's font lacks, as wide as this window's font
    // and its fallbacks draw them here.
    const glyphs = step.glyphs?.length
      ? Object.fromEntries(step.glyphs.map((glyph) => [glyph, measure(glyph)]))
      : undefined;
    // A probe the record proved as it measures now is not captured again.
    const proven = provenBoxes()[step.id];
    const again =
      !proven ||
      proven.characters !== step.characters ||
      proven.room !== room ||
      proven.rows !== rows ||
      proven.widest !== widest;
    const capture = again ? snapshot("layout") : null;
    send("layout", {
      stop: state.stop,
      title: step.title,
      window: step.window,
      characters: step.characters,
      face: !!(step.face && step.face[0]),
      lines: step.lines.length,
      rows,
      widest,
      room,
      ...(glyphs && { glyphs }),
      ...(capture && { capture }),
      ...(!again && { shown: false }),
    });
    if (step.window === "help") await leave("Scene_Map");
    else {
      shown.pause = false;
      shown.terminateMessage();
      await until(() => !$gameMessage.isBusy() && shown.isClosed(), 5);
    }
    return {
      status: "done",
      note: `${widest} of ${room} pixels on ${step.lines.length} of ${rows} rows`,
    };
  }

  // ---------------------------------------------------------------- tour

  async function tour(config) {
    const plan = config.stops;
    // After a crash the page starts over; later stops need a game running,
    // with the map to themselves as the opening leaves it.
    const resume = config.from || 0;
    if (resume && !["title", "new-game"].includes(plan[resume]?.id)) {
      doing("resume");
      try {
        await stops.title();
        await stops["new-game"]();
        if (plan[resume].id !== "opening") await stops.opening(config);
      } catch (problem) {
        send("stop", {
          index: resume,
          id: plan[resume].id,
          status: "failed",
          note: `The game could not start again: ${problem.message}`,
          crashed: true,
        });
        return;
      }
    }
    for (let index = resume; index < plan.length; index++) {
      const step = plan[index];
      doing(step.id);
      send("start", { index, id: step.id });
      const started = Date.now();
      let result;
      try {
        if (state.crashed) throw new Crash(state.crashed);
        result = step.do
          ? await custom(step, config)
          : await stops[step.id](config);
      } catch (problem) {
        result = {
          status: "failed",
          note:
            problem instanceof Crash
              ? `The game stopped: ${problem.message}`
              : `The stop failed: ${problem.message}`,
          crashed: problem instanceof Crash,
        };
        if (!(problem instanceof Crash))
          error("harness", `${step.id}: ${problem.message}`, problem.stack);
      }
      try {
        await flush();
      } catch {
        // The stop's result stands without its last capture.
      }
      send("stop", {
        index,
        id: step.id,
        seconds: (Date.now() - started) / 1000,
        ...result,
      });
      if (result.crashed) return;
      // Every later stop starts on the map.
      if (!["title", "new-game", "end"].includes(step.id))
        try {
          if (!isScene("Scene_Map")) await leave("Scene_Map");
        } catch (problem) {
          if (problem instanceof Crash) return;
        }
    }
    send("done", {});
  }

  window.__playtest = {
    /** Records what is on screen now, as the tour does before it moves. */
    look: flush,
    /** The layout check's text boxes of the screen on view, as its survey
     * reads them: what its windows draw after `open` is sent at `close`. */
    boxes: {
      open() {
        Object.assign(boxes, { on: true, scene: sceneName(), opened: true });
      },
      async close() {
        await finish(boxes.scene, null);
        boxes.on = false;
      },
    },
    /** What the tour is doing, which the launcher's --trace writes. */
    debug() {
      let windows = [];
      try {
        windows = activeWindows().map((window_) => window_.constructor.name);
      } catch {
        // No scene yet.
      }
      return {
        stop: state.stop,
        scene: sceneName(),
        windows,
        message: !!(window.$gameMessage && $gameMessage.isBusy()),
        event: !!(
          window.$gameMap &&
          $gameMap.isEventRunning &&
          $gameMap.isEventRunning()
        ),
        battle: window.BattleManager ? BattleManager._phase : "",
        busy:
          window.BattleManager && BattleManager._logWindow
            ? [
                BattleManager._logWindow.isBusy(),
                BattleManager._spriteset && BattleManager._spriteset.isBusy(),
                BattleManager._spriteset &&
                  BattleManager._spriteset.isAnimationPlaying(),
                !!BattleManager._subject,
                BattleManager._logWindow._waitMode,
                BattleManager._logWindow._waitCount,
                BattleManager._logWindow._methods
                  .slice(0, 3)
                  .map((method) => method.name),
                !!BattleManager._logWindow.parent,
                BattleManager._logWindow.update ===
                  Window_BattleLog.prototype.update,
              ]
            : null,
      };
    },
  };
})();
