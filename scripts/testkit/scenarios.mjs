// The ready-made scenarios scripts/scenario.mjs builds. Each names its steps
// as a user takes them; a scenario that continues another starts with its
// steps.
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { execFile, execFileSync, spawn, spawnSync } from "node:child_process";
import { python } from "../dependencies.mjs";
import { electronOf } from "./app.mjs";
import { Page, until } from "./cdp.mjs";
import {
  contentFolder,
  gameName,
  gameOptions,
  makeGame,
  makeRelease,
  release,
} from "./games.mjs";
import {
  keyedLines,
  model,
  recordedRequests,
  sourceLines,
  translate,
  translated,
} from "./provider.mjs";
import {
  chooseFile,
  chooseFolder,
  connect,
  openGame,
  setUp,
  translateTask,
  applyTask,
  buildPatch,
  playtestPanel,
  selectShown,
} from "./journey.mjs";
import { playKirikiri } from "./kirikiri.mjs";
import { entries } from "../zip.mjs";

/**
 * The scenario's Python running `args` with the options the app hands an
 * assistant: UTF-8 mode and the profile's bytecode cache, so nothing compiles
 * into the checkout (backend/dazedtl/system.py).
 */
export const pythonCommand = (state, ...args) => [
  state.env?.DAZEDTL_PYTHON || python,
  "-X",
  "utf8",
  "-X",
  `pycache_prefix=${path.join(state.profile, "python-cache")}`,
  ...args,
];

/** Runs a pythonCommand and returns its output. */
const runPython = ([file, ...args]) =>
  execFileSync(file, args, {
    encoding: "utf8",
    maxBuffer: 64 * 1024 * 1024,
  });

/** Runs a Python script of the scenario's checkout, as an assistant's shell does. */
const run = (state, script, ...args) =>
  runPython(pythonCommand(state, path.join(state.root, script), ...args));

/** The project helper command for `project`, as an assistant's task runs it. */
export const helperCommand = (state, project) =>
  pythonCommand(
    state,
    path.join(state.root, "scripts/project.py"),
    "--workspace",
    path.join(state.profile, "workspace"),
    "--project",
    project,
  );

/** The scripted worker of the Plugin files task whose Copy handed out
 * `lines`, as a pythonCommand. */
export const pluginAssistant = (state, project, lines) =>
  pythonCommand(
    state,
    path.join(import.meta.dirname, "plugin_assistant.py"),
    lines,
    "--game",
    state.game,
    "--helper-json",
    JSON.stringify(helperCommand(state, project)),
  );

/** Runs the project helper with `args` and reads its JSON reply. */
async function helper(page, state, ...args) {
  const project = (await page.call("workspace_snapshot")).application.project;
  return JSON.parse(runPython([...helperCommand(state, project.id), ...args]));
}

const open = [
  "Open the game with Guided steps",
  ({ page, state }) =>
    openGame(page, {
      root: state.root,
      inspect: state.app.inspect,
      game: state.game,
    }),
];
const setup = [
  [
    "Set up the game",
    async ({ page, state }) => {
      await setUp(page);
      // The game's own settings, such as the event-text patterns its
      // findings would save, as the project holds them once set up.
      const own = gameOptions(state.variants);
      if (Object.keys(own).length) await saveEngineOptions(page, own);
    },
  ],
  [
    "Connect the stand-in provider",
    ({ page, state }) => connect(page, state.provider.url),
  ],
];
const translateAll = [
  [
    "Translate and apply the database",
    async ({ page }) => {
      await page.click("3Translate");
      await translateTask(page, "Database files", { failed: true });
      await applyTask(page, "Database files");
    },
  ],
  [
    "Translate and apply maps and events",
    async ({ page }) => {
      // Lines a variant has the stand-in refuse fail their run.
      await translateTask(page, "Maps & events", { failed: true });
      // A run that saved nothing new leaves Apply disabled, or away when it
      // saved nothing at all.
      const apply = /^Apply \(\d+\)$/;
      const next = await until("Maps & events' Apply to settle", async () => {
        if (await page.locate(apply)) return "apply";
        const text = await page.text();
        return (
          (!/Apply \(\d+\)/.test(text) ||
            text.includes("Nothing new to apply.")) &&
          "skip"
        );
      });
      if (next === "apply") await applyTask(page, "Maps & events");
    },
  ],
];

const plamoRequests = [
  "Check LM Studio got only requests PLaMo's template takes, each answered",
  ({ state }) => {
    const chats = recordedRequests(path.join(state.work, "provider")).filter(
      (item) =>
        item.method === "POST" &&
        item.route === "/chat/completions" &&
        /plamo-3-translate/.test(item.body?.model ?? ""),
    );
    if (!chats.length) throw new Error("No PLaMo request reached LM Studio.");
    const refused = chats.find((item) => item.status !== 200);
    if (refused)
      throw new Error(
        `PLaMo's template refused a request: ${JSON.stringify(refused.body).slice(0, 600)}`,
      );
    // One line a call: no JSON payload for it to translate as text.
    const json = chats.find((item) =>
      /"Line\d+"/.test(item.body.messages.at(-1).content),
    );
    if (json)
      throw new Error(
        `A call carried a JSON payload: ${json.body.messages.at(-1).content}`,
      );
    const actor = gameJson(state, "Actors.json")[1];
    if (!translated(actor.name) || !translated(actor.profile))
      throw new Error(
        `The database wasn't translated: ${actor.name}, ${actor.profile}`,
      );
  },
];

const narrowWidths = [
  "Narrow the Line widths and check the long message pages whole",
  async ({ page, state }) => {
    // Applied at the stock widths, the message is not laid out for 24.
    const applied = messageRows(state);
    if (cells(state, applied).every((width) => width <= 24))
      throw new Error("The message was already narrow before the widths.");
    const snapshot = await page.call("workspace_snapshot");
    const { id } = snapshot.application.project;
    const { preferences } = snapshot.guided;
    const values = {
      ...preferences.values,
      widths: { ...preferences.values.widths, width: 24, messageRows: 2 },
    };
    await page.call("guided_save_options", {
      project_id: id,
      revision: preferences.revision,
      values,
    });
    // Saving widths fits the applied text in the background.
    await until("the long message to page at the narrow widths", async () => {
      const rows = messageRows(state);
      return (
        rows.length > 2 &&
        cells(state, rows).every((width) => width <= 24) &&
        rows
      );
    });
    // Every character stays, the spaces between lines aside: English and
    // Japanese, which breaks between characters, alike.
    const shown = messageRows(state);
    const letters = (rows) => rows.join("").replace(/\s+/g, "");
    if (letters(shown) !== letters(applied))
      throw new Error(`The paged message lost text: ${shown.join(" | ")}`);
  },
];

/** Saves `options` over the open Guided project's engine options, as its
 * settings and task choices save them, then loads the window again, so the
 * next choice it saves starts from them as a user's would, and returns it to
 * the Translation page. */
async function saveEngineOptions(page, options) {
  const snapshot = await page.call("workspace_snapshot");
  const { preferences } = snapshot.guided;
  await page.call("guided_save_options", {
    project_id: snapshot.application.project.id,
    revision: preferences.revision,
    values: {
      ...preferences.values,
      engine_options: { ...preferences.values.engine_options, ...options },
    },
  });
  // The window adopts a newer save on its next look, which a click made
  // sooner would miss, saving its choice over the older one.
  await page.evaluate("window.dazedtlBeforeReload = true");
  await page.send("Page.reload");
  await until("the window to load again", () =>
    page
      .evaluate(
        "!window.dazedtlBeforeReload && document.body.innerText.includes('App ready')",
      )
      .catch(() => false),
  );
  await page.click("Translation");
  await page.idle();
}

/** The half-width cells each of `rows` takes, as the checkout's fitter counts
 * them (util/rpgmaker_rewrap visible_width): a full-width character, such as
 * kana, kanji or 。, takes two. */
const cells = (state, rows) =>
  JSON.parse(
    runPython(
      pythonCommand(
        state,
        "-c",
        "import json, sys; sys.path.insert(0, sys.argv[1]); " +
          "from util.rpgmaker_rewrap import visible_width; " +
          "print(json.dumps([visible_width(row) for row in json.loads(sys.argv[2])]))",
        path.join(state.root, "backend/dazedtl/engine"),
        JSON.stringify(rows),
      ),
    ),
  );

/** The text rows of the traveler's message commands in the game's Map001
 * (旅人, or Traveler in the English game), its commands' lines split apart;
 * a paged message holds empty rows that fill its last page. */
function messageRows(state) {
  const map = JSON.parse(
    fs.readFileSync(path.join(state.game, "data/Map001.json"), "utf8"),
  );
  const event = map.events.find(
    (item) => item?.name === "旅人" || item?.name === "Traveler",
  );
  return event.pages[0].list
    .filter((command) => command.code === 401)
    .flatMap((command) => command.parameters[0].split("\n"));
}

const playtest = [
  "Run the release playtest",
  async ({ page }) => {
    const project = (await page.call("workspace_snapshot")).application.project;
    await page.call("translation_playtest", {
      project_id: project.id,
      step: "run",
    });
    await page.idle(10 * 60_000);
    const summary = await page.call("translation_playtest", {
      project_id: project.id,
      step: "report",
    });
    console.log(`\n  Report: ${summary.report}`);
    const report = JSON.parse(fs.readFileSync(summary.report, "utf8"));
    for (const problem of report.problems)
      console.log(
        `  ${problem.kind} ${problem.check} -> fix ${problem.fix} ${problem.identity || problem.pointer || ""} ${JSON.stringify(problem.text || problem.texts?.[0]?.text || "")}`,
      );
    for (const stop of report.coverage?.stops || [])
      console.log(`  stop ${stop.id}: ${stop.status} ${stop.note || ""}`);
  },
];

// A menu command and a status page's lines drawn with no room, whose
// English runs past what the player sees (text-boxes' ProfileNotes), as a
// player's screenshot showed "Special Settin" and lines past their window.
const cutText = [
  "The playtest finds text past its window: a menu command and a status page's lines, and its scan a sprite's title",
  async ({ page }) => {
    const project = (await page.call("workspace_snapshot")).application.project;
    const summary = await page.call("translation_playtest", {
      project_id: project.id,
      step: "report",
    });
    const report = JSON.parse(fs.readFileSync(summary.report, "utf8"));
    const cut = report.problems
      .filter((problem) => problem.check === "overflow")
      .map((problem) => problem.window);
    for (const window of ["Window_MenuCommand", "Window_ProfileNotes"])
      if (!cut.includes(window))
        throw new Error(`No overflow on ${window}: ${JSON.stringify(cut)}`);
    // The sprite's nickname, which no window cuts off, is the scan's.
    console.log(`\n  Looks: ${JSON.stringify(report.looks)}`);
    if (
      !report.looks?.some(
        (look) =>
          look.fact === "past-frame" && look.text.startsWith("Apprentice"),
      )
    )
      throw new Error("The scan did not find the sprite's nickname cut off.");
  },
];

/** The layout check of the open project at `widths`, through the project
 * helper, as an assistant runs it. */
async function layoutCheck(page, state, widths) {
  const file = path.join(state.work, "widths.json");
  fs.writeFileSync(file, JSON.stringify(widths));
  const { layout } = await helper(
    page,
    state,
    "playtest",
    "--layout",
    file,
    "--wait",
    "10",
  );
  if (layout?.operation?.status !== "complete" || !layout.boxes)
    throw new Error(
      `The layout check did not finish: ${JSON.stringify(layout)}`,
    );
  return layout;
}

// The widths the assistant's measurement suggests before the check.
const askedWidths = {
  width: 55,
  faceWidth: 50,
  listWidth: 70,
  noteWidth: 70,
  messageRows: 4,
};

const textBoxes = [
  "The layout check finds every text box, a plugin's narrower help window as the budget of listWidth, and asked again shows only the box that changed",
  async ({ page, state }) => {
    const first = await layoutCheck(page, state, askedWidths);
    const boxes = Object.fromEntries(first.boxes.map((box) => [box.id, box]));
    for (const box of first.boxes)
      console.log(
        `\n  ${box.id}: ${box.seen === false ? `not seen, ${box.why}` : `${box.room} px, ${box.characters} characters, ${JSON.stringify(box.line?.text ?? null)}${box.narrower ? `; ${box.narrower.note}` : ""}`}`,
      );
    console.log(`\n  Budgets: ${JSON.stringify(first.budgets)}`);
    const codex = "Scene_Codex/Window_CodexHelp/listWidth";
    for (const id of [
      "Scene_Map/Window_Message/width",
      "Scene_Map/Window_NameBox",
      "Scene_Map/Window_ChoiceList",
      "Scene_Item/Window_Help/listWidth",
      codex,
      "Scene_Codex/Window_CodexNote/noteWidth",
      // SceneGlossary's screen, which stops the game unless it is opened
      // on a glossary.
      "Scene_Glossary/Window_Glossary/noteWidth",
      "Scene_Menu/Window_MenuCommand",
    ])
      if (!boxes[id]?.capture || !fs.existsSync(boxes[id].capture))
        throw new Error(`No capture of ${id}: ${JSON.stringify(boxes[id])}`);
    if (first.budgets.listWidth?.box !== codex || !boxes[codex].narrower)
      throw new Error(`The narrow help window is no budget: ${first.budgets}`);
    const again = await layoutCheck(page, state, askedWidths);
    if (!again.answered || again.shown)
      throw new Error(`Asked again, it opened boxes: ${again.shown}`);
    // A plugin narrows one window, as an update of it may.
    const plugin = path.join(
      contentFolder(state.variants, state.game),
      "js/plugins/Codex.js",
    );
    fs.writeFileSync(
      plugin,
      fs
        .readFileSync(plugin, "utf8")
        .replace("Graphics.boxWidth / 2", "Graphics.boxWidth / 3"),
    );
    const narrowed = await layoutCheck(page, state, askedWidths);
    const shown = narrowed.boxes
      .filter((box) => box.shown)
      .map((box) => box.id);
    if (shown.join() !== codex)
      throw new Error(`It showed ${shown.join(", ")}, not only ${codex}.`);
  },
];

const guidedWidths = [
  "The assistant of Guided's Line widths task sets each width from the narrowest box the layout check found",
  async ({ page, state }) => {
    const project_id = (await page.call("workspace_snapshot")).application
      .project.id;
    const { text: lines } = await page.call("guided_skill", {
      project_id,
      name: "wrap",
    });
    const worker = await taskWorker(page, state, lines);
    const { text } = worker;
    // The report's identity fields, as the task shows them.
    const report = JSON.parse(/```json\n([\s\S]*?)\n```/.exec(text)[1]);
    const { budgets, boxes } = await layoutCheck(page, state, askedWidths);
    const widths = { ...askedWidths };
    for (const [area, budget] of Object.entries(budgets))
      if (budget.suggested) widths[area] = Math.max(20, budget.suggested);
    widths.faceWidth = Math.min(widths.faceWidth, widths.width);
    const cited = path
      .relative(
        state.game,
        path.join(
          contentFolder(state.variants, state.game),
          "js/plugins/Codex.js",
        ),
      )
      .replaceAll("\\", "/");
    report.layout = {
      widths,
      reason: `From the narrowest box of each width; not seen: ${boxes
        .filter((box) => box.seen === false)
        .map((box) => box.id)
        .join(", ")}.`,
      evidence: [
        {
          file: cited,
          sha256: crypto
            .createHash("sha256")
            .update(fs.readFileSync(path.join(state.game, cited)))
            .digest("hex"),
          location: "Window_CodexHelp, half the screen wide",
        },
      ],
    };
    fs.writeFileSync(
      path.join(state.game, ".dazedtl/guided/context-findings.json"),
      JSON.stringify(report),
    );
    // The app saves them as the project's widths by itself.
    await until("the measured widths to be saved", async () => {
      const saved = (await page.call("workspace_snapshot")).guided.preferences
        .values.widths;
      return Object.entries(widths).every(
        ([key, value]) => saved[key] === value,
      );
    });
    await worker.finish();
    console.log(`\n  Saved widths: ${JSON.stringify(widths)}`);
  },
];

/** Prepares Text QA through the project helper, reviews it with the
 * scripted reviewer, given `options` such as --corrections, and applies it;
 * returns what the reviewer reports. */
export async function reviewQa({ page, state }, ...options) {
  const prepared = await helper(page, state, "qa", "--prepare");
  // The reviewer of the checkout the app runs from, whose engine and QA
  // rules prepared the task.
  const reviewed = JSON.parse(
    run(
      state,
      "scripts/testkit/qa_reviewer.py",
      prepared.task,
      path.join(state.work, "qa-results"),
      ...options,
    ),
  );
  const applied = await helper(page, state, "qa", "--apply");
  if (!applied.applied)
    throw new Error(`Text QA did not apply: ${applied.message}`);
  await page.idle();
  return reviewed;
}

const qa = ["Review and apply Text QA as an assistant does", reviewQa];

const guidedFeedback = [
  "The assistant gives tool feedback as Text QA's copied task ends, which Release shows to copy, view and save",
  async ({ page, state }) => {
    // Copying the task here would leave it waiting on the assistant; its
    // closing is tests/test_text_qa.py's.
    await page.click(/^5Release/);
    await toolFeedbackShown(page, state, "Guided steps");
  },
];

// The voice-drift game's princess: her glossary line with its voice note, as
// a setup investigation saves it, and the casual line of her second event,
// which the scripted reviewer reports from her voice item alone.
const princess =
  '姫 (Princess) - Female. Lordly, old-fashioned speech: そなた → thou, whenever she addresses one person ("Thou art late."); no contractions.';
const drifted = { translation: "You're late.", correction: "Thou art late." };

const voiceQa = [
  "Text QA reads the princess's lines across her two events, and the casual line her voice item's reviewer reports is corrected, undone and applied again",
  async ({ page, state }) => {
    // The game's own entries come before the base glossary's.
    const glossary = path.join(state.game, ".dazedtl/glossary.txt");
    const text = fs.readFileSync(glossary, "utf8");
    const base = text.indexOf("# ── Base Glossary");
    fs.writeFileSync(
      glossary,
      base < 0
        ? `${text}\n${princess}\n`
        : `${text.slice(0, base)}${princess}\n\n${text.slice(base)}`,
    );
    const prepared = await helper(page, state, "qa", "--prepare");
    const voice = prepared.progress.screen.voice;
    console.log(`\n  Voice items: ${JSON.stringify(voice)}`);
    if (
      voice.items !== 1 ||
      voice.lines !== 12 ||
      voice.speakers.join() !== "Princess"
    )
      throw new Error(
        `Text QA prepared no voice item of the princess's twelve lines: ${JSON.stringify(voice)}`,
      );
    const corrections = path.join(state.work, "voice-corrections.json");
    fs.writeFileSync(
      corrections,
      JSON.stringify([
        {
          ...drifted,
          item: "voice",
          category: "voice",
          summary: "The princess says a plain 'you' here.",
          editorial_basis: {
            defect: "Her register changes between her two events.",
            source_support: "The Japanese keeps そなた, which her note fixes.",
            not_preference: true,
          },
        },
      ]),
    );
    await reviewQa({ page, state }, "--corrections", corrections);
    // Only her voice item's reviewer reported the line, so deep review got
    // it for that reason alone.
    const deep = path.join(prepared.task, "bundles/deep");
    const reasons = fs
      .readdirSync(deep)
      .flatMap(
        (name) => JSON.parse(fs.readFileSync(path.join(deep, name))).items,
      )
      .filter((item) => item.translation === drifted.translation)
      .map((item) => item.deep_reasons.join());
    if (reasons.join() !== "voice-suspect")
      throw new Error(`Deep review read the line for: ${reasons.join("; ")}`);
    const { report } = await helper(page, state, "qa", "--report");
    const finding = JSON.parse(fs.readFileSync(report)).findings.find(
      (row) => row.correction === drifted.correction,
    );
    if (finding?.category !== "voice")
      throw new Error("Text QA made no voice finding of the reported line.");
    const map = path.join(
      contentFolder(state.variants, state.game),
      "data/Map001.json",
    );
    const shows = (line) => fs.readFileSync(map, "utf8").includes(line);
    const expect = async (step, corrected) => {
      if (
        shows(drifted.correction) !== corrected ||
        shows(drifted.translation) === corrected
      )
        throw new Error(`After ${step}, the game holds the wrong line.`);
      // Lines shows the line as the game holds it, though the working copy
      // it reads never holds the correction.
      const { rows } = await linesOf(page, "Map001.json");
      const held = (line) => rows.some((row) => row.translation === line);
      if (
        held(drifted.correction) !== corrected ||
        held(drifted.translation) === corrected
      )
        throw new Error(`After ${step}, Lines shows the wrong line.`);
    };
    await expect("apply", true);
    await helper(page, state, "qa", "--undo", finding.id);
    await page.idle();
    await expect("undo", false);
    await helper(page, state, "qa", "--apply-again", finding.id);
    await page.idle();
    await expect("apply again", true);
    console.log(`  ${finding.id} applied, undone and applied again`);
  },
];

/** Text QA's review of a game it reads by its units, the TyranoScript game's,
 * after the assistant wrote it: the starting prompt's QA step for other
 * engines, its findings saved as correction receipts and written into the
 * game again with the assistant's injector. */
const unitsQa = [
  "Text QA reviews the units' scene with Lili's name, Progress shows it, and the farewell line's correction is saved as a receipt, written into the game, undone in the Text QA tab and applied again",
  async ({ page, state }) => {
    const prepared = await helper(page, state, "qa", "--prepare");
    if (prepared.stage !== "screen")
      throw new Error(`Text QA prepared no review: ${prepared.next}`);
    const screen = path.join(prepared.task, "bundles/screen");
    const scene = fs
      .readdirSync(screen)
      .flatMap(
        (name) => JSON.parse(fs.readFileSync(path.join(screen, name))).items,
      )
      .find((item) => item.kind === "scene" && item.scene_id === "first");
    const read = (scene?.lines || []).map((line) => [
      line.unit,
      line.command,
      line.speaker || "",
      line.source,
    ]);
    console.log(`\n  Scene first: ${JSON.stringify(read)}`);
    if (
      JSON.stringify(read) !==
      JSON.stringify([
        ["first/3", 0, "リリ", "エルフの森へようこそ。"],
        ["first/5", 1, "", "宿代は100ゴールドだよ。"],
        ["first/7", 2, "リリ", "エルフの森はいつも静かなの。"],
        ["first/8", 3, "リリ", "おやすみなさい。"],
      ])
    )
      throw new Error("Text QA's scene holds other lines or speakers.");
    const farewell = scene.lines[3].translation;
    if (!scene.lines.every((line) => line.translation))
      throw new Error("A scene line has no English.");
    // Progress reads QA's stage and counts from the task.
    await page.click("Progress");
    await until("Progress's QA phase to show the review", async () =>
      /^(Lint review|Screening) \d+ of \d+/.test(
        (await progressQa(page))?.detail,
      ),
    );
    console.log(`  Progress: QA ${(await progressQa(page)).detail}`);
    await page.shot(path.join(state.work, "logs", "qa-units-progress.png"));
    const corrections = path.join(state.work, "units-corrections.json");
    fs.writeFileSync(
      corrections,
      JSON.stringify([
        {
          translation: farewell,
          correction: "Good night.",
          category: "meaning",
          summary: "Lili's farewell reads as a test line.",
        },
      ]),
    );
    await reviewQa({ page, state }, "--corrections", corrections);
    const status = await helper(page, state, "qa");
    if (!status.next.startsWith("Text QA's findings are saved as correction"))
      throw new Error(`qa's next step after apply: ${status.next}`);
    const game = path.join(state.game, "data/scenario/first.ks");
    const holds = (line) => fs.readFileSync(game, "utf8").includes(line);
    // The receipt is the translation's; the injector writes it in.
    await assistant(page, state, "write");
    if (!holds("Good night.[p]") || holds(`${farewell}[p]`))
      throw new Error("The game lacks the corrected farewell.");
    await page.click("Text QA");
    await page.waitText("Good night.");
    await page.shot(path.join(state.work, "logs", "qa-units-applied.png"));
    await page.click("Undo");
    await page.waitText("Apply again");
    await assistant(page, state, "write");
    if (holds("Good night.[p]") || !holds(`${farewell}[p]`))
      throw new Error("Undo left the corrected farewell in the game.");
    const { report } = await helper(page, state, "qa", "--report");
    const { id } = JSON.parse(fs.readFileSync(report)).findings.find(
      (row) => row.correction === "Good night.",
    );
    await helper(page, state, "qa", "--apply-again", id);
    await assistant(page, state, "write");
    if (!holds("Good night.[p]"))
      throw new Error("Applying again left the farewell uncorrected.");
    console.log(`  ${id} corrected, written, undone and applied again`);
  },
];

const plugins = [
  "Translate and apply Plugin files as an assistant does, after its first worker's session ended and the task was copied again",
  async ({ page, state }) => {
    const project = (await page.call("workspace_snapshot")).application.project;
    // What the task's Copy hands out, without the clipboard.
    const copy = async () => {
      const task = await page.call("plugins_action", {
        project_id: project.id,
        action: "plugin_task",
      });
      if (!task.request)
        throw new Error(`Plugin files has no task: ${task.message}`);
      return task.text;
    };
    // A worker takes the task, and its session ends before its report.
    const gone = await taskWorker(page, state, await copy());
    // The final check's assistant asks the helper for what is left: it gets
    // the task's text, and the worker keeps the task.
    const asked = await helper(page, state, "plugins", "--task");
    if (!asked.text?.includes("Read the request JSON: "))
      throw new Error(`plugins --task gave no task's text: ${asked.text}`);
    const held = await helper(page, state, "task", "--kind", "plugins");
    if (!held.holder)
      throw new Error(`plugins --task freed the worker: ${held.next}`);
    // Copied again, a second worker finishes it, and the first is told to
    // stop when it comes back.
    runPython(pluginAssistant(state, project.id, await copy()));
    const stopped = await gone.finish().then(
      () => "",
      (error) => String(error.stderr || error),
    );
    if (!stopped.includes("You were released. Stop"))
      throw new Error(`The first worker was not told to stop: ${stopped}`);
    const done = await helper(page, state, "task", "--kind", "plugins");
    if (done.state !== "done")
      throw new Error(`Plugin files reads ${done.state}: ${done.next}`);
    const applied = await page.call("plugins_action", {
      project_id: project.id,
      action: "apply",
    });
    if (applied.blocked?.length)
      throw new Error(
        `Plugin files left files out: ${JSON.stringify(applied.blocked)}`,
      );
    await page.idle();
  },
];

/**
 * What the app shows of the open project, with its game's folder named
 * `<game>` and keys in order, so a move compares equal. A finished
 * operation's result names the folder it worked in then, `was`.
 */
async function projectView(page, game, was = game) {
  const snapshot = await page.call("workspace_snapshot");
  const sorted = (value, result = false) =>
    Array.isArray(value)
      ? value.map((item) => sorted(item, result))
      : value && typeof value === "object"
        ? Object.fromEntries(
            Object.keys(value)
              .sort()
              .map((key) => [
                key,
                sorted(value[key], result || key === "result"),
              ]),
          )
        : result && typeof value === "string"
          ? value.replaceAll(was, game)
          : value;
  const { project } = snapshot.application;
  const text = JSON.stringify(
    sorted({
      project: { ...project, last_opened: undefined },
      guided: snapshot.guided,
      translation: snapshot.translation,
      plugins: snapshot.plugins,
      images: snapshot.images,
      foreign: [snapshot.pluginsForeign, snapshot.imagesForeign],
    }),
  );
  return text.replaceAll(JSON.stringify(game).slice(1, -1), "<game>");
}

/** Fails unless the project reads as before, keeping both views in the logs. */
function unchanged(state, before, after, what) {
  if (after === before) return;
  for (const [name, value] of Object.entries({ before, after }))
    fs.writeFileSync(path.join(state.work, `logs/${name}.json`), value);
  throw new Error(
    `${what} changed its project, runs, tasks or saved progress; logs/before.json and logs/after.json differ.`,
  );
}

/** Whether the open project's game is `game` and its folder is there; the
 * page shortens a long path, such as under the home folder. */
async function opened(page, game) {
  const { project } = (await page.call("workspace_snapshot")).application;
  return project?.source === game && project.available;
}

/** Moves the game folder, as a user does outside the app. */
function moveGame(state, target) {
  const moving = state.game + ".moving";
  fs.renameSync(state.game, moving);
  fs.mkdirSync(path.dirname(target), { recursive: true });
  fs.renameSync(moving, target);
}

/**
 * Prepares Text QA again as an assistant does, and fails unless that goes on
 * with `task`, its README naming the game where it is now.
 */
async function sameQaTask(page, state, task) {
  const prepared = await helper(page, state, "qa", "--prepare");
  if (prepared.task !== task)
    throw new Error(
      `Preparing Text QA again made another task, ${prepared.task}, not ${task}.`,
    );
  const readme = fs.readFileSync(path.join(task, "README.md"), "utf8");
  if (!readme.includes(state.game))
    throw new Error(`The Text QA task's README does not name ${state.game}.`);
  await page.idle();
}

const moved = [
  [
    "Estimate the whole game's cost and prepare Text QA to review every line",
    async ({ page, state }) => {
      const project = (await page.call("workspace_snapshot")).application
        .project;
      await page.call("guided_full_estimate", { project_id: project.id });
      await page.idle();
      const { guided } = await page.call("workspace_snapshot");
      if (!guided.fullEstimate.current)
        throw new Error(
          `The whole-game estimate is not current: ${JSON.stringify(guided.fullEstimate)}`,
        );
      state.qaTask = (
        await helper(page, state, "qa", "--prepare", "--everything")
      ).task;
      await page.idle();
    },
  ],
  [
    "Move the game into a Game folder inside its own and open it there",
    async ({ page, state }) => {
      await page.click("Project");
      const before = await projectView(page, state.game);
      const game = path.join(state.game, "Game");
      moveGame(state, game);
      await page.waitText("Game folder unavailable");
      await page.waitText("Find game folder");
      await chooseFolder(
        { root: state.root, inspect: state.app.inspect },
        game,
      );
      // The project menu's button reads the project's name.
      const { project } = (await page.call("workspace_snapshot")).application;
      await page.click(project.name);
      await page.click("Open a game…");
      await until("the moved game to open", async () => opened(page, game));
      await page.idle();
      unchanged(
        state,
        before,
        await projectView(page, game, state.game),
        "Opening the moved game",
      );
      state.game = game;
      await sameQaTask(page, state, state.qaTask);
    },
  ],
  [
    "Rename that folder while Compare models shows and find it from the Project page",
    async ({ page, state }) => {
      const before = await projectView(page, state.game);
      const game = path.join(path.dirname(state.game), "Renamed");
      await page.click("Compare");
      // The page, then its workspace of columns.
      await page.waitText("Compare models");
      await page.waitText("Add model");
      moveGame(state, game);
      // Compare models says the game is gone, as the other pages do.
      await page.waitText("Game folder unavailable");
      await page.click("Project");
      await chooseFolder(
        { root: state.root, inspect: state.app.inspect },
        game,
      );
      await page.click("Find game folder");
      await until("the found game to open", async () => opened(page, game));
      await page.idle();
      unchanged(
        state,
        before,
        await projectView(page, game, state.game),
        "Finding the game",
      );
      state.game = game;
      await sameQaTask(page, state, state.qaTask);
    },
  ],
];

/**
 * Restarts the app with what versions before 2.33.2 saved once the open
 * project's old folder, its game moved out, was opened again: that folder's
 * unrecognized engine over the project's own. `also` changes more of the
 * closed profile, given the registry, which this then saves.
 */
async function relabel(state, restart, also = () => {}) {
  const file = path.join(state.profile, "workspace/projects.json");
  return restart(() => {
    const registry = JSON.parse(fs.readFileSync(file, "utf8"));
    const project = registry.projects.find(
      (item) => item.id === registry.current_id,
    );
    project.engine = "Investigation pending";
    also(registry);
    fs.writeFileSync(file, JSON.stringify(registry, null, 2));
  });
}

const relabeled = [
  [
    "Move the game into a Game folder inside its own, relabeled, and open it there",
    async ({ page, state, restart }) => {
      // A restart forgets what the session selected, so the project reads
      // as it does after one.
      page = await restart(() => {});
      await page.click("Project");
      const before = await projectView(page, state.game);
      const game = path.join(state.game, "Game");
      moveGame(state, game);
      // That version then opened the Game folder as a new project, which
      // its marker named.
      const empty = "e".repeat(32);
      page = await relabel(state, restart, (registry) => {
        registry.projects.push({
          id: empty,
          name: "Game",
          source: game,
          engine: "MVMZ",
          method: "translation",
          backend_id: "",
          phase: "database",
        });
        fs.mkdirSync(path.join(game, ".git/dazedtl"), { recursive: true });
        fs.writeFileSync(
          path.join(game, ".git/dazedtl/project.json"),
          JSON.stringify({ version: 1, projectId: empty }) + "\n",
        );
      });
      await page.waitText("Game folder unavailable");
      await page.waitText("Find game folder");
      await chooseFolder(
        { root: state.root, inspect: state.app.inspect },
        game,
      );
      const { project } = (await page.call("workspace_snapshot")).application;
      await page.click(project.name);
      await page.click("Open a game…");
      await until("the moved game to open", async () => opened(page, game));
      await page.idle();
      unchanged(
        state,
        before,
        await projectView(page, game, state.game),
        "Opening the moved game",
      );
      state.game = game;
    },
  ],
  [
    "Rename that folder, leave an empty one, relabeled, and find it",
    async ({ page, state, restart }) => {
      const before = await projectView(page, state.game);
      const game = path.join(path.dirname(state.game), "Renamed");
      moveGame(state, game);
      fs.mkdirSync(state.game);
      page = await relabel(state, restart);
      await page.waitText("Game folder unavailable");
      await chooseFolder(
        { root: state.root, inspect: state.app.inspect },
        game,
      );
      await page.click("Find game folder");
      await until("the found game to open", async () => opened(page, game));
      await page.idle();
      unchanged(
        state,
        before,
        await projectView(page, game, state.game),
        "Finding the game",
      );
      state.game = game;
    },
  ],
];

const batch = [
  [
    "Connect the OpenAI preset, which reaches the stand-in",
    ({ page }) => connect(page, "", "openai"),
  ],
  [
    "Submit the database as a Batch the stand-in holds",
    async ({ page, state }) => {
      // Hold on top of the game variant's own mode, such as its replies.
      const modeFile = path.join(state.work, "provider/mode.json");
      const mode = fs.existsSync(modeFile)
        ? JSON.parse(fs.readFileSync(modeFile, "utf8"))
        : {};
      fs.writeFileSync(modeFile, JSON.stringify({ ...mode, hold: true }));
      await page.click("3Translate");
      await page.click("Database files");
      await page.click("Batch");
      await page.click("Translate");
      // An estimate that fails never enables Submit Batch; say why at once.
      const ready = await until(
        "an enabled Submit Batch control",
        async () =>
          ((await page.locate("Submit Batch")) && "ready") ||
          /Translation could not start\n+(.+)/.exec(await page.text())?.[1],
        5 * 60_000,
      );
      if (ready !== "ready")
        throw new Error(`The Batch could not start: ${ready}`);
      await page.click("Submit Batch");
      await page.waitText("Files fill in when");
    },
  ],
];

/**
 * Starts the worker a copied Guided task's `lines` name, as the session they
 * are pasted into does (assistant.py task-worker), and returns the task's
 * text that worker reads, with `finish`, which ends the task as its worker
 * does once the work is saved.
 */
async function taskWorker(page, state, lines) {
  const worker = JSON.parse(
    await assistant(page, state, "task-worker", "--line", lines),
  );
  return {
    text: worker.brief,
    finish: () => helper(page, state, ...worker.finish),
  };
}

/** Answers the image editing task whose Copy handed out `lines` as its
 * scripted worker, failing the images whose IDs are in `errors`; returns
 * its request. */
async function editTask(page, state, lines, errors = []) {
  const worker = await taskWorker(page, state, lines);
  const request = editImages(state, worker.text, errors);
  await worker.finish();
  return request;
}

/** Runs the scripted Assistant-led assistant's `step`. */
async function assistant(page, state, step, ...args) {
  const project = (await page.call("workspace_snapshot")).application.project;
  return runPython(
    pythonCommand(
      state,
      path.join(import.meta.dirname, "assistant.py"),
      step,
      "--helper-json",
      JSON.stringify(helperCommand(state, project.id)),
      "--game",
      state.game,
      ...args,
    ),
  );
}

/**
 * Runs the scripted orchestrator (assistant.py orchestrate) with `args`: the
 * session the starting prompt is pasted into, which starts each worker
 * orchestrate names as a process of its own that reads only its line, its
 * brief and the helper. Returns orchestrate's last reply, the phases it
 * named in order and what each worker said, and prints the phases.
 */
async function orchestrator(page, state, ...args) {
  const done = JSON.parse(await assistant(page, state, "orchestrate", ...args));
  console.log(
    `\n  orchestrate named ${named(done.phases).join(", ") || "nothing"}`,
  );
  return done;
}

/** `phases` as orchestrate named them, each once in a row, the end as
 * "delivered". */
const named = (phases) =>
  phases
    .map((phase) => phase ?? "delivered")
    .filter((phase, index, all) => phase !== all[index - 1]);

/** What the helper's launch-check prints for the open project. */
async function launchCheck(page, state, ...args) {
  const project = (await page.call("workspace_snapshot")).application.project;
  return JSON.parse(
    runPython([...helperCommand(state, project.id), "launch-check", ...args]),
  );
}

/** What the helper's launch-check prints for one of the steps. */
const launchStep = (page, state, step, ...args) =>
  launchCheck(page, state, "--step", step, ...args);

/**
 * Runs the launch check a copied task names as LAUNCH with `args`, as an
 * assistant's shell runs what the task names, and returns what it prints.
 */
function taskLaunch(task, ...args) {
  const launch = /LAUNCH (?:stands )?for `([^`]+)`/.exec(task)?.[1];
  if (!launch) throw new Error("The task names no launch check.");
  // A task's commands are PowerShell's on Windows and sh's elsewhere
  // (system.shell_command); `args` quote alike in both.
  const [shell, ...options] =
    process.platform === "win32"
      ? ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]
      : ["sh", "-c"];
  return JSON.parse(
    execFileSync(shell, [...options, [launch, ...args].join(" ")], {
      encoding: "utf8",
      maxBuffer: 64 * 1024 * 1024,
    }),
  );
}

/** The look at the finished build a copied task asks for, with `args`. */
function finishedLook(task, ...args) {
  if (!task.includes("look at the finished build: LAUNCH --step final"))
    throw new Error("The task has no look at the finished build.");
  return taskLaunch(task, "--step", "final", ...args);
}

/** How many looks the open project's launch check started. */
async function looks(page) {
  const project_id = (await page.call("workspace_snapshot")).application.project
    .id;
  const { jobs } = await page.call("translation_state", { project_id });
  return jobs.filter((job) => job.action === "launch_check").length;
}

/** The open project's launch check steps, null before DazedTL had them. */
async function launchSteps(page) {
  const project_id = (await page.call("workspace_snapshot")).application.project
    .id;
  return (await page.call("translation_state", { project_id })).launch ?? null;
}

/** Packages the patch, whose record keeps nothing of a look. */
async function packages(page, state) {
  console.log(`\n  ${(await assistant(page, state, "package")).trim()}`);
  await packaged(page);
}

/** The patch the assistant packaged, whose record says nothing of a look. */
async function packaged(page) {
  const project_id = (await page.call("workspace_snapshot")).application.project
    .id;
  const { release } = await page.call("translation_state", { project_id });
  const patch = release.artifacts.find((item) => item.kind === "patch");
  if (!patch || "launch" in patch)
    throw new Error(`The patch's record: ${JSON.stringify(patch)}`);
}

/**
 * The words of the Launch check row 2.76.0 showed, its look's label and a
 * look's statuses, none of which a screen shows now (the user, 2026-11-30:
 * "Nothing unless a problem").
 */
const lookWords = [
  "Launch check",
  "Check now",
  "Check again",
  "I checked it myself",
  "Continue without it",
  "Tell me when it can't look",
  "Copy task to read it",
  "Check that the game starts",
  "Not looked",
  "Could not look",
  "Started, no picture",
  "Did not start",
  "Blank picture",
  "A window drew",
  "Translation seen",
  "Translation not shown",
];

/** Fails when the screen shows anything of a look at the game. */
async function showsNoLook(page) {
  const text = await page.text();
  const shown = lookWords.find((words) => text.includes(words));
  if (shown) throw new Error(`The screen shows “${shown}” of a look.`);
}

/** The line a problem the assistant reported shows as, above the build. */
const problemLine = (said) => `Your assistant couldn't fix this: ${said}`;

/**
 * The assistant reports a problem with the finished build it could not fix,
 * `said`, with the helper's launch-check, or takes it back with "".
 */
const reportProblem = (page, state, said) =>
  launchStep(page, state, "final", "--problem", said);

/** Waits until the screen no longer shows a problem's line. */
const problemGone = (page) =>
  until(
    "the problem's line to go",
    async () =>
      !(await page.text()).includes("Your assistant couldn't fix this"),
  );

/** Opens "See picture" beside the problem and waits for the game's window. */
async function seesPicture(page, state, name) {
  await page.click("See picture");
  await until("the picture", () =>
    page.evaluate(
      `!!document.querySelector(".game-problem-picture img")?.naturalWidth`,
    ),
  );
  await page.shot(path.join(state.work, "logs", name));
  await page.click("Close");
}

/** What the probes' facts say, which no screen shows. */
const probeFacts =
  /plugin text|translated cleanly|could not be judged|out of date: the text/i;

/**
 * Packages the patch with its probes at *status*, which its record and the
 * assistant's state then say and no screen shows; returns the state's fact.
 */
async function probesPackaged(page, state, status) {
  console.log(`\n  ${(await assistant(page, state, "package")).trim()}`);
  const project_id = (await page.call("workspace_snapshot")).application.project
    .id;
  const { release, probes } = await page.call("translation_state", {
    project_id,
  });
  const patch = release.artifacts.find((item) => item.kind === "patch");
  for (const said of [patch.probes?.status, probes?.status])
    if (said !== status)
      throw new Error(`The probes read “${said}”, not “${status}”.`);
  console.log(`  ${probes.status} ${probes.reason}`);
  await page.waitText("Patch ZIP\nDone");
  if (probeFacts.test(await page.text()))
    throw new Error("Progress shows the probes.");
  return probes;
}

/** The game's program, as the stand-in window the launch check starts. */
const standInGame = [
  "The game's program is the stand-in window",
  ({ state }) => {
    run(state, "scripts/testkit/standin_game.py", "--install", state.game);
  },
];

/**
 * Starts the helper's launch-check on the open project while the stand-in's
 * window comes late, so the look is still at work, and waits until it has
 * started the game. Returns the project's ID and, as a promise, what the
 * command prints once the look ends.
 */
const looking = (page, state, ...args) => lookingFor(60, page, state, ...args);

/** `looking`, with the stand-in's window coming after `delay` seconds. */
async function lookingFor(delay, page, state, ...args) {
  standInWindow(state, { delay });
  const project_id = (await page.call("workspace_snapshot")).application.project
    .id;
  const [file, ...rest] = [
    ...helperCommand(state, project_id),
    "launch-check",
    ...args,
  ];
  const printed = new Promise((resolve, reject) =>
    execFile(
      file,
      rest,
      { encoding: "utf8", maxBuffer: 64 * 1024 * 1024 },
      (error, stdout, stderr) =>
        error
          ? reject(new Error(stderr || error.message))
          : resolve(JSON.parse(stdout)),
    ),
  );
  // Read later, by gaveWay.
  printed.catch(() => {});
  await until("the look to start the game", async () => {
    const { jobs } = await page.call("translation_state", { project_id });
    return jobs.some(
      (job) =>
        job.action === "launch_check" &&
        job.status === "running" &&
        job.message.startsWith("Started "),
    );
  });
  return { project_id, printed };
}

/**
 * What a look that gave way `printed`: that it was stopped for other work,
 * its game closed first, and never a fact about the game.
 */
async function gaveWay(printed) {
  const saw = await printed;
  if (
    saw.status !== "Not looked" ||
    saw.stopped !== "yielded" ||
    !saw.summary.includes("was closed first")
  )
    throw new Error(`The look did not give way: ${JSON.stringify(saw)}`);
  return saw;
}

/**
 * Starts the stand-in game as its player would, outside DazedTL, showing no
 * window; returns its process once it runs, for the caller to end.
 */
async function openByHand(state) {
  standInWindow(state, { window: false });
  const game = spawn(path.join(state.game, "Game.exe"), [], {
    stdio: "ignore",
    env: { ...process.env, ...state.env },
  });
  // The stand-in maps its program as it starts, which a look reads it by.
  await new Promise((resolve) => setTimeout(resolve, 2000));
  if (game.exitCode !== null)
    throw new Error(`The game ended at once: ${game.exitCode}`);
  return game;
}

/** How the stand-in window opens from now on. */
const standInWindow = (state, window) =>
  fs.writeFileSync(
    path.join(state.game, "standin-window.json"),
    JSON.stringify(window),
  );

/**
 * A look where a hidden way comes first, a hidden display as on KDE Plasma's
 * Wayland session or a hidden desktop as on Windows 10 and later, with that
 * way and the real screen's state stood in for (game_launch/_model): one that
 * could look neither way gives the assistant each way's reason, which reaches
 * the user only as the problem it reports, and one made on the real screen
 * names it and says why the hidden way did not. `open` shows the screen beside
 * the build, and `change` changes the build, so a look is due. Elsewhere
 * there is no hidden way, so this checks nothing.
 */
const twoWays = (open, change) => [
  "Where a hidden way comes first, a look that could look neither way gives the assistant each way's reason, which the user sees only as its report, and one made on the real screen names it and says why the hidden way did not",
  async ({ state, restart }) => {
    const way = { linux: "hidden display", win32: "hidden desktop" }[
      process.platform
    ];
    if (!way) return;
    const reason = `the ${way} did not start: it stands in here`;
    const said = `The ${way} did not start: it stands in here.`;
    let page = await restart(() => {
      state.env = {
        ...state.env,
        DAZEDTL_TEST_HIDDEN_FAILS: reason,
        DAZEDTL_TEST_SCREEN: "locked",
      };
    });
    await open(page);
    change(state);
    standInWindow(state, { title: "Two ways" });
    let saw = await launchStep(page, state, "final");
    const locked = `${said} The real screen is locked, so DazedTL did not look there.`;
    if (saw.status !== "Could not look" || !saw.summary.includes(locked))
      throw new Error(`Not each way's reason: ${JSON.stringify(saw)}`);
    if (!saw.next.includes("--problem"))
      throw new Error(`Not told how to tell the user: ${saw.next}`);
    await showsNoLook(page);
    // It matters for the build, so the assistant tells the user.
    const told =
      "DazedTL could not start the game here: the screen was locked, so nothing checked this build. Unlock it and ask me to look again.";
    await reportProblem(page, state, told);
    await page.waitText(problemLine(told));
    await page.shot(path.join(state.work, "logs", "launch-neither-way.png"));
    // The smallest window, which the restart below gives back its size.
    await page.resize(900, 520, {
      root: state.root,
      inspect: state.app.inspect,
    });
    await page.evaluate(
      `[...document.querySelectorAll("strong")].find((item) => item.textContent.startsWith("Your assistant couldn"))?.scrollIntoView({ block: "center" })`,
    );
    await page.shot(
      path.join(state.work, "logs", "launch-neither-way-small.png"),
    );
    page = await restart(() => {
      delete state.env.DAZEDTL_TEST_SCREEN;
    });
    await open(page);
    saw = await launchStep(page, state, "final");
    if (
      saw.recorded ||
      saw.where.at(-1) !== "real screen" ||
      !saw.summary.includes(
        `${said} Real screen: Game.exe showed a window titled “Two ways”`,
      )
    )
      throw new Error(`Not a look on the real screen: ${JSON.stringify(saw)}`);
    await reportProblem(page, state, "");
    await problemGone(page);
    await showsNoLook(page);
    await page.shot(path.join(state.work, "logs", "launch-real-screen.png"));
    fs.rmSync(path.join(state.game, "standin-window.json"));
    // Later runs of the app find no stand-in for its displays.
    await restart(() => {
      delete state.env.DAZEDTL_TEST_HIDDEN_FAILS;
    });
  },
];

/** The Project page's card, after the looks, names none of them. */
const projectShowsNoLook = [
  "The Project page shows nothing of a look either",
  async ({ page }) => {
    await page.click("Project");
    await page.waitText("Export/Import");
    await showsNoLook(page);
  },
];

const assistantLed = [
  [
    "Open the game Assistant-led, the assistant translating",
    async ({ page, state }) => {
      await openGame(page, {
        root: state.root,
        inspect: state.app.inspect,
        game: state.game,
        method: "Assistant-led",
      });
      const project = (await page.call("workspace_snapshot")).application
        .project;
      const current = await page.call("translation_state", {
        project_id: project.id,
      });
      await page.call("translation_save", {
        project_id: project.id,
        revision: current.revision,
        values: { ...current.options, mode: "agent" },
      });
      // What copying the starting prompt records, without the clipboard.
      await page.call("translation_prepare", { project_id: project.id });
    },
  ],
  [
    "The assistant sets up the game",
    ({ page, state }) => assistant(page, state, "setup"),
  ],
  [
    "The assistant organizes the text and translates its first request",
    async ({ page, state }) => {
      await assistant(page, state, "organize");
      const run = JSON.parse(
        await assistant(page, state, "translate", "--requests", "1"),
      );
      console.log(`\n  Run ${run.id}: ${run.status}, ${run.message || ""}`);
    },
  ],
];

/** The project's orchestrator starts the preparation and investigation
 * workers, after `assistantLed`'s copy of the starting prompt. */
const orchestratedSetup = [
  "The orchestrator starts the preparation and investigation workers, each a process of its own that reads only its line, its brief and the helper",
  async ({ page, state }) => {
    const { phases } = await orchestrator(page, state, "--until", "extraction");
    if (named(phases).join() !== "preparation,investigation,extraction")
      throw new Error(`orchestrate named ${named(phases).join(", ")}.`);
  },
];

/** The extraction worker organizes the text, `args` saying how, the
 * orchestrator's translation workers translate all of it and the injection
 * worker writes it; orchestrate then names the checks. */
const orchestratedWrite = (...args) => [
  "The extraction worker organizes the text, the orchestrator's translation workers translate it and the injection worker writes it into the game",
  async ({ page, state }) => {
    const { phases } = await orchestrator(
      page,
      state,
      "--until",
      "checks",
      ...args,
    );
    if (named(phases).join() !== "extraction,translation,injection,checks")
      throw new Error(`orchestrate named ${named(phases).join(", ")}.`);
  },
];

/**
 * Grows each census in `profile`'s workspace past 128 MB, the size every JSON
 * read once stopped at, as a game far larger than a fixture saves it: its
 * entries again under other files' names, the census keeping its ID, so what
 * was counted against it stays current. A user's Assistant-led page then
 * showed only "Choose a regular JSON file within the supported size limit."
 * (2026-12-01). Returns the files it grew.
 * @param {string} profile
 */
export function hugeCensus(profile) {
  const projects = path.join(profile, "workspace/translation/projects");
  const grown = [];
  for (const id of fs.existsSync(projects) ? fs.readdirSync(projects) : []) {
    const file = path.join(projects, id, "census.json");
    if (!fs.existsSync(file)) continue;
    const { entries, ...rest } = JSON.parse(fs.readFileSync(file, "utf8"));
    if (!entries.length) continue;
    const out = fs.openSync(file + ".huge", "w");
    fs.writeSync(out, JSON.stringify(rest).slice(0, -1) + ',"entries":[');
    for (let copy = 0, written = 0; written < 130_000_000; copy++)
      written += fs.writeSync(
        out,
        (copy ? "," : "") +
          entries
            .map((/** @type {any} */ entry) =>
              JSON.stringify(
                copy ? { ...entry, file: `huge/${copy}/${entry.file}` } : entry,
              ),
            )
            .join(","),
      );
    fs.writeSync(out, "]}");
    fs.closeSync(out);
    fs.renameSync(file + ".huge", file);
    grown.push(file);
  }
  return grown;
}

/** Runs the Manual project's own tools (manual_tools.py), as its user does. */
const manualTools = (state, ...args) =>
  runPython(
    pythonCommand(
      state,
      path.join(import.meta.dirname, "manual_tools.py"),
      ...args,
      "--game",
      state.game,
    ),
  );

/** The open project's latest translation run. */
async function latestRun(page) {
  const project_id = (await page.call("workspace_snapshot")).application.project
    .id;
  return (await page.call("translation_state", { project_id })).jobs.find(
    (job) => job.kind === "translation",
  );
}

const manualLed = [
  [
    "Open the game Manual and connect the stand-in provider",
    async ({ page, state }) => {
      await openGame(page, {
        root: state.root,
        inspect: state.app.inspect,
        game: state.game,
        method: "Manual",
      });
      await connect(page, state.provider.url);
    },
  ],
  [
    "Text saves an example file, your own extractor writes the game's text into a file, and Text loads it",
    async ({ page, state }) => {
      const example = path.join(state.work, "example.json");
      await chooseFile(
        { root: state.root, inspect: state.app.inspect },
        example,
      );
      await page.click("Save example…");
      await page.waitText("Example saved.");
      if (!JSON.parse(fs.readFileSync(example, "utf8")).lines.length)
        throw new Error("The example file holds no lines.");
      const file = path.join(state.work, "extracted.json");
      manualTools(state, "extract", "--out", file);
      await chooseFile({ root: state.root, inspect: state.app.inspect }, file);
      await page.click("Load text file…");
      await page.waitText("Loaded ");
      await page.shot(path.join(state.work, "logs", "manual-text.png"));
    },
  ],
  [
    "Progress estimates the lines, and the approved Live run, paused between requests and resumed, translates them",
    async ({ page, state }) => {
      await page.click("Progress");
      await page.click("Estimate cost");
      await page.waitText("Nothing is sent until you approve this estimate.");
      await page.shot(path.join(state.work, "logs", "manual-estimate.png"));
      // Each answer waits, so the run can pause between its requests.
      const modeFile = path.join(state.work, "provider/mode.json");
      const mode = fs.existsSync(modeFile)
        ? JSON.parse(fs.readFileSync(modeFile, "utf8"))
        : {};
      fs.writeFileSync(modeFile, JSON.stringify({ ...mode, delay: 1500 }));
      await page.click("Approve and start Live");
      await page.click("Pause at the next safe point");
      await until(
        "the run to pause",
        async () => (await latestRun(page))?.status === "stopped",
        60_000,
      );
      await page.waitText(
        "Resume the run first, so its lines aren't sent twice.",
      );
      await page.shot(path.join(state.work, "logs", "manual-paused.png"));
      fs.writeFileSync(modeFile, JSON.stringify(mode));
      await page.click(/^Resume( saved run)?$/);
      const run = await until(
        "the Live run to end",
        async () => {
          const job = await latestRun(page);
          return job?.approved &&
            ["complete", "failed", "uncertain"].includes(job.status)
            ? job
            : null;
        },
        5 * 60_000,
      );
      if (run.status !== "complete")
        throw new Error(`Run ${run.id}: ${run.status}, ${run.message}`);
      await page.waitText("lines saved");
      await page.shot(path.join(state.work, "logs", "manual-progress.png"));
    },
  ],
  [
    "Export the translations, and your own injector writes them into the game",
    async ({ page, state }) => {
      const file = path.join(state.work, "translated.json");
      await chooseFile({ root: state.root, inspect: state.app.inspect }, file);
      await page.click("Export translations…");
      await page.waitText("Saved ");
      const exported = JSON.parse(fs.readFileSync(file, "utf8"));
      const left = exported.lines.filter((line) => !line.translation);
      if (left.length)
        throw new Error(`The export leaves ${left.length} lines untranslated.`);
      manualTools(state, "inject", "--file", file);
      const data = path.join(contentFolder(state.variants, state.game), "data");
      const map = fs.readFileSync(path.join(data, "Map001.json"), "utf8");
      if (!map.includes("Tested"))
        throw new Error("The injector wrote no translation into Map001.json.");
    },
  ],
  [
    "The Project page imports a translation edited by hand, after reviewing it",
    async ({ page, state }) => {
      const exported = JSON.parse(
        fs.readFileSync(path.join(state.work, "translated.json"), "utf8"),
      );
      exported.lines[0].translation = "Edited by hand.";
      const file = path.join(state.work, "edited.json");
      fs.writeFileSync(file, JSON.stringify(exported));
      await page.click("Project");
      await page.click("Export/Import");
      await chooseFile({ root: state.root, inspect: state.app.inspect }, file);
      await page.click("Import…");
      await page.waitText("Import translations?");
      await page.shot(path.join(state.work, "logs", "manual-import.png"));
      await page.click("Import 1 translation");
      await page.waitText("Imported 1 translation");
      const again = path.join(state.work, "again.json");
      const project_id = (await page.call("workspace_snapshot")).application
        .project.id;
      await page.call("project_translation_export", {
        project_id,
        path: again,
      });
      const first = JSON.parse(fs.readFileSync(again, "utf8")).lines[0];
      if (first.translation !== "Edited by hand.")
        throw new Error(`The import left "${first.translation}".`);
    },
  ],
];

/** Each message's rows and each choice in a game's map, in play order: what
 * players read, row by row. */
function shownRows(state, game) {
  const data = path.join(contentFolder(state.variants, game), "data");
  const map = JSON.parse(
    fs.readFileSync(path.join(data, "Map001.json"), "utf8"),
  );
  const shown = [];
  for (const event of map.events)
    for (const page of event?.pages ?? []) {
      let message = null;
      for (const command of [...page.list, { code: 0 }]) {
        if (command.code === 401) {
          message = [...(message ?? []), ...command.parameters[0].split("\n")];
          continue;
        }
        if (message?.length) shown.push(message);
        message = command.code === 101 ? [] : null;
        if (command.code === 102)
          shown.push(...command.parameters[0].map((choice) => [choice]));
      }
    }
  return shown;
}

/** Each message's and choice's text in a game's map, whitespace collapsed,
 * in play order: what players read, however its rows are laid out. */
const shownText = (state, game) =>
  shownRows(state, game)
    .map((rows) => rows.join(" ").replace(/\s+/g, " ").trim())
    .filter(Boolean);

/** Turns on First-line names in Context's speaker detection, as a user does
 * for a game whose messages name their speaker on a row of its own. */
async function firstLineNames(page) {
  await page.click("2Context");
  await page.click("Names & glossary");
  await page.click("Speaker detection");
  await page.click("First-line names");
  await page.click("Save & close");
  await until(
    "First-line names to be saved",
    async () =>
      (await page.call("workspace_snapshot")).guided.preferences.values
        .engine_options.FIRSTLINESPEAKERS === true,
  );
}

// The first-line-speaker game variant's message: its nameplate row and speech.
const nameplate = "新米警察官";
const nameplateSpeech =
  "「すいません‼ちょっと目を離したすきに\n　入り込みまして…‼";

const sharedFile = [
  [
    "Export the translated game's translation file from the Project page's Export/Import tab",
    async ({ page, state }) => {
      state.shared = path.join(state.work, "shared.json");
      await page.click("Project");
      await page.click("Export/Import");
      await chooseFile(
        { root: state.root, inspect: state.app.inspect },
        state.shared,
      );
      await page.click("Export…");
      await page.waitText("Saved ");
      const { lines } = JSON.parse(fs.readFileSync(state.shared, "utf8"));
      if (
        !lines.some(
          (line) => line.id.startsWith("Map001.json#") && line.translation,
        )
      )
        throw new Error("The export holds no translated map line.");
      if (!state.variants.includes("first-line-speaker")) return;
      // The nameplate is a line of its own, and its speech the next part.
      const name = lines.find((line) => line.source === nameplate);
      const speech = lines.find((line) => line.id === `${name?.id}~1`);
      const shape = (line) =>
        line && { kind: line.kind, speaker: line.speaker, source: line.source };
      const want = [
        { kind: "ui", speaker: null, source: nameplate },
        { kind: "dialogue", speaker: nameplate, source: nameplateSpeech },
      ];
      if (
        !/^Map001\.json#\/[^~]+$/.test(name?.id) ||
        JSON.stringify([shape(name), shape(speech)]) !== JSON.stringify(want)
      )
        throw new Error(
          `The export's nameplate lines: ${JSON.stringify([name, speech])}`,
        );
      // A file edited by hand may hold the speech on one row, too long for
      // a window's line, which Apply must wrap below the nameplate.
      const file = JSON.parse(fs.readFileSync(state.shared, "utf8"));
      const edited = file.lines.find((line) => line.id === speech.id);
      if (!edited?.translation)
        throw new Error(
          `The export's speech line has no translation: ${JSON.stringify(edited)}`,
        );
      edited.translation = edited.translation.replace(/\s*\n\s*/g, " ");
      fs.writeFileSync(state.shared, JSON.stringify(file));
    },
  ],
  [
    "Open an untranslated copy of the game with Guided steps and set it up",
    async ({ page, state }) => {
      state.guidedGame = state.game;
      state.game = path.join(path.dirname(state.game), "コピー");
      await makeGame(state.variants, state.game);
      await openFolder(page, state, state.game, "Guided steps");
      await setUp(page);
      if (state.variants.includes("first-line-speaker"))
        await firstLineNames(page);
    },
  ],
  [
    "Import the file on the Project page, then apply it in Translate: the copy shows the same text",
    async ({ page, state }) => {
      await page.click("Project");
      await page.click("Export/Import");
      await chooseFile(
        { root: state.root, inspect: state.app.inspect },
        state.shared,
      );
      await page.click("Import…");
      await page.waitText("Import translations?");
      await page.shot(path.join(state.work, "logs", "shared-import.png"));
      await page.click(/^Import [\d,]+ translations?$/);
      await page.waitText("Imported ");
      await page
        .click("Open Guided steps", 5_000)
        .catch(() => page.click("Translation"));
      await page.click("3Translate");
      for (const task of ["Database files", "Maps & events"]) {
        await page.click(task);
        await applyTask(page, task);
      }
      const theirs = shownText(state, state.guidedGame);
      const mine = shownText(state, state.game);
      if (JSON.stringify(mine) !== JSON.stringify(theirs))
        throw new Error(
          `The copy shows ${JSON.stringify(mine)}, the translated game ${JSON.stringify(theirs)}.`,
        );
      // A nameplate keeps its row, however the speech after it wraps.
      const first = (game) => shownRows(state, game).map((rows) => rows[0]);
      if (
        JSON.stringify(first(state.game)) !==
        JSON.stringify(first(state.guidedGame))
      )
        throw new Error(
          `The copy's messages start ${JSON.stringify(shownRows(state, state.game))}, the translated game's ${JSON.stringify(shownRows(state, state.guidedGame))}.`,
        );
    },
  ],
];

const assistantWrite = [
  "The assistant organizes and translates all the text, then writes it into the game",
  async ({ page, state }) => {
    await assistant(page, state, "organize");
    const run = JSON.parse(await assistant(page, state, "translate"));
    if (run.status !== "complete")
      throw new Error(`Run ${run.id}: ${run.status}, ${run.message || ""}`);
    await assistant(page, state, "write");
  },
];

// The unsent-lines game variant's messages of punctuation alone, and the
// English form DazedTL writes them in (results.unsent_line).
const unsentLines = { "「……」": '"..."', "！？": "!?" };

/** The punctuation-only lines the assistant extracted: no request of its run
 * sends them, the progress export marks their rows converted, and the game
 * holds them in English form. */
const unsentWritten = [
  "No request sends the lines of punctuation alone; the export marks them converted and the game holds them in English form",
  async ({ page, state }) => {
    const work = path.join(state.game, ".dazedtl/len-method/work");
    const read = (file) => JSON.parse(fs.readFileSync(file, "utf8"));
    const { run } = read(path.join(work, "scripted-assistant.json"));
    for (let index = 0, total = 1; index < total; index++) {
      const reply = await helper(
        page,
        state,
        "request",
        "--run",
        run,
        "--index",
        `${index}`,
      );
      total = reply.total;
      const sent = Object.values(reply.request.sources).filter(
        (source) => source in unsentLines,
      );
      if (sent.length)
        throw new Error(`Request ${index} sends ${sent.join(", ")}.`);
    }
    const rows = read(path.join(work, "translation-units.json")).parts.flatMap(
      (part) => read(path.join(state.game, part)).units,
    );
    const data = path.join(contentFolder(state.variants, state.game), "data");
    const lines = read(path.join(data, "Map001.json"))
      .events.flatMap((event) => event?.pages ?? [])
      .flatMap((page) => page.list)
      .filter((command) => command.code === 401)
      .map((command) => command.parameters[0]);
    for (const [source, english] of Object.entries(unsentLines)) {
      const row = rows.find((row) => row.source === source);
      if (!row?.converted || row.translation !== english)
        throw new Error(
          `The export's row of ${source}: ${JSON.stringify(row)}`,
        );
      if (!lines.includes(english) || lines.includes(source))
        throw new Error(`Map001.json doesn't hold ${source} as ${english}.`);
    }
    console.log(
      `\n  Written without a request: ${Object.values(unsentLines).join(", ")}`,
    );
  },
];

// The name-codes game variant's messages, as the request shows each to the
// model: actor 1 by the name the scripted glossary gives her.
const nameCodeLines = {
  "\\N[1]、こっちに来て。": "Mika、こっちに来て。",
  "\\V[7]は笑った。": "Mikaは笑った。",
};

/** The messages naming actor 1 by a code: the request the helper shows holds
 * her name in their place, and the export and the game hold the codes the
 * scripted assistant answered with the name. */
const nameCodesWritten = [
  "A request shows actor 1's name for her codes; the export and the game hold the codes",
  async ({ page, state }) => {
    const work = path.join(state.game, ".dazedtl/len-method/work");
    const read = (file) => JSON.parse(fs.readFileSync(file, "utf8"));
    const { run } = read(path.join(work, "scripted-assistant.json"));
    const shown = new Set();
    for (let index = 0, total = 1; index < total; index++) {
      const reply = await helper(
        page,
        state,
        "request",
        "--run",
        run,
        "--index",
        `${index}`,
      );
      total = reply.total;
      for (const source of Object.values(reply.request.sources))
        if (source in nameCodeLines) {
          if (!reply.request.context.user.includes(nameCodeLines[source]))
            throw new Error(`Request ${index} doesn't show ${source} named.`);
          shown.add(source);
        }
    }
    if (shown.size !== Object.keys(nameCodeLines).length)
      throw new Error(`Only ${[...shown].join(", ")} reached a request.`);
    const rows = read(path.join(work, "translation-units.json")).parts.flatMap(
      (part) => read(path.join(state.game, part)).units,
    );
    const data = path.join(contentFolder(state.variants, state.game), "data");
    const lines = read(path.join(data, "Map001.json"))
      .events.flatMap((event) => event?.pages ?? [])
      .flatMap((page) => page.list)
      .filter((command) => command.code === 401)
      .map((command) => command.parameters[0]);
    for (const source of Object.keys(nameCodeLines)) {
      const code = source.slice(0, 5);
      const row = rows.find((row) => row.source === source);
      if (!row?.translation.endsWith(code) || row.translation.includes("Mika"))
        throw new Error(
          `The export's row of ${source}: ${JSON.stringify(row)}`,
        );
      if (!lines.includes(row.translation))
        throw new Error(`Map001.json doesn't hold ${row.translation}.`);
    }
    console.log(`\n  Shown named: ${Object.values(nameCodeLines).join(", ")}`);
  },
];

/** The QA bar of Progress's assistant phases: its state and detail line. */
const progressQa = (page) =>
  page.evaluate(`(() => {
    const step = [
      ...document.querySelectorAll("[aria-label='Assistant phases'] > li"),
    ].find((item) => item.querySelector("span")?.firstChild?.textContent === "QA");
    return step
      ? { state: step.dataset.state, detail: step.querySelector("small")?.textContent || "" }
      : null;
  })()`);

/** Waits until Progress's QA bar reads `state` with `detail`, then saves a
 * screenshot of it as logs/`shot`. */
async function progressShowsQa(page, state, want, shot) {
  if (!(await progressQa(page))) await page.click("Progress");
  await until(
    `Progress's QA phase to read ${JSON.stringify(want)}`,
    async () => {
      const shown = await progressQa(page);
      return (
        shown?.state === want.state && shown.detail === (want.detail || "")
      );
    },
  );
  await page.shot(path.join(state.work, "logs", shot));
}

// What the scripted reviewer adds to the line it corrects (qa_reviewer.py);
// fitting may break the line before it.
const qaCorrection = "(checked)";
// The village chief's last line, which the extractor of assistant-released
// misses, by its pointer in data/Map001.json.
const missedLine = "/events/1/pages/0/list/8/parameters/0";

/** The QA of an MV/MZ game its orchestrator runs, after the injection
 * worker wrote it: the checks worker plays it and sends the line Text QA
 * counts never translated back through extraction, translation and
 * injection, the orchestrator coordinates Text QA's review, and the checks
 * worker reports QA complete and plays again, Progress holding QA at Final
 * check until that playtest settles. The orchestrator stops while the
 * checks are held, and a fresh one, from the prompt copied again, releases
 * and starts them again. */
const assistantQa = [
  [
    "The checks worker plays the game and organizes the line Text QA counts never translated; translation and injection workers translate and write it, and the checks worker prepares QA again",
    async ({ page, state }) => {
      const done = await orchestrator(page, state);
      const first = JSON.parse(done.said.checks[0]);
      console.log(`  Playtest: ${first.played}`);
      // QA counts the line the extractor missed as never translated; the
      // TitleMessage text no player sees stays reported only.
      const locations = first.organized.map(
        (row) => `${row.file}#${row.pointer}`,
      );
      console.log(`  Organized what QA counted: ${locations.join(", ")}`);
      if (locations.join() !== `data/Map001.json#${missedLine}`)
        throw new Error(`Text QA counted ${locations.join(", ")}.`);
      if (
        named(done.phases).join() !==
        "checks,translation,injection,checks,review"
      )
        throw new Error(`orchestrate named ${named(done.phases).join(", ")}.`);
      const after = await helper(page, state, "qa", "--status");
      if (after.untranslated)
        throw new Error(
          `Text QA still counts untranslated text: ${after.next}`,
        );
    },
  ],
  [
    "The orchestrator coordinates Text QA's review with the scripted reviewer and applies its correction",
    async ({ page, state }) => {
      const { corrected } = await reviewQa({ page, state });
      const data = path.join(contentFolder(state.variants, state.game), "data");
      if (
        !corrected.length ||
        !fs
          .readdirSync(data)
          .some((name) =>
            fs
              .readFileSync(path.join(data, name), "utf8")
              .includes(qaCorrection),
          )
      )
        throw new Error("Text QA's apply wrote no correction into the game.");
      // The plugin text the run translated lies outside the review, which
      // reads the game's data files, so QA is not done until qa --check
      // checks it.
      const status = await helper(page, state, "qa", "--status");
      if (
        !status.outside?.files.some((row) => row.file === "js/plugins.js") ||
        !status.next.includes("qa --check")
      )
        throw new Error(
          `Text QA names no plugin text outside its review: ${JSON.stringify(status.outside)} ${status.next}`,
        );
      console.log(`  Outside the review: ${JSON.stringify(status.outside)}`);
      // The Text QA tab says so too.
      await page.click("Text QA");
      await page.waitText(
        `The review leaves out ${status.outside.units} line${status.outside.units === 1 ? "" : "s"} your assistant translated`,
      );
      await page.shot(path.join(state.work, "logs", "qa-outside.png"));
      await page.click("Progress");
    },
  ],
  [
    "The orchestrator stops while its checks worker, having reported QA complete, holds the final check; Progress holds QA at Final check",
    async ({ page, state }) => {
      const done = await orchestrator(page, state, "--interrupt", "checks");
      if (done.interrupted !== "checks")
        throw new Error(`The checks were not interrupted: ${done.reply.next}`);
      const held = await helper(page, state, "orchestrate");
      if (held.phase !== "checks" || !held.holder)
        throw new Error(`The checks are not held: ${held.next}`);
      console.log(`  ${held.next}`);
      await progressShowsQa(
        page,
        state,
        { state: "current", detail: "Final check" },
        "qa-final-check.png",
      );
    },
  ],
  [
    "The user copies the prompt again, and a fresh orchestrator releases the held checks and starts them again, whose final check settles; Progress shows QA done",
    async ({ page, state }) => {
      const project_id = (await page.call("workspace_snapshot")).application
        .project.id;
      await page.call("translation_prepare", { project_id });
      const done = await orchestrator(page, state, "--until", "patch");
      console.log(`  Final check: ${done.said.checks.at(-1)}`);
      // The assistant's report of the playtest, which settled it.
      await page.waitText("Final check settled");
      await progressShowsQa(page, state, { state: "done" }, "qa-done.png");
      const { outside } = await helper(page, state, "qa", "--status");
      if (outside && outside.open !== 0)
        throw new Error(`QA reads done with ${JSON.stringify(outside)}.`);
    },
  ],
];

/** The project's API Batch run, as Progress reads it. */
async function batchRun(page) {
  const project = (await page.call("workspace_snapshot")).application.project;
  const { jobs } = await page.call("translation_state", {
    project_id: project.id,
  });
  return jobs.find((job) => job.kind === "translation" && job.mode === "batch");
}

// A Batch token allowance just above the database Batch the stand-in holds,
// about 116,000 tokens, so it leaves too little room for the Assistant-led
// run beside it.
const queuedAllowance = 150_000;

/** Shows the Assistant-led page's Progress tab, where its API runs are
 * approved. The page opens on Options until the assistant first uses the
 * project, and a background change never moves the user off it. */
async function openProgress(page) {
  await page.click("Translation");
  await page.click("Progress");
}

/** Opens `game` from the project menu, choosing `method` for a new game. */
async function openFolder(page, state, game, method) {
  await chooseFolder({ root: state.root, inspect: state.app.inspect }, game);
  const { project } = (await page.call("workspace_snapshot")).application;
  await page.click(project.name);
  await page.click("Open a game…");
  if (method) {
    await page.click(new RegExp(`^${method}`));
    await page.click(`Start with ${method}`);
  }
  await until(
    `${game} to open`,
    async () =>
      (await page.call("workspace_snapshot")).application.project?.source ===
      game,
  );
}

/** How many Batches the stand-in was asked to create. */
const created = (state) =>
  recordedRequests(path.join(state.work, "provider")).filter(
    (item) => item.method === "POST" && item.route === "/batches",
  ).length;

// Settings and Assistant-led preparation wait while a Guided run works, so
// both come before the database Batch, and the estimate is approved after it.
const queuedBatch = [
  [
    "Set the connection's Batch token allowance just above the database Batch",
    async ({ page }) => {
      const saved = await page.call("settings_get");
      const options = saved.modelOptions[model];
      if (!options)
        throw new Error("The stand-in model's options were not saved.");
      await page.call("settings_save", {
        revision: saved.revision,
        connection_id: saved.activeConnectionId,
        values: saved.values,
        model_options: {
          ...saved.modelOptions,
          [model]: { ...options, batchInputTokens: queuedAllowance },
        },
      });
    },
  ],
  [
    "Open a copy of the game Assistant-led, for an API Batch",
    async ({ page, state }) => {
      state.guidedGame = state.game;
      state.game = path.join(path.dirname(state.game), "コピー");
      await makeGame(state.variants, state.game);
      await openFolder(page, state, state.game, "Assistant-led");
      const { project } = (await page.call("workspace_snapshot")).application;
      const current = await page.call("translation_state", {
        project_id: project.id,
      });
      await page.call("translation_save", {
        project_id: project.id,
        revision: current.revision,
        values: { ...current.options, mode: "batch" },
      });
      await page.call("translation_prepare", { project_id: project.id });
    },
  ],
  [
    "The assistant sets up the game",
    ({ page, state }) => assistant(page, state, "setup"),
  ],
  [
    "The assistant organizes all the text into an API Batch estimate",
    ({ page, state }) => assistant(page, state, "organize", "--complete"),
  ],
  [
    "Back in the Guided game, submit the database as a Batch the stand-in holds",
    async (context) => {
      await openFolder(context.page, context.state, context.state.guidedGame);
      await context.page.click("Translation");
      await batch[1][1](context);
    },
  ],
  [
    "Approve the Assistant-led estimate on Progress; its first chunk waits unsent",
    async ({ page, state }) => {
      await openFolder(page, state, state.game);
      await openProgress(page);
      const before = created(state);
      await page.click("Approve and submit Batch");
      const run = await until("a chunk waiting for capacity", async () => {
        const job = await batchRun(page);
        return job?.batches?.[0]?.state === "queued" && job;
      });
      await page.waitText("Waiting for available Batch token capacity.");
      // Several polls later it still has sent nothing.
      await new Promise((resolve) => setTimeout(resolve, 12_000));
      const still = await batchRun(page);
      if (still.batches[0].state !== "queued" || created(state) !== before)
        throw new Error(
          `The chunk did not wait: ${JSON.stringify(still.batches[0])}`,
        );
      console.log(
        `\n  Run ${run.id}: ${run.batches.length} chunks, ${run.message}`,
      );
    },
  ],
  [
    "Release the held Batch; the queued chunk is sent and the run completes",
    async ({ page, state }) => {
      const modeFile = path.join(state.work, "provider/mode.json");
      const mode = JSON.parse(fs.readFileSync(modeFile, "utf8"));
      fs.writeFileSync(modeFile, JSON.stringify({ ...mode, hold: false }));
      const run = await until(
        "the Assistant-led run to complete",
        async () => {
          const job = await batchRun(page);
          if (["failed", "uncertain", "stopped"].includes(job.status))
            throw new Error(`Run ${job.id}: ${job.status}, ${job.message}`);
          return job.status === "complete" && job;
        },
        5 * 60_000,
      );
      if (run.batches.some((chunk) => chunk.state !== "complete" || !chunk.id))
        throw new Error(`Unsent chunks: ${JSON.stringify(run.batches)}`);
      console.log(`\n  Run ${run.id}: ${run.batches.length} chunks sent`);
    },
  ],
];

/** The project's newest Assistant-led run, as the helper reads it. */
async function organizedRun(page, state) {
  const remembered = JSON.parse(
    fs.readFileSync(
      path.join(state.game, ".dazedtl/len-method/work/scripted-assistant.json"),
      "utf8",
    ),
  );
  return helper(page, state, "run", "--run", remembered.run);
}

/** The units the scripted assistant organized whose source holds `text`. */
function unitsHolding(state, text) {
  const { units } = JSON.parse(
    fs.readFileSync(
      path.join(state.game, ".dazedtl/len-method/work/source-units.json"),
      "utf8",
    ),
  );
  return units.filter((unit) => unit.source.includes(text)).length;
}

/** Every job record saved in the scenario's profile that `match` picks. */
function savedJobs(state, match) {
  const found = [];
  const walk = (folder) => {
    for (const entry of fs.readdirSync(folder, { withFileTypes: true })) {
      const file = path.join(folder, entry.name);
      if (entry.isDirectory()) walk(file);
      else if (entry.name === "job.json") {
        const job = JSON.parse(fs.readFileSync(file, "utf8"));
        if (match(job)) found.push({ file, job });
      }
    }
  };
  walk(state.profile);
  return found;
}

// The waiting figures a restart keeps for repricing to read: the whole-game
// estimate and an Assistant-led quote waiting for approval. A Guided
// Translate estimate is a temporary preparation, which closing discards.
const waitingFigures = {
  whole: {
    match: (job) => job.action === "full_estimate" && job.status === "complete",
    figure: (job) => job.result,
  },
  assistant: {
    match: (job) =>
      job.kind === "translation" && job.status === "ready" && !!job.quote,
    figure: (job) => job.quote,
  },
};

/**
 * Saves every waiting figure as a release saved it before figures named
 * their price rules, then changed by `edit[kind](figure)`, while the app is
 * closed.
 */
function savedBeforePricingFix(state, restart, edit) {
  return restart(() => {
    for (const [kind, { match, figure }] of Object.entries(waitingFigures)) {
      const jobs = savedJobs(state, match);
      if (!jobs.length) throw new Error(`No waiting ${kind} figure was saved.`);
      for (const { file, job } of jobs) {
        delete figure(job).price_rules;
        edit[kind](figure(job));
        fs.writeFileSync(file, JSON.stringify(job, null, 2));
      }
    }
  });
}

/** The whole-game estimate, as Context shows it. */
async function wholeEstimate(page) {
  return (await page.call("workspace_snapshot")).guided.fullEstimate;
}

/** Requires the whole game's estimate to read current, or out of date. */
async function estimateReads(page, current, when) {
  if ((await wholeEstimate(page)).current !== current)
    throw new Error(
      `${when}, the whole game's estimate reads ${current ? "out of date" : "current"}.`,
    );
}

/** Estimates the whole game's cost again, as its Estimate again does. */
async function estimateWholeGame(page) {
  const project = (await page.call("workspace_snapshot")).application.project;
  await page.call("guided_full_estimate", { project_id: project.id });
  await page.idle();
  const estimate = await wholeEstimate(page);
  if (!estimate.current)
    throw new Error(
      `The whole-game estimate is not current: ${JSON.stringify(estimate)}`,
    );
  return estimate;
}

/** The Assistant-led quote's prices Progress shows. */
const quotePrices = ["cost", "live_cost", "batch_cost", "batch_cost_reused"];

const repriced = [
  [
    "Price the OpenAI preset's stand-in model so estimates cost something",
    async ({ page }) => {
      const saved = await page.call("settings_get");
      await page.call("settings_save", {
        revision: saved.revision,
        connection_id: saved.activeConnectionId,
        values: saved.values,
        model_options: {
          ...saved.modelOptions,
          [model]: {
            ...saved.modelOptions[model],
            inputRate: 30,
            outputRate: 120,
          },
        },
      });
    },
  ],
  [
    "Estimate the whole game's cost",
    async ({ page, state }) => {
      state.whole = await estimateWholeGame(page);
    },
  ],
  queuedBatch[1],
  queuedBatch[2],
  queuedBatch[3],
  [
    "Saved by a release before a pricing fix as Claude's estimate and an OpenAI quote from before cache counts, which can't be priced again: each asks to be estimated again, and Progress offers no Approve",
    async ({ page, state, restart }) => {
      page = await savedBeforePricingFix(state, restart, {
        whole: (result) => {
          for (const counts of Object.values(result.measured))
            counts.provider = "anthropic";
        },
        assistant: (quote) => {
          delete quote.cache_read_tokens;
          delete quote.cacheable_tokens;
        },
      });
      await openFolder(page, state, state.game);
      await openProgress(page);
      await page.waitText(
        "DazedTL corrected its prices after this estimate in a way that needs a new one.",
      );
      if (await page.locate("Approve and submit Batch"))
        throw new Error("An estimate priced by older rules can be approved.");
      await page.shot(path.join(state.work, "logs/assistant-outdated.png"));
      const outdated = await batchRun(page);
      await page.click("Estimate again");
      const fresh = await until(
        "a new Assistant-led estimate",
        async () => {
          const job = await batchRun(page);
          return job.id !== outdated.id && job.status === "ready" && job;
        },
        2 * 60_000,
      );
      if (fresh.pricing_changed || fresh.settings_changed)
        throw new Error(`The new estimate reads outdated: ${fresh.id}`);
      await openFolder(page, state, state.guidedGame);
      const whole = await wholeEstimate(page);
      if (whole.current !== false)
        throw new Error(
          `A Claude estimate priced by older rules reads current: ${JSON.stringify(whole)}`,
        );
      state.whole = await estimateWholeGame(page);
    },
  ],
  [
    "Saved by a release before a pricing fix at three times today's price: each shows today's price, and Approve freezes the price shown",
    async ({ page, state, restart }) => {
      await openFolder(page, state, state.game);
      const quote = (await batchRun(page)).quote;
      page = await savedBeforePricingFix(state, restart, {
        whole: (result) => {
          for (const task of result.tasks)
            for (const name of ["liveCost", "batchCost", "batchMaxCost"])
              task[name] *= 3;
        },
        assistant: (saved) => {
          for (const name of quotePrices)
            if (typeof saved[name] === "number") saved[name] *= 3;
        },
      });
      await openFolder(page, state, state.guidedGame);
      const whole = await wholeEstimate(page);
      const tasks = (value) => JSON.stringify(value.result.tasks);
      if (!whole.current || tasks(whole) !== tasks(state.whole))
        throw new Error(
          `The whole-game estimate shows ${tasks(whole)}, not today's ${tasks(state.whole)}.`,
        );
      await openFolder(page, state, state.game);
      await openProgress(page);
      const shown = await batchRun(page);
      for (const name of quotePrices)
        if (shown.quote[name] !== quote[name])
          throw new Error(
            `Progress shows ${name} ${shown.quote[name]}, not today's ${quote[name]}.`,
          );
      await page.shot(path.join(state.work, "logs/assistant-repriced.png"));
      await page.click("Approve and submit Batch");
      const approved = await until("the run's approval", async () => {
        const job = await batchRun(page);
        return job.approved && job;
      });
      const [frozen] = savedJobs(state, (job) => job.id === approved.id);
      if (JSON.stringify(frozen.job.quote) !== JSON.stringify(shown.quote))
        throw new Error(
          `Approve froze ${JSON.stringify(frozen.job.quote)}, not the shown ${JSON.stringify(shown.quote)}.`,
        );
    },
  ],
];

// The collapsed-line game's stand-in collapses every line holding it, so a
// Live run keeps each such line in Japanese.
const collapsed = "魔法の杖";

/** Switches the model on Progress, which must stay shown. */
async function switchModelOnProgress(page, from, next) {
  await page.click(from);
  await page.type('input[placeholder^="Search or enter a model"]', next);
  await page.click(new RegExp(`^(Use “)?${next}”?$`));
  await until(`Progress to show ${next}`, () =>
    page.evaluate(
      `document.querySelector(".translation-mode-summary")?.innerText.includes(${JSON.stringify(next)})`,
    ),
  );
}

const reorganized = [
  [
    "Open the game Assistant-led for Live API, the stand-in connected",
    async ({ page, state }) => {
      await openGame(page, {
        root: state.root,
        inspect: state.app.inspect,
        game: state.game,
        method: "Assistant-led",
      });
      // The OpenAI preset asks for each line by key, as Assistant-led API
      // requests do, which the stand-in answers.
      await connect(page, "", "openai");
      const project_id = (await page.call("workspace_snapshot")).application
        .project.id;
      const current = await page.call("translation_state", { project_id });
      await page.call("translation_save", {
        project_id,
        revision: current.revision,
        values: { ...current.options, mode: "live" },
      });
      await page.call("translation_prepare", { project_id });
    },
  ],
  assistantLed[1],
  [
    "The assistant organizes all the text; Progress switches the model and back in place, then its approved Live estimate translates it",
    async ({ page, state }) => {
      await assistant(page, state, "organize", "--complete");
      const estimate = await organizedRun(page, state);
      await openProgress(page);
      await switchModelOnProgress(page, model, "other-model");
      await page.shot(path.join(state.work, "logs/progress-model.png"));
      await switchModelOnProgress(page, "other-model", model);
      await page.click("Approve and start Live");
      const run = await until(
        "the Live run to end",
        async () => {
          const job = await organizedRun(page, state);
          return (
            ["complete", "failed", "uncertain"].includes(job.status) && job
          );
        },
        5 * 60_000,
      );
      if (run.status !== "complete")
        throw new Error(`Run ${run.id}: ${run.status}, ${run.message}`);
      // Progress reads the lines the run kept in Japanese left.
      const project_id = (await page.call("workspace_snapshot")).application
        .project.id;
      const { text } = (await page.call("translation_state", { project_id }))
        .progress.metrics;
      const kept = unitsHolding(state, collapsed);
      if (text.translated !== text.total - kept)
        throw new Error(
          `Progress counts ${text.translated} of ${text.total} lines translated, with ${kept} kept in Japanese.`,
        );
      console.log(
        `\n  Run ${run.id}: ${estimate.quote.units} lines quoted, ${text.translated} of ${text.total} translated`,
      );
    },
  ],
  [
    "A request shows each later part of the long scene sent with the English the part before it got for the lines it quotes",
    async ({ page, state }) => {
      const { id } = await organizedRun(page, state);
      let previous = null;
      let parts = 0;
      for (let index = 0, total = 1; index < total; index++) {
        const reply = await helper(
          page,
          state,
          "request",
          "--run",
          id,
          "--index",
          `${index}`,
        );
        total = reply.total;
        const messages = reply.request.params.messages;
        const block = messages.findIndex((message) =>
          `${message.content}`.startsWith(
            "Preceding English Translation (already delivered):",
          ),
        );
        if (block >= 0) {
          // Guided's block, just before the request's own text, holds the
          // last lines the part before got.
          const lines = messages[block].content
            .split("\n```\n")[1]
            .replace(/\n```$/, "")
            .split("\n");
          const before = Object.keys(previous.request.sources)
            .slice(-lines.length)
            .map((unit) => previous.result.translations[unit]);
          if (
            block !== messages.length - 2 ||
            JSON.stringify(lines) !== JSON.stringify(before)
          )
            throw new Error(
              `Request ${index} was sent with ${JSON.stringify(lines)}, not the English the part before got: ${JSON.stringify(before)}.`,
            );
          parts += 1;
        }
        previous = reply;
      }
      if (!parts)
        throw new Error("No request was sent with the English before it.");
      console.log(
        `\n  ${parts} later part${parts === 1 ? "" : "s"} sent with the English before`,
      );
    },
  ],
  [
    "Add a glossary entry and organize again; the estimate quotes only the lines the run kept in Japanese",
    async ({ page, state }) => {
      // The game's own entries come before the base glossary's.
      const glossary = path.join(state.game, ".dazedtl/glossary.txt");
      const text = fs.readFileSync(glossary, "utf8");
      const base = text.indexOf("# ── Base Glossary");
      fs.writeFileSync(
        glossary,
        base < 0
          ? `${text}\nミカ (Mika)\n`
          : `${text.slice(0, base)}ミカ (Mika)\n\n${text.slice(base)}`,
      );
      await assistant(page, state, "organize", "--complete");
      const run = await organizedRun(page, state);
      const kept = unitsHolding(state, collapsed);
      console.log(
        `\n  Run ${run.id}: ${run.quote.units} lines quoted again; the first run kept ${kept}`,
      );
      if (!kept || run.quote.units !== kept)
        throw new Error(
          `The estimate after the glossary edit quotes ${run.quote.units} lines, not the ${kept} kept in Japanese.`,
        );
    },
  ],
];

const assistantUpdate = [
  "Apply the update and copy the post-update task, the orchestrator's prompt in the project's mode and languages, starting at extraction",
  async ({ page }) => {
    await page.click(`Apply update to ${release.version}`);
    await page.waitText("Translate the new text", 5 * 60_000);
    await page.idle();
    const project_id = (await page.call("workspace_snapshot")).application
      .project.id;
    const start = (await page.call("translation_prepare", { project_id }))
      .handoff;
    // The post-update task is the one copied last, which the orchestrator
    // then runs.
    await page.click("Copy post-update task");
    await page.waitText("Task copied.");
    const { prompt } = await page.call("translation_update_task", {
      project_id,
    });
    // The language pair's note and the orchestrator's translation rules
    // come from the starting prompt itself.
    const pair = start.slice(0, start.indexOf("Translate this game"));
    const rules = start
      .split("\n\n")
      .filter((part) => /^(Assistant only|Live API or API Batch): /.test(part));
    if (rules.length !== 2)
      throw new Error("The starting prompt holds no translation rules.");
    const missing = [
      `${pair}Official update "${release.version}" is applied`,
      "Selected execution mode: Assistant only",
      "orchestrate starts at extraction",
      "Your workers translate those",
      ...rules,
    ].filter((text) => !prompt.includes(text));
    if (missing.length)
      throw new Error(
        `The post-update task lacks: ${missing.map((text) => text.slice(0, 80)).join(" | ")}`,
      );
    console.log(`\n  ${prompt.split("\n").slice(0, 12).join("\n  ")}`);
  },
];

/** Brings in version 1.1 under Checkpoints, up to its preview. */
/**
 * Makes the developer's release (`makeRelease`) and brings it in from
 * Checkpoints as `version`, up to its preview, which must read as a patch
 * when it is one and as a complete game otherwise.
 */
async function bringIn(page, state, version, { patch = false } = {}) {
  const folder = path.join(
    state.work,
    `リリース ${version}`,
    gameName(state.variants),
  );
  await makeRelease(state.variants, folder, { patch });
  await page.click(/^Start (another )?game update$/);
  // Typed, as a user may instead of choosing it in the folder dialog.
  await page.type("#update-official-folder", folder);
  await page.waitText("Complete game");
  await page.type("#update-version", version);
  await page.click("Prepare new release");
  await page.click("Preview changes", 5 * 60_000);
  await page.waitText(`Apply update to ${version}`, 5 * 60_000);
  const text = await page.text();
  const heading = `Review update to ${version}`;
  const read = text
    .slice(text.indexOf(heading) + heading.length)
    .startsWith("Patch ·");
  if (read !== patch)
    throw new Error(
      `The ${version} release reads as ${read ? "a patch" : "a complete game"}.`,
    );
}

/** Brings in version 1.1 under Checkpoints, up to its preview. */
const updateGame = (options) => [
  [
    "Open Checkpoints, the translation's Apply already its checkpoint",
    async ({ page }) => {
      await page.click("Project");
      await page.click("Checkpoints");
      await page.waitText("Start game update");
    },
  ],
  [
    `Bring in version 1.1${options?.patch ? " as its new Game.rgss3a alone" : ""}, which changes a profile the translation changed and describes an armor`,
    ({ page, state }) => bringIn(page, state, release.version, options),
  ],
];

const stoppedUpdate = [
  ...updateGame(),
  [
    "Apply it, stopping at the conflict as an apply the app closed during does",
    async ({ page, state }) => {
      const project = (await page.call("workspace_snapshot")).application
        .project;
      const { jobs } = await page.call("translation_state", {
        project_id: project.id,
      });
      const preview = jobs.find(
        (job) => job.action === "version_preview" && job.status === "complete",
      );
      // The app's Apply resolves conflicts at once; stopping before that is
      // what an update interrupted mid-apply leaves for Checkpoints.
      runPython(
        pythonCommand(
          state,
          path.join(import.meta.dirname, "stopped_update.py"),
          state.root,
          path.join(state.profile, "workspace"),
          preview.id,
        ),
      );
      await page.waitText("Finish the interrupted update");
      await until("Checkpoints to offer to cancel the update", () =>
        page.locate("Cancel update & restore translation"),
      );
    },
  ],
];

const ace = (state) => state.variants[0] === "ace";

/** The game's database file `name` as JSON; a VX Ace game's converted copy. */
function gameJson(state, name) {
  const folder = ace(state)
    ? path.join(state.game, "ace_json")
    : path.join(contentFolder(state.variants, state.game), "data");
  return JSON.parse(fs.readFileSync(path.join(folder, name), "utf8"));
}

/** The bytes of the game's data files, which Apply writes, by path. */
function gameData(state) {
  const folders = ace(state)
    ? ["Data", "ace_json"]
    : [
        path.relative(state.game, contentFolder(state.variants, state.game)),
      ].map((folder) => path.posix.join(folder, "data"));
  const files = new Map();
  for (const folder of folders)
    for (const entry of fs.readdirSync(path.join(state.game, folder), {
      withFileTypes: true,
    }))
      if (entry.isFile())
        files.set(
          `${folder}/${entry.name}`,
          fs.readFileSync(path.join(state.game, folder, entry.name)),
        );
  return files;
}

/**
 * The text a player's game reads from the patch's database file `name`:
 * an Ace game's packed Data, whose strings Ruby keeps as UTF-8, or an MV or
 * MZ file without the `_original` copies DazedTL keeps in it.
 */
function patchText(state, files, name) {
  const entry = ace(state)
    ? `Data/${path.basename(name, ".json")}.rvdata2`
    : path.posix.join(
        path.relative(state.game, contentFolder(state.variants, state.game)),
        "data",
        name,
      );
  const data = files.get(entry);
  if (!data) throw new Error(`The patch ZIP lacks ${entry}.`);
  return ace(state)
    ? data.toString("utf8")
    : JSON.stringify(JSON.parse(data.toString("utf8")), (key, value) =>
        key === "_original" ? undefined : value,
      );
}

/** Requires the patch's database to hold the game's translated `texts`
 * and none of the Japanese `left` texts. */
function requirePatchText(state, files, name, texts, left = []) {
  const text = patchText(state, files, name);
  const missing = texts.filter((value) => !text.includes(value));
  if (texts.some((value) => !translated(value)) || missing.length)
    throw new Error(
      `The patch ZIP's ${name} lacks the translation ${JSON.stringify(missing.length ? missing : texts)}.`,
    );
  const kept = left.filter((value) => text.includes(value));
  if (kept.length)
    throw new Error(`The patch ZIP's ${name} holds ${JSON.stringify(kept)}.`);
}

/** The Status column of file `name` in the open translation task. */
async function fileStatus(page, name) {
  const lines = (await page.text()).split("\n");
  const at = lines.indexOf(name, lines.indexOf("Status"));
  return at < 0 ? null : lines[at + 2];
}

/** The armor version 1.1 describes. */
const armor = (state) => gameJson(state, "Armors.json")[1];

/** Releases, updates, releases again and undoes, the Apply before the undo
 * kept to compare with. With `patch`, version 1.1 is an encrypted game's
 * new archive alone, and a complete 1.2 is previewed after it. */
function releasing({ patch = false } = {}) {
  let before;
  const complete = [
    "Bring in a complete version 1.2, which reads as a complete game and removes nothing, then discard it",
    async ({ page, state }) => {
      await page.click("Project");
      await page.click("Checkpoints");
      await bringIn(page, state, "1.2");
      const text = await page.text();
      if (/\d\sremoved\b|applying it removes them/.test(text))
        throw new Error("The complete release would remove the game's files.");
      await page.click("Discard release");
      await until("Checkpoints to offer a new update", () =>
        page.locate(/^Start (another )?game update$/),
      );
    },
  ];
  return [
    [
      "Build a patch ZIP of the translation",
      async ({ page, state }) => {
        const files = await buildPatch(page);
        // The first actor's words, all translated.
        const [, actor] = gameJson(state, "Actors.json");
        requirePatchText(state, files, "Actors.json", [
          actor.name,
          actor.nickname,
          actor.profile,
        ]);
      },
    ],
    ...updateGame({ patch }),
    [
      "Check the preview's counts stay within the release's changes",
      async ({ page }) => {
        const text = await page.text();
        // The heading's version runs into the counts after it.
        const heading = `Review update to ${release.version}`;
        const after = text.slice(text.indexOf(heading) + heading.length);
        // The checkpoints of each version follow the review.
        const end = after.search(/\nVersion \d/);
        const review = end < 0 ? after : after.slice(0, end);
        // Counts keep their words together with no-break spaces.
        const count = (words) =>
          Number(
            new RegExp(`(\\d[\\d,]*)\\s${words.replaceAll(" ", "\\s")}`).exec(
              review,
            )?.[1] ?? 0,
          );
        const files = count("added") + count("changed") + count("removed");
        const lines = count("lines? to translate");
        const stay = count("translations? stays?");
        // The release changes a profile and describes an armor, and every
        // other translation stays. Set up's own files, such as Forge, are
        // none of its changes. VX Ace's archive patch also changes their
        // Data files.
        if (
          count("removed") ||
          review.includes("applying it removes them") ||
          /Forge|plugins\.js/.test(review) ||
          files > (patch ? 4 : 2) ||
          lines < 1 ||
          lines > 3 ||
          stay < 1
        )
          throw new Error(
            `The preview reads out of bounds: ${review.split("\n").slice(0, 4).join(" | ")}`,
          );
      },
    ],
    [
      "Apply the update, keeping the translation, the changed file Outdated",
      async ({ page, state }) => {
        await page.click(`Apply update to ${release.version}`);
        await page.waitText("Translate the new text", 5 * 60_000);
        await page.idle();
        const actors = gameJson(state, "Actors.json");
        if (!translated(actors[1].name) || !translated(actors[1].nickname))
          throw new Error(
            `The update lost the translation: ${actors[1].name}, ${actors[1].nickname}.`,
          );
        if (actors[1].profile !== release.profile)
          throw new Error(
            `The update kept no new profile: ${JSON.stringify(actors[1].profile)}.`,
          );
        if (armor(state).description !== release.description)
          throw new Error("The update brought in no armor description.");
        // An Ace game reads only an archive beside it, untranslated.
        const archive = fs
          .readdirSync(state.game)
          .find((name) => /^game\.rgss/i.test(name));
        if (archive)
          throw new Error(`The update put ${archive} beside the game's Data.`);
        // The task opens with the files the update changed selected.
        await page.click("Open Database files");
        await page.waitText("Reload from game…");
        for (const name of ["Actors.json", "Armors.json"]) {
          const status = await fileStatus(page, name);
          if (!status || ["Applied", "Done", "Ready to apply"].includes(status))
            throw new Error(`After the update ${name} reads ${status}.`);
        }
      },
    ],
    [
      "Reload, translate and apply what the update brought, then build the patch again",
      async ({ page, state }) => {
        await page.click("Reload from game…");
        await page.click("Reload files");
        await page.waitText("reloaded from the game");
        await page.idle();
        await translateTask(page, "Database files");
        before = gameData(state);
        await applyTask(
          page,
          "Database files",
          () =>
            translated(gameJson(state, "Actors.json")[1].profile) &&
            translated(armor(state).description),
        );
        const files = await buildPatch(page);
        requirePatchText(
          state,
          files,
          "Actors.json",
          [gameJson(state, "Actors.json")[1].profile],
          [release.profile],
        );
        requirePatchText(
          state,
          files,
          "Armors.json",
          [armor(state).description],
          [release.description],
        );
      },
    ],
    [
      "Undo that Apply in Checkpoints",
      async ({ page, state }) => {
        await page.click("Project");
        await page.click("Checkpoints");
        // The update's summary and task row read the current lines, none left.
        const finished = await page.text();
        const summary = /\nTranslate the new text\n+(.*)\n/.exec(finished)?.[1];
        const row = /\nDatabase files\n(.*)\n/.exec(finished)?.[1];
        if (
          // The release sends one translation back and keeps the others.
          !summary?.includes("back\u00a0to\u00a0Japanese") ||
          // Counts keep their words together with no-break spaces.
          /lines?\sto\stranslate/.test(summary) ||
          row !== "Actors.json, Armors.json"
        )
          throw new Error(
            `Translate the new text reads "${summary}" and "${row}".`,
          );
        // The newest checkpoint comes first.
        await page.click(/^More actions for Apply Database files,/);
        await page.click(/^Undo this change/);
        await page.waitText("Undone;");
        await page.idle();
        const now = gameData(state);
        const differ = [...new Set([...now.keys(), ...before.keys()])].filter(
          (name) => !now.get(name)?.equals(before.get(name) ?? Buffer.alloc(0)),
        );
        if (differ.length)
          throw new Error(
            `After the undo the game's ${differ.join(", ")} differ from before the Apply.`,
          );
        await page.click("Translation");
        await page.click(/^3Translate/);
        await page.click("Database files");
        await page.waitText("Names, descriptions and interface text.");
        const status = await fileStatus(page, "Actors.json");
        if (status !== "Ready to apply")
          throw new Error(`After the undo Actors.json reads ${status}.`);
        await page.click(/^5Release/);
        await page.waitText("Last saved patch ZIP\nOutdated");
      },
    ],
    ...(patch ? [complete] : []),
  ];
}

/**
 * Clicks the control named `name`, which copies a task, and returns the text
 * it copied: the app's main process, at the inspector port, hands it over
 * instead of the clipboard.
 */
async function copyTask(page, state, name) {
  const main = await Page.connect(state.app.inspect, {
    root: state.root,
    node: true,
  });
  try {
    await main.evaluate(`(() => {
      const { clipboard } = process.mainModule.require("electron");
      globalThis.scenarioCopies = [];
      clipboard.writeText = (text) => void globalThis.scenarioCopies.push(text);
    })()`);
    await page.click(name);
    return await until(`"${name}" to copy its task`, () =>
      main.evaluate("globalThis.scenarioCopies[0]"),
    );
  } finally {
    main.close();
  }
}

/**
 * The assistant gives tool feedback as the translation's last step, and the
 * row where the method's work ends shows it: Copy for Discord and View give
 * DazedTL's facts and then the feedback, and Save file writes the same. The
 * caller opens the screen first; `mode` is the method's name as it reads.
 */
async function toolFeedbackShown(page, state, mode, given) {
  // Windows prints the assistant's lines with CRLF endings.
  const saved = (given ?? (await assistant(page, state, "feedback")))
    .replace(/\r\n/g, "\n")
    .trim();
  await page.waitText("Tool feedback");
  const copied = await copyTask(page, state, "Copy for Discord");
  const game = (await page.call("workspace_snapshot")).application.project.name;
  if (
    !copied.startsWith("**DazedTL tool feedback**\n**DazedTL version:** ") ||
    !copied.includes(`\n**Game:** ${game} (`) ||
    !copied.includes(`\n**Mode:** ${mode}\n\n${saved}`) ||
    !copied.endsWith(saved)
  )
    throw new Error(`Copy for Discord gave ${JSON.stringify(copied)}.`);
  await page.waitText("Copied. Paste it into DazedTL's Discord.");
  await page.shot(path.join(state.work, "logs", "tool-feedback-row.png"));
  await page.click("View");
  const shown = await until("the tool feedback dialog", () =>
    page.evaluate(
      `document.querySelector("dialog[open] pre.translation-report")?.textContent`,
    ),
  );
  if (shown !== copied)
    throw new Error(`View shows ${JSON.stringify(shown)}, not what Copy gave.`);
  const file = path.join(state.work, "logs", "tool feedback.md");
  await chooseFile({ root: state.root, inspect: state.app.inspect }, file);
  await page.click("Save file");
  await page.waitText(`Saved to ${file}.`);
  if (fs.readFileSync(file, "utf8") !== copied + "\n")
    throw new Error("Save file wrote other text than Copy for Discord gave.");
  await page.shot(path.join(state.work, "logs", "tool-feedback-dialog.png"));
  await page.click("Close");
}

/** Ticks an image's tile in Images to translate, as a click on its box. */
async function tickImage(page, filename) {
  const at = await page.evaluate(`(() => {
    const box = document.querySelector(${JSON.stringify(`input[aria-label="Select ${filename}"]`)});
    box.scrollIntoView({ block: "center" });
    const { x, y, width, height } = box.getBoundingClientRect();
    return { x: x + width / 2, y: y + height / 2 };
  })()`);
  for (const type of ["mousePressed", "mouseReleased"])
    await page.send("Input.dispatchMouseEvent", {
      type,
      ...at,
      button: "left",
      clickCount: 1,
    });
}

/** The lettered images of the lettered-images game and the notes the user
 * writes on them. */
const lettered = ["text_0000.png", "text_0001.png"];
const revisionNotes = {
  "img/pictures/text_0000.png": "Make the title twice as big.",
  "img/pictures/text_0001.png": "Translate the sign's lettering too.",
};
/** The loose-images game's lettered picture, outside img/ and Graphics/. */
const loosePicture = `images/${lettered[0]}`;
const notesField = 'dialog textarea[aria-label="Image revision notes"]';

/** Opens `filename` in Compare images from every image's view. */
async function compareImage(page, filename) {
  await page.click(/^All images/);
  await page.click(`Compare ${filename}`);
  await until(`Compare images to show ${filename}`, () =>
    page.evaluate(
      `!!document.querySelector(${JSON.stringify(notesField)})?.getClientRects().length && document.querySelector("dialog").innerText.includes(${JSON.stringify(filename)})`,
    ),
  );
}

const compareText = (page) =>
  page.evaluate(`document.querySelector("dialog").innerText`);

async function closeCompare(page) {
  await page.click("Close");
  await until(
    "Compare images to close",
    async () =>
      !(await page.evaluate(
        `!!document.querySelector(${JSON.stringify(notesField)})?.getClientRects().length`,
      )),
  );
}

/** The revision note Compare images shows for `filename`. */
async function shownNote(page, filename) {
  await compareImage(page, filename);
  const note = await page.evaluate(
    `document.querySelector(${JSON.stringify(notesField)}).value`,
  );
  await closeCompare(page);
  return note;
}

/** Fails unless Compare images shows each image's revision note. */
async function notesShown(page, when) {
  for (const [id, note] of Object.entries(revisionNotes)) {
    const shown = await shownNote(page, path.basename(id));
    if (shown !== note)
      throw new Error(
        `${when}, Compare images shows ${JSON.stringify(shown)} as ${id}'s note.`,
      );
  }
}

const imagesProject = async (page) =>
  (await page.call("workspace_snapshot")).application.project.id;

/** The image `id` as the Images list reads it. */
async function imageRow(page, id) {
  const { items } = await page.call("images_list", {
    project_id: await imagesProject(page),
    asset_id: id,
    limit: 1,
  });
  return items[0];
}

/** Answers the copied investigation task `text` as an assistant does,
 * excluding the image `excluded`, finding the other lettered ones uncertain
 * and the rest without text, so the investigation ticks none. */
function investigateImages(text, excluded) {
  const file = /using request (.+?\.json)\./.exec(text)?.[1];
  if (!file) throw new Error("The copied task names no request.");
  const request = JSON.parse(fs.readFileSync(file, "utf8"));
  const assets = request.assets.map((asset) => ({
    id: asset.id,
    sourceHash: asset.sourceHash,
    classification:
      asset.id === excluded
        ? "excluded"
        : path.basename(asset.id).startsWith("text_")
          ? "uncertain"
          : "no_text",
    method: "visual",
    examined: true,
    reason: asset.id === excluded ? "The scripted assistant set it aside." : "",
    evidence: "contact sheet",
    variants: [],
  }));
  fs.writeFileSync(
    request.report,
    JSON.stringify({
      version: 1,
      kind: "discovery",
      projectId: request.projectId,
      requestId: request.id,
      inventoryRevision: request.inventoryRevision,
      complete: true,
      assets,
    }),
  );
}

/** Answers the copied image task `text` as the scripted assistant, giving
 * an error for the images whose IDs are in `errors`. */
function editImages(state, text, errors = []) {
  const request = /using request (.+?\.json)\./.exec(text)?.[1];
  if (!request) throw new Error("The copied task names no request.");
  runPython(
    pythonCommand(
      state,
      path.join(import.meta.dirname, "assistant.py"),
      "edit-images",
      "--game",
      state.game,
      "--request",
      request,
      ...errors.flatMap((id) => ["--error", id]),
    ),
  );
  return JSON.parse(fs.readFileSync(request, "utf8"));
}

/** The working copy of image `id` that `request` names, as it holds now. */
const editedCopy = (state, request, id) =>
  fs.readFileSync(
    path.join(
      state.game,
      request.assets.find((asset) => asset.id === id).editable,
    ),
  );

/** Applies the images ready to apply through Guided's review of them. */
async function applyImages(page, count) {
  const images = count === 1 ? "1 image" : `${count} images`;
  await page.click(`Apply to game (${count})`);
  await page.click(`Apply ${images}`);
  await page.idle();
}

/** The steps of the images-revised scenario. */
const imagesRevised = () => {
  // The revision task the footer copied, which the assistant answers.
  let revisionTask = "";
  // The editing request of that task, naming each image's working copy.
  let revision;
  return [
    [
      "Translate a lettered image the investigation excluded and apply it",
      async ({ page, state }) => {
        await page.click("3Translate");
        await page.click(/^Images\b/);
        await page.waitText(lettered[1]);
        // An exclusion is a finding that leaves the image unticked, not a
        // skip, so the user can still tick the image and translate it.
        const [id] = Object.keys(revisionNotes);
        const investigation = await taskWorker(
          page,
          state,
          await copyTask(page, state, "Copy investigation task"),
        );
        investigateImages(investigation.text, id);
        await investigation.finish();
        await until("the investigation's findings", async () => {
          const row = await imageRow(page, id);
          return row?.classification === "excluded" && row.state !== "skipped";
        });
        const { selection } = await page.call("images_state", {
          project_id: await imagesProject(page),
        });
        if (selection.length)
          throw new Error(`The investigation ticked ${selection.join(", ")}.`);
        await tickImage(page, lettered[0]);
        const request = await editTask(
          page,
          state,
          await copyTask(page, state, "Copy translation task (1)"),
        );
        await applyImages(page, 1);
        await until(
          "the image to read Applied",
          async () => (await imageRow(page, id))?.state === "applied",
        );
        if (
          !fs
            .readFileSync(path.join(state.game, id))
            .equals(editedCopy(state, request, id))
        )
          throw new Error("The game's image is not the edited copy.");
      },
    ],
    [
      "Write revision notes on it and on an image never translated in Compare images",
      async ({ page, state }) => {
        for (const [id, note] of Object.entries(revisionNotes)) {
          await compareImage(page, path.basename(id));
          await page.type(notesField, note);
          if (id.endsWith(lettered[0])) {
            await until("the note's hint", async () =>
              (await compareText(page)).includes(
                "Kept with this image until your assistant's report answers it.",
              ),
            );
            await page.shot(path.join(state.work, "logs/compare-note.png"));
          }
          await closeCompare(page);
        }
        // The notes save with the list.
        await until("the notes to save", async () => {
          const { notes } = await page.call("images_state", {
            project_id: await imagesProject(page),
          });
          return Object.entries(revisionNotes).every(
            ([id, note]) => notes?.[id]?.text === note,
          );
        });
      },
    ],
    [
      "The notes stay after leaving Images and restarting the app",
      async ({ page, state, restart }) => {
        await notesShown(page, "After closing Compare images");
        await page.click("Database files");
        await page.waitText("Names, descriptions and interface text.");
        await page.click(/^Images\b/);
        await notesShown(page, "After leaving Images");
        page = await restart(async () => {});
        await page.click("Translation");
        await page.click(/^Images\b/);
        await notesShown(page, "After a restart");
        await until("the footer's revision task", () =>
          page.locate("Copy revision task (2)"),
        );
        await page.shot(path.join(state.work, "logs/footer-revision-task.png"));
        // The task card says which images hold the notes and lists them all,
        // even from a search that hides them.
        await page.type('input[aria-label="Search images"]', "cg");
        await page.click("2 images have revision notes");
        await until(
          "the Notes view to list the noted images",
          async () =>
            (await page.evaluate(
              `[...document.querySelectorAll(".image-grid:not([inert]) .image-tile-name")].map((name) => name.textContent).join()`,
            )) === lettered.join(),
        );
        await page.shot(path.join(state.work, "logs/notes-view.png"));
      },
    ],
    [
      "Copy revision task (2) in the footer sends both notes in one task",
      async ({ page, state }) => {
        // The task's text, which its worker reads.
        revisionTask = await copyTask(page, state, "Copy revision task (2)");
        const { text } = await taskWorker(page, state, revisionTask);
        const request = /using request (.+?\.json)\./.exec(text)?.[1];
        const { assets } = JSON.parse(fs.readFileSync(request, "utf8"));
        const sent = Object.fromEntries(
          assets.map((asset) => [asset.id, asset.revisionNotes]),
        );
        if (JSON.stringify(sent) !== JSON.stringify(revisionNotes))
          throw new Error(`The revision task sent ${JSON.stringify(sent)}.`);
        for (const [id, note] of Object.entries(revisionNotes))
          if (!text.includes(`- ${id}: ${note}`))
            throw new Error(`The copied task does not list ${id}'s note.`);
        await compareImage(page, lettered[0]);
        await until("the sent note's hint", async () =>
          (await compareText(page)).includes("Sent to your assistant"),
        );
        await page.shot(path.join(state.work, "logs/compare-sent.png"));
        await closeCompare(page);
      },
    ],
    [
      "The assistant revises the applied image and fails the other; the answered note joins its revision history",
      async ({ page, state }) => {
        const [revised, failed] = Object.keys(revisionNotes);
        // Its worker, asking again under its name, gets the same text.
        revision = await editTask(page, state, revisionTask, [failed]);
        await until("the revised image to read Ready to apply", async () => {
          return (await imageRow(page, revised))?.state === "ready";
        });
        await compareImage(page, lettered[0]);
        const history = await until(
          "Compare images to show the answered note in Revision history",
          async () => {
            const note = await page.evaluate(
              `document.querySelector(${JSON.stringify(notesField)}).value`,
            );
            const text = await compareText(page);
            const shown = text.split("Revision history\n")[1] || "";
            return !note && shown.includes(revisionNotes[revised]) && shown;
          },
        );
        // Newest first: the revision, then the first apply.
        if (!/^Revised .*\n.*\n[^]*Applied to the game /.test(history))
          throw new Error(`Revision history reads ${JSON.stringify(history)}.`);
        await page.shot(path.join(state.work, "logs/compare-history.png"));
        await closeCompare(page);
        // The failed image's note waits for another task.
        const note = await shownNote(page, lettered[1]);
        if (note !== revisionNotes[failed])
          throw new Error(
            `The failed image's note reads ${JSON.stringify(note)}.`,
          );
      },
    ],
    [
      "Apply to game puts the revised image back in the game",
      async ({ page, state }) => {
        const id = Object.keys(revisionNotes)[0];
        const before = fs.readFileSync(path.join(state.game, id));
        await applyImages(page, 1);
        const row = await until(
          "the revised image to read Applied",
          async () => {
            const found = await imageRow(page, id);
            return found?.state === "applied" && found;
          },
        );
        const game = fs.readFileSync(path.join(state.game, id));
        if (
          game.equals(before) ||
          !game.equals(editedCopy(state, revision, id))
        )
          throw new Error("The game's image is not the revised copy.");
        const kinds = row.revisions.map((entry) => entry.kind).join(", ");
        if (kinds !== "apply, revision, apply")
          throw new Error(`The image's revisions read ${kinds}.`);
        await compareImage(page, lettered[0]);
        const text = await compareText(page);
        if (!/^Applied\n/m.test(text.split("Zoom")[0]))
          throw new Error("Compare images does not read Applied.");
        await closeCompare(page);
      },
    ],
  ];
};

/**
 * `after` steps run in this version once it opened what an `upgrade`
 * scenario's earlier version left.
 * @type {Record<string, { description: string, game?: string,
 *   from?: "previous" | `v${string}`, upgrade?: boolean,
 *   steps: () => [string, (context: any) => Promise<unknown>][],
 *   after?: () => [string, (context: any) => Promise<unknown>][] }>}
 */
/** What Lines reads of the open project's `file`: its rows, and its lines
 * that are not translated summed by reason. */
async function linesOf(page, file) {
  const { id } = (await page.call("workspace_snapshot")).application.project;
  return page.call("project_lines", {
    project_id: id,
    file,
    query: "",
    untranslated: false,
    after: null,
  });
}

// Why a line is not translated, as its row says it (the backend's
// translation/left_reason); one that quotes a detail is given to its colon.
const leftReasons = {
  unsent: "Not sent yet. Translate sends it.",
  working: "The run is still working on it.",
  stopped:
    "The run was stopped before this line came back. Resume or Translate sends it.",
  failed:
    "The provider failed: The stand-in fails this request. Translate sends it again.",
  failedFile:
    "The provider failed on part of this file in its last run: The stand-in fails this request. Translate sends it again.",
  unkept: "The reply was not kept",
  refused: "The model refused it. Another model can translate it.",
  declined: "Your assistant declined it. Another model can translate it.",
  unsure:
    "Not sure it was sent: the request may have been billed. Review resume on Translate settles it.",
};

/**
 * Checks what Lines says of `file`: under its heading `sum`, and on each row
 * whose source is a text of `left` a sentence starting with that text's
 * reason, every other row reading a translation and no reason. Where the
 * run's timing decides what it left, `sum` lists each heading it may read
 * and `either` the texts that then read a reason, or a translation. Returns
 * what Lines read.
 */
async function leftLines(page, file, sum, left = {}, either = {}) {
  const read = await linesOf(page, file);
  const wrong = [];
  const sums = Array.isArray(sum) ? sum : [sum];
  const which = sums.indexOf(read.reasons ?? null);
  if (which < 0)
    wrong.push(
      `its heading sums "${read.reasons}", not "${sums.join('" or "')}"`,
    );
  if (which > 0) left = { ...left, ...either };
  const found = new Set();
  for (const row of read.rows) {
    const text = Object.hasOwn(left, row.source) ? row.source : null;
    if (text) found.add(text);
    const want = text ? left[text] : null;
    if (want ? !row.reason?.startsWith(want) : row.reason !== null)
      wrong.push(`${row.source} reads "${row.reason}", not "${want}"`);
    if (!want && row.translation === null)
      wrong.push(`${row.source} holds no translation and no reason`);
  }
  for (const text of Object.keys(left))
    if (!found.has(text)) wrong.push(`no row holds ${text}`);
  if (wrong.length) throw new Error(`Lines of ${file}: ${wrong.join("; ")}.`);
  return read;
}

/** Checks every line of `file` reads the one `reason` and its heading sums
 * them `label`. */
async function allLeft(page, file, reason, label) {
  const read = await linesOf(page, file);
  const count = read.rows.length;
  const sum = `${count} ${count === 1 ? "line" : "lines"} left: ${label}`;
  const other = read.rows.find((row) => row.reason !== reason);
  if (!count || other || read.reasons !== sum)
    throw new Error(
      `Lines of ${file} sums "${read.reasons}", not "${sum}"${other ? `, and ${other.source} reads "${other.reason}"` : ""}.`,
    );
}

/** Merges `change` onto the stand-in's mode, as `provider` does. */
function standIn(state, change) {
  const file = path.join(state.work, "provider/mode.json");
  const mode = fs.existsSync(file)
    ? JSON.parse(fs.readFileSync(file, "utf8"))
    : {};
  fs.writeFileSync(file, JSON.stringify({ ...mode, ...change }));
}

/** The project's newest Guided run. */
const lastRun = async (page) =>
  (await page.call("workspace_snapshot")).guided.runs[0];

const fateMaps = [
  "Map001.json",
  "Map002.json",
  "Map003.json",
  "Map004.json",
  "Map005.json",
];
const guardSpeaker = "森の番人";

/** What Lines must say of the line-fates maps after a Live run of them:
 * each map's request ended its own way. */
async function liveFates(page) {
  // A reply that is otherwise kept: only the collapsed line was left.
  await leftLines(page, "Map001.json", "1 line left: not kept", {
    "杖の話は崩れてしまった。": `${leftReasons.unkept}: `,
  });
  // The two maps hold one scene, and each sent its own request, which the
  // provider failed.
  const scene = {
    "この先は森の小道だ。": leftReasons.failed,
    "森でも提供元の失敗が起きた。": leftReasons.failed,
  };
  // A map's name comes back before its scene fails, and the run writes the
  // file only when the page that failed had paid for something first: here
  // the guard's name, which the first of the two maps to reach it asks for.
  // The other map's name was then left by what ended its file.
  for (const [file, name] of [
    ["Map002.json", "森の小道"],
    ["Map003.json", "夜の森"],
  ])
    await leftLines(
      page,
      file,
      [
        "2 lines left: provider failed",
        "3 lines left: 2 provider failed, 1 after a provider failure",
      ],
      scene,
      { [name]: leftReasons.failedFile },
    );
  await leftLines(page, "Map004.json", "2 lines left: not sure", {
    "届いたか不明な言葉だ。": leftReasons.unsure,
    "同じ依頼の言葉も不確かだ。": leftReasons.unsure,
  });
  // A refusal is the answer to its whole request, and the request for the
  // map's name was refused too.
  await leftLines(page, "Map005.json", "3 lines left: refused", {
    "この言葉は断られた。": leftReasons.refused,
    "同じ依頼の言葉も断られる。": leftReasons.refused,
    占い師の小屋: leftReasons.refused,
  });
}

/** Translates the line-fates maps and events live; the run fails. */
async function liveMaps({ page }) {
  await page.click("3Translate");
  await translateTask(page, "Maps & events", { failed: true });
}

const linesLeft = [
  [
    "Lines says of every line that it was not sent yet",
    async ({ page }) => {
      for (const file of ["Map001.json", "Actors.json"])
        await allLeft(page, file, leftReasons.unsent, "not sent yet");
    },
  ],
  [
    "Translate maps and events live, each map's request ending its own way, and Lines says of each line it left why",
    async ({ page }) => {
      await liveMaps({ page });
      await liveFates(page);
      // A file the run never had says nothing new.
      await allLeft(page, "Actors.json", leftReasons.unsent, "not sent yet");
    },
  ],
  [
    "Rename the guard in the glossary: no line's reason changes",
    async ({ page, state }) => {
      const file = path.join(state.game, ".dazedtl/glossary.txt");
      const entry = `${guardSpeaker} (Warden of the Wood)`;
      const lines = fs.existsSync(file)
        ? fs.readFileSync(file, "utf8").split("\n")
        : [];
      const held = lines.findIndex((line) => line.startsWith(guardSpeaker));
      const base = lines.findIndex((line) => line.startsWith("# ── Base"));
      if (held >= 0) lines[held] = entry;
      else lines.splice(base >= 0 ? base : lines.length, 0, entry);
      fs.writeFileSync(file, lines.join("\n"));
      await liveFates(page);
    },
  ],
  [
    "Stop a Live run of the database while the provider holds a request: its lines read in a run while it works, then stopped, the request it never heard of not sure",
    async ({ page, state }) => {
      standIn(state, { stall: true });
      await page.click("Database files");
      await page.click("Live");
      await page.click("Translate");
      await page.click("Start Live translation");
      await until(
        "the provider to hold the run's first request",
        async () => (await lastRun(page)).process?.submitted >= 1,
      );
      await allLeft(page, "Items.json", leftReasons.working, "in a run now");
      await page.click("Stop translation");
      await until("the run to stop", async () => {
        const run = await lastRun(page);
        return run.status === "stopped" && run.workerStatus !== "running";
      });
      standIn(state, { stall: false });
      const said = new Set();
      const { files } = (await page.call("workspace_snapshot")).guided;
      for (const { name, group } of files) {
        if (group !== "database") continue;
        for (const row of (await linesOf(page, name)).rows) {
          if (row.reason === null && row.translation !== null) continue;
          if (![leftReasons.stopped, leftReasons.unsure].includes(row.reason))
            throw new Error(
              `Lines of ${name}: ${row.source} reads "${row.reason}".`,
            );
          said.add(row.reason);
        }
      }
      if (said.size !== 2)
        throw new Error(
          `The stopped run's lines read only "${[...said].join('", "')}".`,
        );
    },
  ],
];

/** Checks every line of `file` that holds no translation reads a sentence
 * starting with `reason`, and its heading one of `sums`. */
async function fileLeft(page, file, sums, reason) {
  const read = await linesOf(page, file);
  const other = read.rows.find((row) =>
    row.translation === null
      ? !row.reason?.startsWith(reason)
      : row.reason !== null,
  );
  if (other || !sums.includes(read.reasons))
    throw new Error(
      `Lines of ${file} sums "${read.reasons}", not "${sums.join('" or "')}"${other ? `, and ${other.source} reads "${other.reason}"` : ""}.`,
    );
}

const linesLeftOlder = [
  [
    "Lines says of each map what the earlier version's run left of the file, and of no one line",
    async ({ page }) => {
      await fileLeft(
        page,
        "Map001.json",
        ["1 line left after a reply not kept"],
        "A reply for part of this file was not kept in its last run: ",
      );
      // Which of the two maps kept its name is the run's timing (liveFates).
      for (const file of ["Map002.json", "Map003.json"])
        await fileLeft(
          page,
          file,
          [2, 3].map((count) => `${count} lines left after a provider failure`),
          leftReasons.failedFile,
        );
      await fileLeft(
        page,
        "Map004.json",
        ["2 lines left after a request not sure sent"],
        "Not sure part of this file was sent in its last run: a request may have been billed. Review resume on Translate settles it.",
      );
      await fileLeft(
        page,
        "Map005.json",
        ["3 lines left after a refusal"],
        "The model refused part of this file in its last run. Another model can translate it.",
      );
    },
  ],
  [
    "Reload the maps from the game: the run sent the files as they were, and says nothing of the lines they hold now",
    async ({ page }) => {
      await page.click("Translation");
      await page.click("3Translate");
      await page.click("Maps & events");
      // Files unchanged in the game reload from Options.
      await page.click("Options");
      await page.click("Reload from game…");
      await page.click("Reload files");
      await page.waitText("reloaded from the game");
      await page.idle();
      for (const file of fateMaps)
        await allLeft(page, file, leftReasons.unsent, "not sent yet");
    },
  ],
];

/** How many requests the stand-in provider has had. */
const requestCount = (state) =>
  recordedRequests(path.join(state.work, "provider")).length;

/** Maps & events' row of a named map's `file`, which shows the map's name,
 * its lines and its status after the file's: "status · lines". */
async function fileRow(page, file) {
  const lines = (await page.text()).split("\n");
  const at = lines.indexOf(file, lines.indexOf("Status"));
  return at < 0 ? "" : `${lines[at + 3]} · ${lines[at + 2]}`;
}

/** The text of the chief's message whose name tag stands over dots alone
 * (game variant name-over-dots), as `game` holds it. */
const dotsMessage = (state) =>
  gameJson(state, "Map001.json")
    .events.flatMap((event) => event?.pages ?? [])
    .flatMap((page) => page.list)
    .find(
      (command) =>
        command.code === 401 &&
        command.parameters[0].endsWith("・・・・・・・"),
    )?.parameters[0];

const nameOverDots = [
  [
    "This version reads the map the earlier one left with the name unwritten as its saved work, never Needs review",
    async ({ page, state }) => {
      if (dotsMessage(state) !== "\\n<花>・・・・・・・")
        throw new Error(`The earlier version wrote ${dotsMessage(state)}.`);
      await page.click("Translation");
      await page.click(/^3Translate/);
      await page.click("Maps & events");
      const row = await fileRow(page, "Map001.json");
      if (!row.startsWith("Applied · "))
        throw new Error(`Map001.json reads ${row}.`);
    },
  ],
  [
    "Translate as a Batch: after its names, every reply is saved, so there is nothing to submit, and the Batch run writes the name from the saved replies without sending its text; the map reads Ready to apply",
    async ({ page, state }) => {
      const heard = requestCount(state);
      await page.click("Batch");
      await page.click("Translate");
      // Names and labels go first, Live, on their own approval.
      const names = "Translate names (Live)";
      const estimate = async () => {
        const text = await page.text();
        return text.includes("No new translation requests")
          ? "empty"
          : ((await page.locate("Submit Batch")) && "requests") ||
              ((await page.locate(names)) && "names");
      };
      let said = await until("the Batch estimate", estimate, 5 * 60_000);
      if (said === "names") {
        await page.click(names);
        said = await until(
          "the file text's Batch estimate",
          async () => {
            const now = await estimate();
            return now !== "names" && now;
          },
          5 * 60_000,
        );
      }
      if (said !== "empty")
        throw new Error("The Batch estimate asks to submit requests.");
      await page.click("Close");
      await until(
        "Map001.json to read Ready to apply",
        async () =>
          (await fileRow(page, "Map001.json")).startsWith("Ready to apply · "),
        2 * 60_000,
      ).catch(async () => {
        throw new Error(
          `Map001.json reads ${await fileRow(page, "Map001.json")}.`,
        );
      });
      // Only the names pass may ask for anything; no Batch was sent.
      const sent = sentSince(state, heard).filter(
        (line) => !["宿屋の主人", "村長", "ミカ", "花"].includes(line),
      );
      const batches = recordedRequests(path.join(state.work, "provider"))
        .slice(heard)
        .filter((item) => item.route !== "/chat/completions");
      if (sent.length || batches.length)
        throw new Error(
          `The provider heard ${JSON.stringify(sent)} and ${JSON.stringify(batches.map((item) => item.route))}.`,
        );
    },
  ],
  [
    "Apply: the game holds the translated name over the dots, every line of the map is translated and nothing reads Needs review",
    async ({ page, state }) => {
      await applyTask(page, "Maps & events", () =>
        /^\\n<Tested [^>]+>・・・・・・・$/.test(dotsMessage(state) ?? ""),
      );
      const row = await fileRow(page, "Map001.json");
      const [, done, all] = /^Applied · (\d+) \/ (\d+)$/.exec(row) ?? [];
      if (!done || done !== all) throw new Error(`Map001.json reads ${row}.`);
      if ((await page.text()).includes("Needs review"))
        throw new Error("Maps & events still shows Needs review.");
    },
  ],
];

/** The game text of each line the provider was asked to translate live
 * after its first `before` requests; a message is sent behind its speaker's
 * name, which is left out. */
const sentSince = (state, before) =>
  recordedRequests(path.join(state.work, "provider"))
    .slice(before)
    .filter((item) => item.route === "/chat/completions")
    .flatMap((item) => Object.values(sourceLines(item.body) ?? {}))
    .map((line) => String(line).replace(/^\[[^\]]*\]: /, ""));

const linesResent = [
  "The provider recovers: the next Translate of maps and events sends exactly the lines Lines said were left, and their reasons go",
  async ({ page, state }) => {
    standIn(state, { fail: [], unsure: [], decline: [], reply: {} });
    // A map's name left by what ended its file (liveFates) had come back:
    // the next run writes that reply and sends nothing for it.
    const left = [];
    for (const file of fateMaps)
      for (const row of (await linesOf(page, file)).rows)
        if (row.reason !== null && row.reason !== leftReasons.failedFile)
          left.push(row.source);
    const before = requestCount(state);
    await translateTask(page, "Maps & events");
    const sent = sentSince(state, before);
    const sorted = (lines) => JSON.stringify(lines.toSorted());
    if (!left.length || sorted(sent) !== sorted(left))
      throw new Error(
        `Lines said ${JSON.stringify(left)} were left, and Translate sent ${JSON.stringify(sent)}.`,
      );
    console.log(`\n  ${sent.length} lines left and sent again`);
    for (const file of fateMaps) await leftLines(page, file, null);
  },
];

// The code-read game's map whose events each hold text the game's code reads
// (tests/fixtures/game-variants/code-read), and Other event text's sources,
// each a kind of game code.
const codeMap = "Map010.json";
const codeSources = [
  "CODE122",
  "CODE357",
  "CODE657",
  "CODE355655",
  "CODE356",
  "CODE108",
];
// The source of each line of game code engine/util/rpgmaker_code_text reads
// in the map with every source on and every script pattern selected, in play
// order; the game's English text, such as the old shrine, is no line.
const codeLabels = [
  [11, 12, 13, 15, 16, 18].map((variable) => `Variable ${variable}`),
  ["TextPicture", "DTextPicture", "TextPicture"],
  ["TorigoyaMZ_NotifyMessage", "MyCaption show"],
  ["gameVariables.setValue", "BattleManager._logWindow.push('addText'"],
  ["BattleManager._logWindow.push('addText'", "gameVariables.setValue"],
  ["$gameScreen.OriginalMessage", ...Array(4).fill("Notice")],
  ["D_TEXT ", "D_TEXT ", "ShowInfo", "PushGab", "addLog", "DW_"],
  ["CommonPopup", "AddCustomChoice", "LL_InfoPopupWIndowMV"],
  ["MapCaption", "D_TEXT "],
  Array(4).fill("Picture text"),
  ["info:", "info:", "ActiveMessage:", "event_text", "Menu Name"],
  ["text_indicator", "NW名前指定", "<namePop:", "Label", "info:", "info:"],
  ["PushGab", "addLog", "PushGab", "D_TEXT ", "DW_", "ShowInfo", "PushGab"],
  ["LL_InfoPopupWIndowMV", "LL_InfoPopupWIndowMV", "MapCaption"],
  ["テキスト-", "=", "var text", "logtxt = ", ".setNickname", "_subject="],
  ["text =", "const text", "ex_a_name", "gameVariables.setValue"],
  ["$gameVariables._data", "BattleManager._logWindow.push('addText'"],
  ["$gameScreen.OriginalMessage", "Fuki_Set", "_EventSetting"],
  ["_章切り替えStart", "SkillLogAdd", "MobNameSet", "AddAddress"],
  ["var text", "AddAddress", "$gameMessage.add"],
  ["MobNameSet", "Notice", "$gameMessage.add"],
].flat();
/** Game text as Translate sends it, each control code a placeholder. */
const asSent = (text) => {
  let at = 0;
  return String(text).replace(
    /\\+[A-Za-z]+(?:\[[^\]]*\])?/g,
    () => `__PROTECTED_${at++}__`,
  );
};

/** What the stand-in's reply to the line of game text `source` holds and
 * no other line's: the game variant's own reply, else its marker (provider
 * translate). */
function standInWord(state, source) {
  const sent = asSent(source);
  const mode = JSON.parse(
    fs.readFileSync(path.join(state.work, "provider/mode.json"), "utf8"),
  );
  const reply = Object.entries(mode.reply ?? {}).find(([item]) =>
    sent.includes(item),
  );
  return reply ? reply[1] : translate(sent).split(" ")[1];
}

/** The words of `text`, as a reply reads once the engine has written it in
 * game code: its runs of letters and digits, apart from the escapes,
 * quotes, underscores and other marks a write may add or drop. */
const words = (text) =>
  String(text ?? "")
    .replace(/\\./g, " ")
    .match(/[\p{L}\p{N}]+/gu)
    ?.join(" ") ?? "";

/** Saves Other event text's sources `on` or off, on with the plugins the
 * registry offers by default and every script pattern selected. */
async function codeSourcesOn(page, on) {
  const { engineSchema } = (await page.call("workspace_snapshot")).guided;
  const field = (key) => engineSchema.find((item) => item.key === key);
  await saveEngineOptions(page, {
    ...Object.fromEntries(codeSources.map((key) => [key, on])),
    ...(on && {
      ENABLED_PLUGINS_357: field("ENABLED_PLUGINS_357").default,
      ENABLED_PATTERNS_355655: field("ENABLED_PATTERNS_355655").choices,
    }),
  });
}

/** What Maps & events reads of the code map: its Guided status, its entry
 * in Lines' list of files, and every count of lines the profile keeps. */
async function mapCounts(page, state) {
  const snapshot = await page.call("workspace_snapshot");
  const { files } = await page.call("project_lines_files", {
    project_id: snapshot.application.project.id,
  });
  const store = path.join(guidedFolder(state), "derived.json");
  const { sections } = JSON.parse(fs.readFileSync(store, "utf8"));
  return JSON.stringify({
    status: snapshot.guided.sourceStatus.lines[codeMap],
    listed: files.find((file) => file.name === codeMap),
    kept: Object.entries(sections).filter(([name]) =>
      name.startsWith("lines/"),
    ),
  });
}

/** Checks Maps & events reads the code map as `before` (mapCounts). */
async function sameCounts(page, state, before, when) {
  const now = await mapCounts(page, state);
  if (now !== before)
    throw new Error(
      `Maps & events reads the map otherwise ${when}: ${before} became ${now}.`,
    );
}

/** The command each row of Lines' `rows` stands at, as [event, page,
 * index], in the order Lines lists them; a row of no event's is left out. */
const commandOrder = (rows) =>
  rows.flatMap((row) => {
    const found = /#\/events\/(\d+)\/pages\/(\d+)\/list\/(\d+)\//.exec(row.id);
    return found ? [found.slice(1).map(Number)] : [];
  });

/**
 * Checks Lines of the code map lists every line of game code after the
 * command before it, in play order, each from its source (codeLabels),
 * marked as game code and read as translated or left with `left`, and
 * returns its rows of game code, with what Lines read.
 */
async function codeLines(page, left) {
  const read = await linesOf(page, codeMap);
  const code = read.rows.filter((row) => row.family);
  const wrong = [];
  const labels = code.map((row) => row.label);
  if (labels.join("|") !== codeLabels.join("|"))
    wrong.push(`it lists game code from ${labels.join(", ")}`);
  const order = commandOrder(read.rows);
  const sorted = order.toSorted(
    (a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2],
  );
  if (JSON.stringify(order) !== JSON.stringify(sorted))
    wrong.push(`its lines stand at ${JSON.stringify(order)}`);
  for (const row of read.rows) {
    if ((row.note === "Game code") !== !!row.family)
      wrong.push(`${row.source} is noted ${row.note}`);
    if (!row.family) continue;
    const want = row.translated ? null : left;
    if (row.reason !== want)
      wrong.push(`${row.label} ${row.source} reads "${row.reason}"`);
  }
  const translated = code.filter((row) => row.translated).length;
  if (
    JSON.stringify(read.code) !==
    JSON.stringify({ lines: code.length, translated })
  )
    wrong.push(`it counts ${JSON.stringify(read.code)}`);
  if (wrong.length)
    throw new Error(`Lines of ${codeMap}: ${wrong.join("; ")}.`);
  return { read, code };
}

/** Translates Other event text live, then applies it unless the run saved
 * nothing new, and returns the game text it sent. A run that sends a
 * kaomoji again rejects its reply, which still holds kana. */
async function translateCode(page, state) {
  await page.click(/^3Translate/);
  const before = requestCount(state);
  await translateTask(page, "Other event text", { failed: true });
  const sent = sentSince(state, before);
  const next = await until("Other event text's Apply to settle", async () => {
    if (await page.locate(/^Apply \(\d+\)$/)) return "apply";
    const text = await page.text();
    return (
      (!/Apply \(\d+\)/.test(text) || text.includes("Nothing new to apply.")) &&
      "skip"
    );
  });
  if (next === "apply") await applyTask(page, "Other event text");
  return sent;
}

/** Checks a run of Other event text sent every text of `left` and none of
 * the other lines of game code, `code` (codeLines), whose `text` is what it
 * would send. Lines the engine's own handlers read, which Lines does not
 * list, are sent too. */
function sentLeft(sent, code, left, text) {
  const asked = new Set(sent);
  const wanted = left.map(asSent);
  const missing = wanted.filter((item) => !asked.has(item));
  const others = new Set(
    code
      .map(text)
      .filter((item) => item !== null)
      .map(asSent)
      .filter((item) => !wanted.includes(item)),
  );
  const extra = [...asked].filter((item) => others.has(item));
  if (missing.length || extra.length)
    throw new Error(
      `Other event text's run left out ${JSON.stringify(missing)} and sent ${JSON.stringify(extra)}.`,
    );
}

const linesCode = [
  [
    "With Other event text's sources off, Lines lists none of the map's game code",
    async ({ page, state }) => {
      const read = await linesOf(page, codeMap);
      const code = read.rows.filter((row) => row.family || row.note);
      if (code.length || read.code !== null)
        throw new Error(
          `Lines of ${codeMap} lists game code: ${JSON.stringify(read.code)}, ${code.map((row) => row.source).join(", ")}.`,
        );
      state.counts = await mapCounts(page, state);
    },
  ],
  [
    "Turn every source on: Lines lists each line of game code after the command before it, from its source and not sent yet, its count beside the map's own, which stays as it was",
    async ({ page, state }) => {
      await codeSourcesOn(page, true);
      const { read } = await codeLines(page, leftReasons.unsent);
      const count = `0 of ${codeLabels.length} code lines`;
      if (read.code.translated)
        throw new Error(`Lines counts ${JSON.stringify(read.code)}.`);
      await sameCounts(page, state, state.counts, "once the sources are on");
      await openLinesFile(page, codeMap);
      await page.waitText(` · ${count}`);
      await page.click("Translation");
    },
  ],
  [
    "Translate and apply Other event text: it sends exactly the lines Lines said were left, and every line reads its reply but those the engine sends again, which say so",
    async ({ page, state }) => {
      const before = (await codeLines(page, leftReasons.unsent)).code;
      const left = before.filter((row) => !row.translated);
      const sent = await translateCode(page, state);
      sentLeft(
        sent,
        before,
        left.map((row) => row.source),
        (row) => row.translation,
      );
      // A kaomoji a reply kept reads against its source, so no line of the
      // map is sent again. The comment whose marker is Japanese the engine
      // reads again, but its reply holds none, so it sends none.
      const { code } = await codeLines(page, null);
      const still = code.filter((row) => !row.translated);
      if (still.length)
        throw new Error(
          `Lines leaves ${still.map((row) => `${row.label} ${row.source}`).join(", ")}.`,
        );
      const status = (await page.call("workspace_snapshot")).guided.sourceStatus
        .lines[codeMap];
      if (status.lines !== status.translated)
        throw new Error(`Maps & events reads ${JSON.stringify(status)}.`);
    },
  ],
  [
    "Translate Other event text again: it sends only the lines Lines says it sends again",
    async ({ page, state }) => {
      const { code } = await codeLines(page, null);
      const left = code.filter((row) => !row.translated);
      const sent = await translateCode(page, state);
      sentLeft(
        sent,
        code,
        left.map((row) => row.translation),
        (row) => row.translation,
      );
      await codeLines(page, null);
    },
  ],
  [
    "Take the game's Notice pattern out and put it back: its lines go from Lines and come back as they were, and Maps & events reads the map the same throughout",
    async ({ page, state }) => {
      const counts = await mapCounts(page, state);
      const { code } = await codeLines(page, null);
      await saveEngineOptions(page, { CUSTOM_355655: [] });
      const read = await linesOf(page, codeMap);
      const listed = read.rows.filter((row) => row.family);
      // Without it, the script that showed the morning's Notice starts the
      // $gameMessage.add block, which takes the line after it.
      const taken = "#/events/12/pages/0/list/23/";
      const kept = code.filter(
        (row) => row.label !== "Notice" && !row.id.includes(taken),
      );
      if (
        JSON.stringify(listed.map((row) => row.id)) !==
        JSON.stringify(kept.map((row) => row.id))
      )
        throw new Error(
          `Without the pattern Lines lists ${listed.map((row) => row.label).join(", ")}.`,
        );
      await sameCounts(page, state, counts, "without the pattern");
      const { CUSTOM_355655 } = gameOptions(state.variants);
      await saveEngineOptions(page, { CUSTOM_355655 });
      const back = await codeLines(page, null);
      if (JSON.stringify(back.code) !== JSON.stringify(code))
        throw new Error("The Notice lines came back otherwise.");
      await sameCounts(page, state, counts, "with the pattern back");
    },
  ],
  [
    "Edit a message of the map by hand: it reads as edited, and the game code and Maps & events' counts beside it as before",
    async ({ page, state }) => {
      // Source records off, Maps & events counts no line of a translated
      // map, so Lines lists no message to edit (bug list).
      if (state.variants.includes("records-off")) return;
      const { code } = await codeLines(page, null);
      await editLine(page, codeMap, "コメントを読む。", {
        text: "I read the comments.",
      });
      const edited = await lineRow(page, codeMap, "コメントを読む。");
      if (!edited.edited || edited.translation !== "I read the comments.")
        throw new Error(`The edit reads ${JSON.stringify(edited)}.`);
      const after = await codeLines(page, null);
      if (JSON.stringify(after.code) !== JSON.stringify(code))
        throw new Error("The edit changed the map's game code on Lines.");
      const status = (await page.call("workspace_snapshot")).guided.sourceStatus
        .lines[codeMap];
      if (status.lines !== status.translated)
        throw new Error(`Maps & events reads ${JSON.stringify(status)}.`);
    },
  ],
  [
    "Turn every source off: Lines lists no game code, and Maps & events reads the map as before",
    async ({ page, state }) => {
      const counts = await mapCounts(page, state);
      await codeSourcesOn(page, false);
      const read = await linesOf(page, codeMap);
      if (read.rows.some((row) => row.family) || read.code !== null)
        throw new Error(
          `Lines still lists game code: ${JSON.stringify(read.code)}.`,
        );
      await sameCounts(page, state, counts, "once the sources are off");
    },
  ],
];

/** Every Database files and Maps & events file's lines, as the Guided
 * status and Lines' list of files read them once counted. */
async function everyCount(page) {
  const project_id = await openProject(page);
  const status = await until("every file's lines to be counted", async () => {
    const found = (await page.call("workspace_snapshot")).guided.sourceStatus;
    return !found.counting?.length && found;
  });
  const { files } = await page.call("project_lines_files", { project_id });
  return JSON.stringify({ status: status.lines, files });
}

const codeSourcesTranslated = [
  "Turn every source of Other event text on, then translate and apply it",
  async ({ page, state }) => {
    await codeSourcesOn(page, true);
    await translateCode(page, state);
    state.counts = await everyCount(page);
  },
];

const linesCodeUpgraded = [
  [
    "This version reads every file's lines as the earlier one did, and Lines lists the map's game code, translated but for the lines the engine sends again",
    async ({ page, state }) => {
      const now = await everyCount(page);
      if (now !== state.counts)
        throw new Error(
          `The earlier version read ${state.counts}, and this one ${now}.`,
        );
      await codeLines(page, null);
    },
  ],
  [
    "Translate maps and events: nothing is sent",
    async ({ page, state }) => {
      await page.click("Translation");
      await page.click(/^3Translate/);
      const before = requestCount(state);
      const ended = await translateTask(page, "Maps & events");
      if (
        ended !== "No new translation requests" ||
        requestCount(state) > before
      )
        throw new Error(
          `Maps & events sent ${JSON.stringify(sentSince(state, before))}.`,
        );
    },
  ],
  linesCode[3],
];

const codeBatch = [
  "Submit Other event text as a Batch the stand-in holds",
  async ({ page, state }) => {
    standIn(state, { hold: true });
    await page.click(/^3Translate/);
    const reached = await reviewBatch(page, "Other event text");
    if (reached !== "ready")
      throw new Error(`The Batch's review ended ${reached}.`);
    await page.click("Submit Batch");
    await page.waitText("Files fill in when");
  },
];

const linesCodeBatch = [
  [
    "Lines says each line of game code the held Batch asks for is in the run",
    ({ page }) => codeLines(page, leftReasons.working),
  ],
  [
    "The provider answers: each reply of the Batch lands on its own line, and Apply writes them in the game",
    async ({ page, state }) => {
      standIn(state, { hold: false });
      await until(
        "the Batch to end",
        async () => {
          const run = await lastRun(page);
          return run.status !== "running" && run.process?.resultsCollected;
        },
        5 * 60_000,
      );
      await page.idle();
      const { code } = await codeLines(page, null);
      // A command two built-in handlers read holds the last one's reply,
      // which the engine writes over the first's. The earlier version sent a
      // plugin command's rows on one row, as its run was approved.
      const command = (row) => /#.*\/list\/\d+\//.exec(row.id)[0];
      const wrong = code.filter(
        (row) =>
          !code.some(
            (other) =>
              command(other) === command(row) &&
              [other.source, other.source.replaceAll("\n", " ")].some((sent) =>
                ` ${words(row.translation)} `.includes(
                  ` ${words(standInWord(state, sent))} `,
                ),
              ),
          ),
      );
      if (wrong.length)
        throw new Error(
          `The Batch wrote replies on other lines: ${wrong.map((row) => `${row.source} reads ${row.translation}`).join("; ")}.`,
        );
      await page.click("Translation");
      await page.click(/^3Translate/);
      await page.click("Other event text");
      await applyTask(page, "Other event text");
      await codeLines(page, null);
    },
  ],
];

/** Waits for a Batch's cost review, through the names it asks to translate
 * live first, and returns "ready", or "names failed" when that Live request
 * failed. */
async function batchReview(page) {
  const reached = (...also) =>
    until(
      "the Batch's review",
      async () =>
        ((await page.locate("Submit Batch")) && "ready") ||
        ((await page.locate("Try again")) && "names failed") ||
        (also.length && (await page.locate(also[0])) && "names"),
      5 * 60_000,
    );
  const next = await reached("Translate names (Live)");
  if (next !== "names") return next;
  await page.click("Translate names (Live)");
  return reached();
}

/** Starts a Batch of `task` up to its cost review (batchReview). */
async function reviewBatch(page, task) {
  await page.click(task);
  await page.click("Batch");
  await page.click("Translate");
  return batchReview(page);
}

/** The reason each line of the file open on the Lines page shows. */
const shownReasons = (page) =>
  page.evaluate(
    `[...document.querySelectorAll(".lines-view .lines-reason")].map((cell) => cell.textContent)`,
  );

const linesLeftBatch = [
  [
    "A Batch of maps and events whose Live names request the provider fails: a line the guard says reads that failure, every other the run that stopped",
    async ({ page, state }) => {
      const mode = JSON.parse(
        fs.readFileSync(path.join(state.work, "provider/mode.json"), "utf8"),
      );
      standIn(state, { fail: [...mode.fail, guardSpeaker] });
      await page.click("3Translate");
      const reached = await reviewBatch(page, "Maps & events");
      if (reached !== "names failed")
        throw new Error(`The names request did not fail: ${reached}.`);
      await leftLines(
        page,
        "Map002.json",
        "3 lines left: 2 provider failed, 1 stopped",
        {
          "この先は森の小道だ。": leftReasons.failed,
          "森でも提供元の失敗が起きた。": leftReasons.failed,
          森の小道: leftReasons.stopped,
        },
      );
      standIn(state, { fail: mode.fail });
    },
  ],
  [
    "Try again, submit the Batch and open a map in Lines while the provider holds it: its lines read in a run, and once the Batch is collected, with nothing clicked, what became of each",
    async ({ page, state }) => {
      standIn(state, { hold: true });
      await page.click("Try again");
      const reached = await batchReview(page);
      if (reached !== "ready")
        throw new Error(`The names request failed again: ${reached}.`);
      await page.click("Submit Batch");
      await page.waitText("Files fill in when");
      await page.click("Lines");
      await page.click(/^Map002\.json/);
      await until("the open map's lines to read in a run", async () => {
        const shown = await shownReasons(page);
        return (
          shown.length === 3 &&
          shown.every((reason) => reason === leftReasons.working)
        );
      });
      standIn(state, { hold: false });
      // The model refused the one request for every map's name.
      await until(
        "the open map's lines to read what became of them",
        async () =>
          JSON.stringify(await shownReasons(page)) ===
          JSON.stringify([
            leftReasons.failed,
            leftReasons.failed,
            leftReasons.refused,
          ]),
        5 * 60_000,
      );
    },
  ],
  [
    "Lines says of each line the Batch left why: the request two maps shared gives its failure to both, and the refused one for every map's name its refusal to each map",
    async ({ page }) => {
      await until(
        "the Batch to end",
        async () => {
          const run = await lastRun(page);
          return run.status !== "running" && run.process?.resultsCollected;
        },
        5 * 60_000,
      );
      await leftLines(
        page,
        "Map001.json",
        "2 lines left: 1 refused, 1 not kept",
        {
          "杖の話は崩れてしまった。": `${leftReasons.unkept}: `,
          はじまりの村: leftReasons.refused,
        },
      );
      const failed = "3 lines left: 1 refused, 2 provider failed";
      for (const [file, name] of [
        ["Map002.json", "森の小道"],
        ["Map003.json", "夜の森"],
      ])
        await leftLines(page, file, failed, {
          "この先は森の小道だ。": leftReasons.failed,
          "森でも提供元の失敗が起きた。": leftReasons.failed,
          [name]: leftReasons.refused,
        });
      // A Batch's result is the provider's whole answer: the gateway's 502
      // is a failure it is sure of.
      const lost =
        "The provider failed: The stand-in's gateway lost this request. Translate sends it again.";
      await leftLines(page, "Map004.json", failed, {
        "届いたか不明な言葉だ。": lost,
        "同じ依頼の言葉も不確かだ。": lost,
        峠の野営地: leftReasons.refused,
      });
      await leftLines(page, "Map005.json", "3 lines left: refused", {
        "この言葉は断られた。": leftReasons.refused,
        "同じ依頼の言葉も断られる。": leftReasons.refused,
        占い師の小屋: leftReasons.refused,
      });
    },
  ],
  [
    "Cancel a Batch of the database the provider had answered two requests of: a line of a canceled request reads stopped, one whose file the Batch failed that the file failed",
    async ({ page, state }) => {
      standIn(state, { hold: true, cancelKeeps: 2 });
      await page.click("Translation");
      await page.click("3Translate");
      const reached = await reviewBatch(page, "Database files");
      if (reached !== "ready")
        throw new Error(`The database Batch has no review: ${reached}.`);
      await page.click("Submit Batch");
      await page.waitText("Files fill in when");
      // The run strip's Cancel Batch, for each Batch the run submitted.
      const project_id = (await page.call("workspace_snapshot")).application
        .project.id;
      const run = await lastRun(page);
      for (const batch of run.process.batches) {
        const { token } = await page.call("guided_batch_cancel_preview", {
          project_id,
          run_id: run.id,
          batch_id: batch.id,
        });
        await page.call("guided_batch_cancel", { project_id, token });
      }
      await until(
        "the canceled Batch to end",
        async () => {
          const now = await lastRun(page);
          return now.status !== "running" && !now.process?.monitoring;
        },
        5 * 60_000,
      );
      standIn(state, { hold: false, cancelKeeps: 0 });
      const said = {};
      const { files } = (await page.call("workspace_snapshot")).guided;
      for (const { name, group } of files) {
        if (group !== "database") continue;
        for (const row of (await linesOf(page, name)).rows) {
          if (row.reason === null && row.translation !== null) continue;
          const kind = [
            leftReasons.stopped,
            "The last run failed on this file: The Batch ended without translating some of this file's lines",
          ].findIndex((start) => row.reason?.startsWith(start));
          if (kind < 0)
            throw new Error(
              `Lines of ${name}: ${row.source} reads "${row.reason}".`,
            );
          said[kind] = (said[kind] ?? 0) + 1;
        }
      }
      console.log(
        `\n  ${said[0] ?? 0} lines stopped, ${said[1] ?? 0} after their file failed`,
      );
      if (!said[0] || !said[1])
        throw new Error("The canceled Batch's lines read only one reason.");
    },
  ],
];

/** Every line Lines lists of the open project, by its source, with its
 * file's summed reasons. */
/** Checks what Lines says of each Assistant-led group in `groups`: every
 * line of a group given [reason, label] reads that reason, under a heading
 * that sums them `label`, and every line of a group given null is
 * translated. */
async function groupsLeft(page, groups) {
  for (const [group, left] of Object.entries(groups))
    if (left) await allLeft(page, group, ...left);
    else await leftLines(page, group, null);
}

/** Waits for the organized run to stop sending and returns it. */
const organizedEnd = (page, state) =>
  until(
    "the Live run to end",
    async () => {
      const job = await organizedRun(page, state);
      return ["complete", "failed", "uncertain"].includes(job.status) && job;
    },
    5 * 60_000,
  );

// An Assistant-led run sends a request for each group in this order and
// stops at the first the provider fails, so each step lets it one group
// further by changing what the stand-in does.
const apiFailed =
  "The provider failed: Provider rejected the request (HTTP 400). Translate sends it again.";
const apiUnsure =
  "Not sure it was sent: the request may have been billed. The run strip settles it.";
const apiLater = ["MapInfos", "Skills", "States", "System", "Other"];
const later = (left) =>
  Object.fromEntries(apiLater.map((name) => [name, left]));

const linesLeftApi = [
  reorganized[0],
  assistantLed[1],
  [
    "The assistant organizes all the text: every line reads not sent yet. Approve its Live estimate on Progress: the run keeps one reply but for a collapsed line, the provider fails the next request, and every later line reads stopped",
    async ({ page, state }) => {
      await assistant(page, state, "organize", "--complete");
      const unsent = [leftReasons.unsent, "not sent yet"];
      await groupsLeft(page, {
        Actors: unsent,
        Map001: unsent,
        Map005: unsent,
        ...later(unsent),
      });
      await openProgress(page);
      await page.click("Approve and start Live");
      const run = await organizedEnd(page, state);
      console.log(`\n  Run ${run.id}: ${run.status}, ${run.message}`);
      await leftLines(page, "Map001", "1 line left: not kept", {
        "杖の話は崩れてしまった。": `${leftReasons.unkept}: `,
      });
      const stopped = [leftReasons.stopped, "stopped"];
      await groupsLeft(page, {
        Actors: null,
        Items: null,
        Map002: [apiFailed, "provider failed"],
        Map003: stopped,
        Map004: stopped,
        Map005: stopped,
        ...later(stopped),
      });
    },
  ],
  [
    "Resume once the provider answers: the failed request is not sent again, the next is translated, and the one whose answer was lost reads not sure; reviewed on the helper, it reads stopped and the rest not sent yet",
    async ({ page, state }) => {
      standIn(state, { fail: [] });
      const { id } = await organizedRun(page, state);
      await helper(page, state, "start", "--run", id);
      const run = await until("the resumed run to stop", async () => {
        const job = await organizedRun(page, state);
        return job.status === "uncertain" && job;
      });
      // The run's worker ends a moment after its record says how it went.
      await until(
        "the run's worker to end",
        async () =>
          (await linesOf(page, "Map005")).rows[0].reason !==
          leftReasons.working,
      );
      const stopped = [leftReasons.stopped, "stopped"];
      await groupsLeft(page, {
        Map002: [apiFailed, "provider failed"],
        Map003: null,
        Map004: [apiUnsure, "not sure"],
        Map005: stopped,
        ...later(stopped),
      });
      const unsure = run.issues.find((issue) => issue.state === "uncertain");
      const { request } = await helper(
        page,
        state,
        "request",
        "--run",
        id,
        "--index",
        `${unsure.index}`,
      );
      await helper(
        page,
        state,
        "resolve-uncertain",
        "--run",
        id,
        "--batch",
        request.id,
        "--request-sha256",
        request.fingerprint,
        "--retry-reviewed",
      );
      const unsent = [leftReasons.unsent, "not sent yet"];
      await groupsLeft(page, {
        Map002: [apiFailed, "provider failed"],
        Map004: stopped,
        Map005: unsent,
        ...later(unsent),
      });
    },
  ],
  [
    "Organize again and approve the estimate of the rest: the lines the earlier run left are translated and lose their reason, and the model refuses two requests",
    async ({ page, state }) => {
      standIn(state, { unsure: [] });
      await assistant(page, state, "organize", "--complete");
      await openProgress(page);
      await page.click("Approve and start Live");
      const run = await organizedEnd(page, state);
      console.log(`\n  Run ${run.id}: ${run.status}, ${run.message}`);
      // The collapsed line was sent alone this time, and its request's
      // finding names no unit.
      await leftLines(page, "Map001", "1 line left: not kept", {
        "杖の話は崩れてしまった。": `${leftReasons.unkept}: Translation unusually short`,
      });
      // A refusal does not stop the run: the map names, which hold the
      // declined one, are refused too, and every other group is translated.
      const refused = [leftReasons.refused, "refused"];
      await groupsLeft(page, {
        Map002: null,
        Map003: null,
        Map004: null,
        Map005: refused,
        ...later(null),
        MapInfos: refused,
      });
    },
  ],
];

const linesLeftAssistant = [
  ...assistantLed,
  [
    "The assistant translated its first request and declines the next: the declined lines say so, the first request's are translated, and the rest wait in the run",
    async ({ page, state }) => {
      const { id } = await organizedRun(page, state);
      const { request } = await helper(
        page,
        state,
        "request",
        "--run",
        id,
        "--index",
        "1",
      );
      await helper(
        page,
        state,
        "decline",
        "--run",
        id,
        "--batch",
        request.id,
        "--reason",
        "The scripted assistant declines this request.",
      );
      const unsent = [leftReasons.unsent, "not sent yet"];
      await groupsLeft(page, {
        Actors: null,
        Classes: [leftReasons.declined, "declined"],
        Items: unsent,
        Map001: unsent,
      });
    },
  ],
];

const linesLeftManual = [
  manualLed[0],
  manualLed[1],
  [
    "Progress estimates the lines and the approved Live run stops at the request the provider fails: the two maps that share it both say so, the reply before it left its collapsed line, and the lines after it read stopped",
    async ({ page }) => {
      await page.click("Progress");
      await page.click("Estimate cost");
      await page.waitText("Nothing is sent until you approve this estimate.");
      await allLeft(page, "Map002.json", leftReasons.unsent, "not sent yet");
      await page.click("Approve and start Live");
      await until("the Live run to fail", async () => {
        const job = await latestRun(page);
        return job?.approved && job.status === "failed";
      });
      await leftLines(page, "Map001.json", "1 line left: not kept", {
        "杖の話は崩れてしまった。": `${leftReasons.unkept}: Translation unusually short`,
      });
      await groupsLeft(page, {
        "CommonEvents.json": null,
        "Map002.json": [apiFailed, "provider failed"],
        // It asked what Map002.json asked, and was never sent.
        "Map003.json": [apiFailed, "provider failed"],
        "Map004.json": [leftReasons.stopped, "stopped"],
        "Map005.json": [leftReasons.stopped, "stopped"],
      });
    },
  ],
];

// Lines edited by hand on the Lines page (the backend's
// translation/hand_edits).

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** The open project's ID. */
const openProject = async (page) =>
  (await page.call("workspace_snapshot")).application.project.id;

/** Waits for the work a save started to end: the app's, or while a paid
 * run works or waits for its approval beside it, its tool operations'. */
async function saveSettled(page) {
  const working = async () => (await page.call("workspace_snapshot")).guided;
  if (
    !(await working()).runs.some((run) =>
      ["running", "waiting"].includes(run.status),
    )
  )
    return page.idle();
  return until(
    "the tool operations to end",
    async () =>
      !(await working()).operations.some((item) =>
        ["ready", "running", "waiting"].includes(item.status),
      ),
  );
}

/** The row of `file` on Lines whose game text is `source`, or else holds
 * it. */
async function lineRow(page, file, source) {
  const { rows } = await linesOf(page, file);
  const row =
    rows.find((item) => item.source === source) ??
    rows.find((item) => item.source.includes(source));
  if (!row) throw new Error(`Lines of ${file} holds no line with ${source}.`);
  return row;
}

/**
 * Saves the line of `file` whose game text holds `source` as its editor's
 * Save does: `text` over its own text and `name` over its name box, each
 * left as the editor opened it when not given, with `loaded` in place of
 * the text the editor opened on, or with `remove` takes the line's edit
 * back. Waits for the save to end, and returns its reply with the editor it
 * was made from (`editor`) and the operation as it ended (`ended`).
 */
async function saveLine(
  page,
  file,
  source,
  { text, name, loaded, remove = false } = {},
) {
  const project_id = await openProject(page);
  const { id: line } = await lineRow(page, file, source);
  const editor = await page.call("project_line", { project_id, file, line });
  const reply = await page.call("project_line_save", {
    project_id,
    file,
    line,
    remove,
    parts: editor.parts.map((part) => ({
      id: part.id,
      loaded: loaded ?? part.loaded,
      text: (part.name ? name : text) ?? part.text,
    })),
  });
  let ended = null;
  if (reply.operation) {
    ended = await until("the save of the line to end", async () => {
      const { operations } = (await page.call("workspace_snapshot")).guided;
      const found = operations.find((item) => item.id === reply.operation);
      return (
        found &&
        !["ready", "running", "waiting"].includes(found.status) &&
        found
      );
    });
    await saveSettled(page);
  }
  return { ...reply, editor, ended };
}

/** Saves a line (saveLine), which must be written. */
async function editLine(page, file, source, change) {
  const reply = await saveLine(page, file, source, change);
  if (reply.problem || reply.ended?.status !== "complete")
    throw new Error(
      `The edit of ${source} was not saved: ${reply.problem || reply.ended?.message || "nothing changed"}`,
    );
  return reply;
}

/** The Guided workspace of the scenario's one project, which holds each
 * file's working copy. */
function guidedFolder(state) {
  const base = path.join(state.profile, "workspace/engine/workflows");
  const [only, ...more] = fs
    .readdirSync(base, { withFileTypes: true })
    .filter((entry) => entry.isDirectory());
  if (!only || more.length)
    throw new Error("The profile holds no one Guided workspace.");
  return path.join(base, only.name);
}

/** Everything a save of a line writes, as bytes by name: the game's data
 * files, its record of hand edits and each file's working copy. */
function editedFiles(state) {
  const files = gameData(state);
  const record = path.join(state.game, ".dazedtl/guided/hand-edits.json");
  files.set(
    "hand-edits.json",
    fs.existsSync(record) ? fs.readFileSync(record) : Buffer.alloc(0),
  );
  const copies = path.join(guidedFolder(state), "translated");
  for (const name of fs.existsSync(copies) ? fs.readdirSync(copies) : [])
    files.set(`translated/${name}`, fs.readFileSync(path.join(copies, name)));
  return files;
}

/** The names under which two readings of editedFiles differ. */
/** Orders texts by their UTF-16 code units, as `sort` does by default. */
const byText = (a, b) =>
  String(a) < String(b) ? -1 : String(a) > String(b) ? 1 : 0;

const filesChanged = (before, after) =>
  [...new Set([...before.keys(), ...after.keys()])].filter(
    (name) => !before.get(name)?.equals(after.get(name) ?? Buffer.alloc(0)),
  );

/** The line of the opened file whose text holds `source`, as it reads. */
const lineText = async (page, source) =>
  (
    await until(`the line holding ${source}`, () =>
      inLine(page, source, ".lines-text:last-child"),
    )
  ).text;

/** Lines handed to the coding assistant from Lines (translation/line_tasks). */
const linesAssistant = [
  [
    "Hand the line whose reply wasn't kept from its editor, then Map002's two failed lines from Copy task for 2 lines: one task waits for all three, counted in the panel above the list, each row saying it waits; in the smallest window the panel fits and an editor's four buttons wrap whole",
    async ({ page, state }) => {
      // The game's guidance, which every request carries.
      const guidance = path.join(state.game, ".dazedtl");
      fs.mkdirSync(path.join(guidance, "skills"), { recursive: true });
      fs.writeFileSync(
        path.join(guidance, "skills/game.md"),
        "# Game\n\nCONTEXT-MARKER: A short magical-girl adventure.\n",
      );
      fs.writeFileSync(
        path.join(guidance, "skills/quirks.md"),
        "# Quirks\n\nQUIRK-MARKER: The storyteller speaks softly.\n",
      );
      fs.appendFileSync(
        path.join(guidance, "glossary.txt"),
        "\n杖 (Staff) - The legendary staff. GLOSS-STAFF\nドラゴン (Dragon) - GLOSS-UNUSED\n",
      );
      await openLinesFile(page, "Map001.json");
      await clickAt(
        page,
        await until("the line's Edit", () =>
          inLine(page, "杖の話は崩れてしまった。", ".lines-edit"),
        ),
      );
      const one = await copyTask(page, state, "Copy translation task");
      if (
        !one.startsWith(
          "This is one user-requested DazedTL task, Lines for your assistant",
        )
      )
        throw new Error(
          `The editor copied ${JSON.stringify(one.slice(0, 120))}.`,
        );
      await page.waitText("0 of 1 saved");
      await page.waitText("1 line, in Map001.json");
      const waiting = await lineText(page, "杖の話は崩れてしまった。");
      if (!waiting.includes("Waiting for your assistant."))
        throw new Error(`The handed line reads ${JSON.stringify(waiting)}.`);
      await openLinesFile(page, "Map002.json");
      state.linesTask = await copyTask(page, state, "Copy task for 2 lines");
      await page.waitText("0 of 3 saved");
      await page.waitText("3 lines, in Map001.json and Map002.json");
      await page.waitText("2 lines left: with your assistant");
      await page.shot(
        path.join(state.work, "logs", "lines-assistant-handed.png"),
      );
      // A line edited by hand shows Save, Cancel, Copy translation task and
      // Remove my edit, which wrap whole in the smallest window, where the
      // file list hides behind its picker.
      await openLinesFile(page, "Map001.json");
      await typeLine(page, "ここは静かな村だ。", ["A quiet village."]);
      const size = await page.evaluate(
        "({ width: outerWidth, height: outerHeight })",
      );
      const app = { root: state.root, inspect: state.app.inspect };
      await page.resize(900, 520, app);
      await page.shot(
        path.join(state.work, "logs", "lines-assistant-handed-small.png"),
      );
      await clickAt(
        page,
        await until("the edited line's Edit", () =>
          inLine(page, "ここは静かな村だ。", ".lines-edit"),
        ),
      );
      const squeezed = await until("the editor's buttons", () =>
        page.evaluate(`(() => {
          const buttons = [...document.querySelectorAll(".lines-edit-actions button")];
          return buttons.length === 4 &&
            buttons.filter((button) => button.scrollWidth > button.clientWidth + 1
              || button.getBoundingClientRect().height > 48)
              .map((button) => button.textContent);
        })()`),
      );
      // Once it has scrolled itself into view, it shows whole.
      await pause(300);
      const cut = await page.evaluate(`(() => {
        const row = document.querySelector(".lines-view .lines-edit-box")
          .closest(".lines-line").getBoundingClientRect();
        const list = document.querySelector(".lines-view .virtual-list").getBoundingClientRect();
        const bottom = Math.min(list.bottom, innerHeight);
        return row.top >= list.top && row.bottom <= bottom + 1
          ? "" : \`its row spans \${row.top}-\${row.bottom} in \${list.top}-\${bottom}\`;
      })()`);
      await page.shot(
        path.join(state.work, "logs", "lines-assistant-editor-small.png"),
      );
      if (squeezed.length)
        throw new Error(`Squeezed editor buttons: ${squeezed.join(", ")}.`);
      if (cut) throw new Error(`The open editor is cut off: ${cut}.`);
      await clickAt(
        page,
        await until("the editor's Cancel", () =>
          inLine(
            page,
            "ここは静かな村だ。",
            ".lines-edit-actions button",
            "Cancel",
          ),
        ),
      );
      await page.resize(size.width, size.height, app);
    },
  ],
  [
    "The copied task's worker translates them: each request holds the game's context and Style & quirks, the glossary entries its line uses and no other, and the lines before it in English, and each file's lines go into the game in one checkpoint as the user's edits, which ends the task",
    async ({ page, state }) => {
      const before = (await checkpoints(page)).length;
      const done = JSON.parse(
        await assistant(page, state, "lines", "--line", state.linesTask),
      );
      const first = done.replies[0];
      for (const marker of ["CONTEXT-MARKER", "QUIRK-MARKER"])
        if (!first.guidance?.system?.includes(marker))
          throw new Error(`The requests' guidance lacks ${marker}.`);
      const requests = done.replies.flatMap((reply) => reply.requests ?? []);
      const tale = requests.find((request) =>
        Object.values(request.lines).some(
          (line) => line.text === "杖の話は崩れてしまった。",
        ),
      );
      if (
        !tale?.context.glossary?.includes("GLOSS-STAFF") ||
        requests.some((request) =>
          request.context.glossary?.includes("GLOSS-UNUSED"),
        )
      )
        throw new Error("A request's glossary holds the wrong entries.");
      if (!tale.delivered?.includes("A quiet village."))
        throw new Error(
          `The tale's request quotes ${JSON.stringify(tale.delivered)}.`,
        );
      if (done.replies.some((reply) => reply.refused?.length))
        throw new Error(`A save was refused: ${JSON.stringify(done.replies)}.`);
      for (const [file, source] of [
        ["Map001.json", "杖の話は崩れてしまった。"],
        ["Map002.json", "この先は森の小道だ。"],
        ["Map002.json", "森でも提供元の失敗が起きた。"],
      ]) {
        await openLinesFile(page, file);
        const text = await until(`${source} to be saved`, async () => {
          const read = await lineText(page, source);
          return read.includes("Tested line") && read;
        });
        if (!text.includes("Edited by you"))
          throw new Error(`${source} reads ${JSON.stringify(text)}.`);
      }
      await until(
        "the panel to go",
        async () => !(await page.text()).includes("Lines for your assistant"),
      );
      const made = (await checkpoints(page)).slice(
        0,
        (await checkpoints(page)).length - before,
      );
      // One checkpoint for each file's save, both lines of Map002 in one.
      const changed = made
        .map((checkpoint) =>
          ["Map001.json", "Map002.json"]
            .filter((file) =>
              checkpoint.names.some((name) => name.endsWith(file)),
            )
            .join(","),
        )
        .sort();
      if (
        JSON.stringify(changed) !==
        JSON.stringify(["Map001.json", "Map002.json"])
      )
        throw new Error(`The saves made ${JSON.stringify(made)}.`);
      const task = (await page.call("workspace_snapshot")).assistantTasks.find(
        (record) => record.kind === "lines",
      );
      if (task?.unfinished !== false)
        throw new Error(`The task reads ${JSON.stringify(task)}.`);
    },
  ],
  [
    "Hand Map003's failed lines, then Cancel: the panel goes, each row says again why it was left, and the task's worker hears that no line waits",
    async ({ page, state }) => {
      await openLinesFile(page, "Map003.json");
      const label = await until("Map003's Copy task", () =>
        page.evaluate(
          `[...document.querySelectorAll(".lines-head button")].map((button) => button.textContent).find((text) => text.startsWith("Copy task for"))`,
        ),
      );
      const size = await page.evaluate(
        "({ width: outerWidth, height: outerHeight })",
      );
      const app = { root: state.root, inspect: state.app.inspect };
      await page.resize(900, 520, app);
      await page.shot(
        path.join(state.work, "logs", "lines-assistant-head-small.png"),
      );
      await page.resize(size.width, size.height, app);
      const copied = await copyTask(page, state, label);
      await page.waitText("Lines for your assistant");
      await page.click("Cancel");
      await until(
        "the panel to go",
        async () => !(await page.text()).includes("Lines for your assistant"),
      );
      const text = await lineText(page, "この先は森の小道だ。");
      if (!text.includes("The provider failed"))
        throw new Error(`The taken-back line reads ${JSON.stringify(text)}.`);
      const done = JSON.parse(
        await assistant(page, state, "lines", "--line", copied),
      );
      if (
        done.replies[0].requests ||
        !done.replies[0].next.startsWith("No line waits")
      )
        throw new Error(`The worker heard ${JSON.stringify(done.replies[0])}.`);
    },
  ],
];

/** The game's checkpoints, the newest first. */
const checkpoints = async (page) =>
  (
    await page.call("project_checkpoints", {
      project_id: await openProject(page),
    })
  ).versions.flatMap((version) => version.checkpoints);

/**
 * Runs `attempt`, a save that must be refused with a sentence holding
 * `reason`: it starts no operation, sends the provider nothing, makes no
 * checkpoint and leaves the game, its record of hand edits and every
 * working copy as they were. Returns the save's reply.
 */
async function refusedEdit(page, state, what, reason, attempt) {
  const before = editedFiles(state);
  const saved = (await checkpoints(page)).length;
  const sent = recordedRequests(path.join(state.work, "provider")).length;
  const reply = await attempt();
  if (reply.operation || !reply.problem.includes(reason))
    throw new Error(
      `${what} was not refused with "${reason}": ${JSON.stringify({ operation: reply.operation, problem: reply.problem })}`,
    );
  await saveSettled(page);
  const changed = filesChanged(before, editedFiles(state));
  if (
    changed.length ||
    (await checkpoints(page)).length !== saved ||
    recordedRequests(path.join(state.work, "provider")).length !== sent
  )
    throw new Error(
      `${what} was refused, yet it wrote ${changed.join(", ") || "a checkpoint or sent a request"}.`,
    );
  return reply;
}

/** The commands of the event named `name` in the game's first map. */
const eventCommands = (state, name) =>
  gameJson(state, "Map001.json").events.find((event) => event?.name === name)
    .pages[0].list;

/** Requires `after`, an event's commands, to differ from `before` in the
 * commands at `places` alone, none added or dropped. */
function onlyChanged(what, before, after, places) {
  const differ = after
    .map((command, index) =>
      JSON.stringify(command) === JSON.stringify(before[index]) ? null : index,
    )
    .filter((index) => index !== null);
  if (
    after.length !== before.length ||
    JSON.stringify(differ) !== JSON.stringify(places)
  )
    throw new Error(
      `${what} changed the commands at ${differ.join(", ") || "no place"} of ${after.length}, not at ${places.join(", ")} of ${before.length}.`,
    );
}

/** A click of the mouse at a place in the window. */
async function clickAt(page, { x, y }) {
  for (const type of ["mousePressed", "mouseReleased"])
    await page.send("Input.dispatchMouseEvent", {
      type,
      x,
      y,
      button: "left",
      clickCount: 1,
    });
}

/** Opens `file` on the Lines page from its list of files. */
async function openLinesFile(page, file) {
  await page.click("Lines");
  await until(`Lines to list ${file}`, () =>
    page.evaluate(`(() => {
      const list = document.querySelector(".lines-files .virtual-list");
      const row = [...document.querySelectorAll(".lines-file")].find((item) =>
        item.textContent.includes(${JSON.stringify(file)}));
      if (row) row.click();
      else if (list) list.scrollTop += 200;
      return !!row;
    })()`),
  );
}

/** The center of what `selector` finds in the line of the opened file whose
 * text holds `source`, scrolled into view, with what the line reads; null
 * while the line or that part of it is not drawn. */
const inLine = (page, source, selector, name = null) =>
  page.evaluate(`(() => {
    const line = [...document.querySelectorAll(".lines-view .lines-line")]
      .find((row) => row.textContent.includes(${JSON.stringify(source)}));
    const found = [...(line?.querySelectorAll(${JSON.stringify(selector)}) ?? [])]
      .find((item) => ${JSON.stringify(name)} === null ||
        item.textContent.trim() === ${JSON.stringify(name)});
    if (!found) return null;
    found.scrollIntoView({ block: "nearest" });
    const box = found.getBoundingClientRect();
    return {
      x: box.x + box.width / 2,
      y: box.y + box.height / 2,
      text: line.innerText,
    };
  })()`);

/**
 * Edits the line of the opened file whose text holds `source` as a user
 * does: a click on its translation, `rows` typed over all of it with Enter
 * between them, and a click on Save. Returns what the line reads once the
 * save is refused, or once it reads `rows` as saved.
 */
async function typeLine(page, source, rows) {
  const line = (selector, name) =>
    until(`the line with ${source} to show ${name ?? selector}`, () =>
      inLine(page, source, selector, name),
    );
  await clickAt(page, await line(".lines-edit"));
  const box = '.lines-edit-box[aria-label="Translation"]';
  await clickAt(page, await line(box));
  const key = (name, code, more = {}) =>
    page.send("Input.dispatchKeyEvent", {
      type: "keyDown",
      key: name,
      code: name.length === 1 ? `Key${name.toUpperCase()}` : name,
      windowsVirtualKeyCode: code,
      ...more,
    });
  // The editor follows the caret a moment after a key moves it.
  await key("a", 65, { modifiers: 2, commands: ["selectAll"] });
  await pause(200);
  for (const [index, row] of rows.entries()) {
    if (index) {
      await key("Enter", 13, { text: "\r" });
      await pause(200);
    }
    await page.send("Input.insertText", { text: row });
  }
  await clickAt(page, await line(".lines-edit-actions button", "Save"));
  return until(`the save of ${source} to end`, async () => {
    const shown = await inLine(page, source, ".lines-text");
    if (!shown) return null;
    const refused = await inLine(page, source, ".lines-edit-refused");
    const open = await inLine(page, source, ".lines-edit-box");
    return refused || !open ? shown.text : null;
  });
}

// The choice-conditions game's gatekeeper, 門番, by a word of each line, and
// the chief's message, which holds two rows.
const gate = {
  file: "Map001.json",
  message: "通行証\\C[0]は持っているか",
  rows: [
    "\\N[1], do you hold the \\C[2]pass\\C[0]?",
    "None go through without it.",
  ],
  show: "通行証を見せる",
  back: "引き返す",
  chief: "森の奥に魔法の杖が眠っている",
};

/** The text the first message of the event named `name` holds in the game:
 * its text commands (code 401) after its first name box, a row each. */
const firstMessage = (state, name) => {
  const rows = [];
  for (const command of eventCommands(state, name).slice(1)) {
    if (command.code !== 401) break;
    rows.push(command.parameters[0]);
  }
  return rows.join("\n");
};
const gateText = (state) => firstMessage(state, "門番");
const chiefText = (state) => firstMessage(state, "村長");

/** The game's record of the lines edited by hand, by line ID. */
const handEdits = (state) => {
  const file = path.join(state.game, ".dazedtl/guided/hand-edits.json");
  return fs.existsSync(file)
    ? JSON.parse(fs.readFileSync(file, "utf8")).edits
    : {};
};

/** An edit that keeps a word of the game's own language. */
const sakura = "Sakura (桜)";

/** Requires the text `held`, which `what` names, to be `wanted`. */
function holds(what, held, wanted) {
  if (held !== wanted)
    throw new Error(
      `${what} holds ${JSON.stringify(held)}, not ${JSON.stringify(wanted)}.`,
    );
}

const linesEdited = [
  [
    "Edit the gatekeeper's message on Lines, typing a line break: the game holds the rows as typed, in the commands it had, as one checkpoint, and the line reads Edited by you",
    async ({ page, state }) => {
      const before = eventCommands(state, "門番");
      const saved = await checkpoints(page);
      await openLinesFile(page, gate.file);
      const shown = await typeLine(page, gate.message, gate.rows);
      await page.idle();
      if (!shown.includes(gate.rows[1]) || !shown.includes("Edited by you"))
        throw new Error(`The saved line reads ${JSON.stringify(shown)}.`);
      await page.shot(path.join(state.work, "logs", "lines-edited.png"));
      if (gateText(state) !== gate.rows.join("\n"))
        throw new Error(
          `The game holds ${JSON.stringify(gateText(state))}, not the rows as typed.`,
        );
      onlyChanged("The edit", before, eventCommands(state, "門番"), [1]);
      const now = await checkpoints(page);
      if (
        now.length !== saved.length + 1 ||
        now[0].title !== "Edit a line" ||
        now[0].names.join() !==
          path.posix.join(
            path.relative(
              state.game,
              contentFolder(state.variants, state.game),
            ),
            "data/Map001.json",
          )
      )
        throw new Error(
          `The edit made ${now.length - saved.length} checkpoints, the newest "${now[0].title}" of ${now[0].names.join(", ")}.`,
        );
      const row = await lineRow(page, gate.file, gate.message);
      if (!row.edited || row.translation !== gate.rows.join("\n"))
        throw new Error(`Lines reads ${JSON.stringify(row)}.`);
      // Edited by you lists it, across every file too.
      const project_id = await openProject(page);
      for (const file of [gate.file, null]) {
        const listed = await page.call("project_lines", {
          project_id,
          file,
          query: "",
          untranslated: false,
          edited: true,
          after: null,
        });
        if (listed.rows.map((item) => item.id).join() !== row.id)
          throw new Error(
            `Edited by you lists ${JSON.stringify(listed.rows.map((item) => item.source))}.`,
          );
      }
    },
  ],
  [
    "A save that drops or alters a code the game reads is refused with the code named, on the page and through the API, as is one of a line the editor no longer shows, and writes nothing",
    async ({ page, state }) => {
      const typed = await refusedEdit(
        page,
        state,
        "A message typed without its colour code",
        "",
        async () => {
          const shown = await typeLine(page, gate.message, [
            "\\N[1], do you hold the pass\\C[0]?",
          ]);
          if (
            !shown.includes("This line must keep the codes the game reads.") ||
            !shown.includes("Put back:")
          )
            throw new Error(`The refused save reads ${JSON.stringify(shown)}.`);
          await page.shot(path.join(state.work, "logs", "lines-refused.png"));
          return { operation: null, problem: shown };
        },
      );
      // The draft stays, and Cancel closes it.
      if (!typed.problem.includes("do you hold the pass"))
        throw new Error("The refused save lost what was typed.");
      await clickAt(
        page,
        await inLine(
          page,
          gate.message,
          ".lines-edit-actions button",
          "Cancel",
        ),
      );
      const codes = "This line must keep the codes the game reads.";
      /** @type {[string, string, string, string[]][]} */
      const broken = [
        [
          "A code dropped",
          "\\N[1], the \\C[2]pass, please.",
          codes,
          ["\\C[0]"],
        ],
        [
          "A code altered",
          "\\N[2], the \\C[2]pass\\C[0], please.",
          codes,
          ["\\N[1]"],
        ],
        [
          "A code added",
          "\\N[1], the \\C[2]pass\\C[0], \\V[3] please.",
          "holds a code the game's own text doesn't have: \\V[3]",
          [],
        ],
        ["An empty line", "  ", "A line can't be saved empty.", []],
      ];
      for (const [what, text, reason, missing] of broken) {
        const reply = await refusedEdit(page, state, what, reason, () =>
          saveLine(page, gate.file, gate.message, { text }),
        );
        if (JSON.stringify(reply.missing) !== JSON.stringify(missing))
          throw new Error(`${what} names ${JSON.stringify(reply.missing)}.`);
      }
      await refusedEdit(
        page,
        state,
        "A save of a line that changed since its editor opened",
        "This line changed since you opened it.",
        () =>
          saveLine(page, gate.file, gate.message, {
            text: "\\N[1], the \\C[2]pass\\C[0].",
            loaded: "An earlier text",
          }),
      );
    },
  ],
  [
    "A choice keeps the conditions its plugin reads around its label, a line the game reads by a rule of its own says why it can't be edited, and an edit of a name box changes its name alone",
    async ({ page, state }) => {
      let before = eventCommands(state, "門番");
      await editLine(page, gate.file, gate.show, { text: "Show the pass" });
      await editLine(page, gate.file, gate.back, { text: "Turn back" });
      let after = eventCommands(state, "門番");
      onlyChanged("The choices' edits", before, after, [2]);
      holds(
        "The gatekeeper's choices",
        after[2].parameters[0].join(" | "),
        "if(v[1]>0)Show the pass | Turn backen(s[2])",
      );
      // The editor shows each condition as what stays around the label.
      const { editor } = await saveLine(page, gate.file, gate.show);
      const [label] = editor.parts;
      holds(
        "The choice's editor",
        [label.before, label.text, label.after].join(" | "),
        "if(v[1]>0) | Show the pass | ",
      );
      await refusedEdit(
        page,
        state,
        "A choice with a condition of its own",
        "a choice can't hold one that the game's own text doesn't",
        () =>
          saveLine(page, gate.file, gate.back, { text: "en(s[5])Turn back" }),
      );
      for (const [source, reason] of [
        ["魔法の杖を探しに森へ", "Choice help can't be edited here yet"],
        ["回想部屋へ", "Note labels can't be edited here yet"],
      ]) {
        const reply = await refusedEdit(
          page,
          state,
          `An edit of ${source}`,
          reason,
          () => saveLine(page, gate.file, source, { text: "Edited" }),
        );
        if (!reply.editor.locked.includes(reason))
          throw new Error(`The editor of ${source} is not locked.`);
      }
      before = after;
      await editLine(page, gate.file, gate.message, { name: "Gatekeeper" });
      after = eventCommands(state, "門番");
      onlyChanged("The name box's edit", before, after, [0]);
      holds(
        "The name box's command",
        JSON.stringify(after[0].parameters),
        JSON.stringify([...before[0].parameters.slice(0, 4), "Gatekeeper"]),
      );
    },
  ],
  [
    "A map's name, a database field and a system term are edited where the game reads them; a line break is refused in a text the game shows on one row, and a pasted break of any kind is written as the game's own, none at the end",
    async ({ page, state }) => {
      await editLine(page, gate.file, "はじまりの村", {
        text: "Starting Village",
      });
      holds(
        "The map's name",
        gameJson(state, "Map001.json").displayName,
        "Starting Village",
      );
      await editLine(page, "Actors.json", "ミカ", { text: "Mika" });
      holds("The actor's name", gameJson(state, "Actors.json")[1].name, "Mika");
      await editLine(page, "System.json", "お金を %1", {
        text: "Found %1\\G!",
      });
      holds(
        "The system term",
        gameJson(state, "System.json").terms.messages.obtainGold,
        "Found %1\\G!",
      );
      /** @type {[string, string, string, { text?: string, name?: string }][]} */
      const oneRow = [
        ["A name box", gate.file, gate.message, { name: "Gate\nkeeper" }],
        ["A choice", gate.file, gate.show, { text: "Show\nthe pass" }],
        [
          "A map's name",
          gate.file,
          "はじまりの村",
          { text: "Starting\nVillage" },
        ],
        ["A database name", "Actors.json", "リオ", { text: "Ri\no" }],
        ["A system term", "System.json", "戦う", { text: "Fight\nnow" }],
      ];
      for (const [what, file, source, change] of oneRow)
        await refusedEdit(
          page,
          state,
          `${what} with a line break`,
          "it can't hold a line break",
          () => saveLine(page, file, source, change),
        );
      // Windows' break, a lone carriage return and Unicode's separators.
      await editLine(page, gate.file, gate.chief, {
        text: "First row.\r\nSecond row.\u2028Third row.\u2029Fourth row.\r\n\n",
      });
      holds(
        "The chief's message",
        chiefText(state),
        "First row.\nSecond row.\nThird row.\nFourth row.",
      );
      await editLine(page, "Actors.json", "森の村に住む", {
        text: "A cheerful girl of the forest village.\rShe seeks a staff.\n",
      });
      holds(
        "The actor's profile",
        gameJson(state, "Actors.json")[1].profile,
        "A cheerful girl of the forest village.\nShe seeks a staff.",
      );
    },
  ],
  [
    "Save with nothing changed starts nothing and writes nothing, for each kind of line, edited or not",
    async ({ page, state }) => {
      const before = editedFiles(state);
      const saved = (await checkpoints(page)).length;
      for (const [file, source] of [
        [gate.file, gate.message],
        [gate.file, gate.show],
        [gate.file, gate.chief],
        [gate.file, "わかりました"],
        [gate.file, "はじまりの村"],
        ["Actors.json", "森の村に住む"],
        ["Actors.json", "ミカの幼なじみ"],
        ["System.json", "お金を %1"],
        ["System.json", "戦う"],
        ["CommonEvents.json", "いらっしゃい"],
      ]) {
        const reply = await saveLine(page, file, source);
        if (reply.operation || reply.problem)
          throw new Error(
            `Save of ${source} unchanged answered ${JSON.stringify({ operation: reply.operation, problem: reply.problem })}.`,
          );
      }
      await page.idle();
      const changed = filesChanged(before, editedFiles(state));
      if (changed.length || (await checkpoints(page)).length !== saved)
        throw new Error(
          `Saves with nothing changed wrote ${changed.join(", ") || "a checkpoint"}.`,
        );
    },
  ],
  [
    "A row too wide for its window is wrapped with what follows it while the rows before it stay as typed; more rows than the window holds, and fewer than the game's own text, add and drop no command",
    async ({ page, state }) => {
      const before = eventCommands(state, "村長");
      const long =
        "The staff is said to sleep deep in the forest, past the old well and the three standing stones, where no villager has gone in years.";
      await editLine(page, gate.file, gate.chief, {
        text: `Oh, Mika.\n${long}\nGo.`,
      });
      const rows = chiefText(state).split("\n");
      const { widths } = (await page.call("workspace_snapshot")).guided
        .preferences.values;
      const letters = (value) => value.replace(/\s+/g, "");
      if (
        rows[0] !== "Oh, Mika." ||
        rows.length < 4 ||
        cells(state, rows).some((width) => width > widths.width) ||
        letters(rows.join("")) !== letters(`Oh, Mika.${long}Go.`)
      )
        throw new Error(
          `The message with a row too wide holds ${JSON.stringify(rows)}.`,
        );
      onlyChanged(
        "The wrapped edit",
        before,
        eventCommands(state, "村長"),
        [1],
      );
      const five = "One.\nTwo.\nThree.\nFour.\nFive.";
      await editLine(page, gate.file, gate.chief, { text: five });
      holds("The message of five rows", chiefText(state), five);
      onlyChanged("Five rows", before, eventCommands(state, "村長"), [1]);
      await editLine(page, gate.file, gate.chief, { text: "Welcome, Mika." });
      holds("The message of one row", chiefText(state), "Welcome, Mika.");
      onlyChanged("One row", before, eventCommands(state, "村長"), [1]);
    },
  ],
  [
    "A second edit of a line replaces the first, and Remove my edit puts back what the line held before either",
    async ({ page, state }) => {
      const row = await lineRow(page, gate.file, gate.chief);
      const first = handEdits(state)[row.id];
      holds("The record of the chief's edit", first?.text, "Welcome, Mika.");
      await editLine(page, gate.file, gate.chief, { text: "Mika, at last." });
      const second = handEdits(state)[row.id];
      holds("The record of the second edit", second.text, "Mika, at last.");
      holds("What the line held before its edits", second.prior, first.prior);
      holds("The game", chiefText(state), "Mika, at last.");
      const removed = await saveLine(page, gate.file, gate.chief, {
        remove: true,
      });
      if (removed.ended?.status !== "complete")
        throw new Error(`The edit was not removed: ${removed.problem}`);
      holds("The game without the edit", chiefText(state), first.prior);
      const now = await lineRow(page, gate.file, gate.chief);
      if (
        now.edited ||
        now.translation !== first.prior ||
        handEdits(state)[row.id]
      )
        throw new Error(
          `After Remove my edit Lines reads ${JSON.stringify(now)}.`,
        );
      await refusedEdit(
        page,
        state,
        "Removing an edit the line doesn't have",
        "This line changed since you opened it.",
        () => saveLine(page, gate.file, gate.chief, { remove: true }),
      );
    },
  ],
  [
    "Checkpoints undoes an edit, which leaves the game, the line and its working copy as before it, and undoing that undo brings the edit back; an edit a later edit built on says to undo the later one first",
    async ({ page, state }) => {
      await editLine(page, gate.file, gate.chief, { text: "Welcome back." });
      const first = editedFiles(state);
      await editLine(page, gate.file, "頼んだぞ", { text: "I count on you." });
      const second = editedFiles(state);
      const edit = handEdits(state);
      const project_id = await openProject(page);
      const [later, earlier] = await checkpoints(page);
      if (earlier.blocker?.commit !== later.commit)
        throw new Error("The earlier edit is not held by the later one.");
      const undo = await page.call("project_checkpoint", {
        project_id,
        action: "checkpoint_undo",
        commit: earlier.commit,
      });
      const refused = await until("the undo of the earlier edit to end", () =>
        page
          .call("translation_state", { project_id })
          .then(({ jobs }) =>
            jobs.find(
              (job) =>
                job.id === undo.id &&
                !["ready", "running"].includes(job.status),
            ),
          ),
      );
      await page.idle();
      const first_ =
        "Undo the later \u201cEdit a line\u201d first; it also changed Map001.json.";
      if (
        refused.status !== "failed" ||
        refused.message !== first_ ||
        filesChanged(second, editedFiles(state)).length
      )
        throw new Error(
          `Undoing the earlier edit first was not refused: ${refused.status}, ${refused.message}`,
        );
      await page.click("Project");
      await page.click("Checkpoints");
      await until("Checkpoints to say to undo the later edit first", () =>
        page.evaluate(
          `[...document.querySelectorAll("button")].some((item) =>
            item.textContent === ${JSON.stringify(`Undo this change${first_}`)})`,
        ),
      );
      // The newest checkpoint comes first.
      await page.click(/^More actions for Edit a line,/);
      await page.click(/^Undo this change/);
      await page.waitText("Undone;");
      await page.idle();
      const undone = filesChanged(first, editedFiles(state));
      const row = await lineRow(page, gate.file, "頼んだぞ");
      if (undone.length || row.edited)
        throw new Error(
          `After the undo ${undone.join(", ") || "no file"} differs from before the edit, and its line reads ${JSON.stringify(row)}.`,
        );
      await page.click(/^More actions for Undid \u201cEdit a line\u201d,/);
      await page.click(/^Undo this change/);
      await until("the redo to finish", async () =>
        (await page.text()).includes("Redid \u201cEdit a line\u201d"),
      );
      await page.idle();
      const redone = filesChanged(second, editedFiles(state)).filter(
        (name) => name !== "hand-edits.json",
      );
      const again = await lineRow(page, gate.file, "頼んだぞ");
      if (
        redone.length ||
        !again.edited ||
        again.translation !== "I count on you." ||
        JSON.stringify(handEdits(state)[again.id]) !==
          JSON.stringify(edit[again.id])
      )
        throw new Error(
          `After undoing the undo ${redone.join(", ") || "no file"} differs from the edit, and its line reads ${JSON.stringify(again)}.`,
        );
    },
  ],
  [
    "An edit that keeps Japanese, Sakura (桜), is a finished line: Not translated lists nothing, the next Translate has nothing to send, the whole game's estimate counts no line and the provider hears nothing",
    async ({ page, state }) => {
      await editLine(page, gate.file, "頼んだぞ", { text: sakura });
      const folder = path.join(state.work, "provider");
      const heard = recordedRequests(folder).length;
      const row = await lineRow(page, gate.file, "頼んだぞ");
      const project_id = await openProject(page);
      const left = await page.call("project_lines", {
        project_id,
        file: null,
        query: "",
        untranslated: true,
        after: null,
      });
      if (
        !row.edited ||
        row.reason !== null ||
        row.translation !== sakura ||
        left.rows.length ||
        left.left
      )
        throw new Error(
          `The edit reads ${JSON.stringify(row)}, and Not translated lists ${JSON.stringify(left)}.`,
        );
      await page.click("Translation");
      await page.click(/^3Translate/);
      const said = await translateTask(page, "Maps & events");
      // The row reads the run that wrote earlier replies once it refreshes;
      // that run keeps the edit.
      const finished = /^(\d+) \/ \1$/;
      const status = await until(
        `${gate.file} to read every line translated`,
        async () => {
          const read = await fileStatus(page, gate.file);
          return finished.test(read) && read;
        },
      ).catch(() => fileStatus(page, gate.file));
      const kept = await lineRow(page, gate.file, "頼んだぞ");
      const { tasks } = (await estimateWholeGame(page)).result;
      if (
        said !== "No new translation requests" ||
        !finished.test(status) ||
        kept.translation !== sakura ||
        tasks.some((task) => task.inputTokens || task.outputTokens)
      )
        throw new Error(
          `Translate said ${said}, ${gate.file} reads ${status}, its edit ${JSON.stringify(kept)} and the whole game's estimate ${JSON.stringify(tasks)}.`,
        );
      if (recordedRequests(folder).length !== heard)
        throw new Error(
          `The provider heard ${JSON.stringify(recordedRequests(folder).slice(heard))}.`,
        );
    },
  ],
  [
    "The edits hold through each later write of their lines: an older run's output applied again changes nothing the game reads, Text QA leaves its correction of an edited line out, saying why, and corrects another line of its file, and narrower Line widths wrap an edited message like any other while it stays the user's",
    async ({ page, state }) => {
      const project_id = await openProject(page);
      // What the game reads: each data file without the notes of its own
      // text DazedTL keeps in it, which name the game's locale once a line
      // of System.json was written as an import writes one.
      const game = () =>
        new Map(
          [...gameData(state)].map(([name, bytes]) => [
            name,
            Buffer.from(
              JSON.stringify({ ...JSON.parse(bytes), _original: undefined }),
            ),
          ]),
        );
      const edited = async () =>
        JSON.stringify(
          (await linesOf(page, gate.file)).rows
            .filter((row) => row.edited)
            .map((row) => [row.id, row.translation]),
        );
      const before = game();
      const marked = await edited();
      const record = JSON.stringify(handEdits(state));
      const { runs } = (await page.call("workspace_snapshot")).guided;
      for (const run of runs) {
        const preview = await page.call("guided_preview", {
          project_id,
          action: "export_selected",
          options: { run_id: run.id },
        });
        await page.call("guided_execute", { project_id, token: preview.token });
        await page.idle();
        const changed = filesChanged(before, game());
        if (changed.length || (await edited()) !== marked)
          throw new Error(
            `Applying the output of the run of ${run.files.join(", ")} again changed ${changed.join(", ") || "the lines edited"}.`,
          );
      }
      // Text QA corrects the chief's edited message and another line of
      // its file: the edit stays, with why, and the other line is corrected.
      const passed = eventCommands(state, "門番")[5].parameters[0];
      const corrections = path.join(state.work, "edited-corrections.json");
      fs.writeFileSync(
        corrections,
        JSON.stringify(
          [
            ["Welcome back.", "Welcome home."],
            [passed, "You may pass."],
          ].map(([translation, correction]) => ({
            translation,
            correction,
            category: "meaning",
            summary: "The line says something else.",
          })),
        ),
      );
      await reviewQa({ page, state }, "--corrections", corrections);
      const qaState = await helper(page, state, "qa");
      const kept =
        "You edited \u201cWelcome back.\u201d by hand on Lines, and a line you edited keeps your text.";
      if (
        !qaState.applied ||
        qaState.left_out?.length !== 1 ||
        qaState.left_out[0].reason !== kept ||
        !qaState.next.includes("Leave those lines as they are.")
      )
        throw new Error(
          `Text QA did not leave the edited line's correction out: ${JSON.stringify({ ...qaState, progress: undefined })}`,
        );
      holds(
        "The line Text QA corrected",
        eventCommands(state, "門番")[5].parameters[0],
        "You may pass.",
      );
      holds(
        "The gatekeeper's edited message",
        gateText(state),
        gate.rows.join("\n"),
      );
      holds("The chief's edited message", chiefText(state), "Welcome back.");
      if (
        (await edited()) !== marked ||
        JSON.stringify(handEdits(state)) !== record
      )
        throw new Error("Text QA's apply changed the lines edited by hand.");
      await page.click("Translation");
      await page.click(/^4Check/);
      await page.waitText("1 correction applied \u00b7 1 left out");
      await page.waitText(`Apply left this correction out: ${kept}`);
      await page.shot(path.join(state.work, "logs", "lines-edited-qa.png"));
      // Narrower widths fit the applied text in the background.
      const snapshot = await page.call("workspace_snapshot");
      const { preferences } = snapshot.guided;
      await page.call("guided_save_options", {
        project_id,
        revision: preferences.revision,
        values: {
          ...preferences.values,
          widths: { ...preferences.values.widths, width: 24 },
        },
      });
      const rows = await until("the edited message to wrap at 24", async () => {
        const found = gateText(state).split("\n");
        return (
          found.length > 2 &&
          cells(state, found).every((width) => width <= 24) &&
          found
        );
      });
      await page.idle();
      const letters = (text) => text.replace(/\s+/g, "");
      const row = await lineRow(page, gate.file, gate.message);
      if (
        letters(rows.join("")) !== letters(gate.rows.join("")) ||
        !row.edited ||
        letters(row.translation) !== letters(gate.rows.join("")) ||
        JSON.stringify(handEdits(state)) !== record
      )
        throw new Error(
          `At the narrower widths the edited message reads ${JSON.stringify(rows)}, and its line ${JSON.stringify(row)}.`,
        );
      holds("The chief's edited message", chiefText(state), "Welcome back.");
    },
  ],
];

// The line-fates game's lines edited around its runs, each edit keeping
// Japanese: a line of the scene two maps share, a refused line, a line whose
// reply was not kept and an item.
const runEdits = {
  path: ["Map002.json", "この先は森の小道だ。", "The 小道 lies ahead."],
  refused: ["Map005.json", "この言葉は断られた。", "These 言葉 were refused."],
  tale: ["Map001.json", "杖の話は崩れてしまった。", "The 杖 tale fell apart."],
  potion: ["Items.json", "ポーション", "Potion (ポーション)"],
};
const atProvider =
  "This line is with the provider in a run that hasn't answered yet";

/** Each of the project's runs as a save must leave it. */
const runsNow = async (page) =>
  JSON.stringify(
    (await page.call("workspace_snapshot")).guided.runs.map((run) => [
      run.id,
      run.status,
      run.workerStatus,
      run.process?.submitted,
      run.process?.retryBlocked ?? false,
    ]),
  );

/** Checks Lines reads a line of runEdits as edited by the user, with its
 * text and no reason. */
async function editHolds(page, [file, source, text]) {
  const row = await lineRow(page, file, source);
  if (!row.edited || row.translation !== text || row.reason !== null)
    throw new Error(
      `Lines reads the edited ${source} as ${JSON.stringify(row)}.`,
    );
}

/** Saves the lines of runEdits named, which must end no run, change none
 * and send the provider nothing. */
async function editBesideRuns(page, state, ...names) {
  const runs = await runsNow(page);
  const sent = requestCount(state);
  for (const name of names) {
    const [file, source, text] = runEdits[name];
    await editLine(page, file, source, { text });
    await editHolds(page, runEdits[name]);
  }
  if ((await runsNow(page)) !== runs || requestCount(state) !== sent)
    throw new Error(
      `The edits changed a run or sent a request: ${runs} became ${await runsNow(page)}.`,
    );
}

/** The input tokens the whole game's estimate counts for each task. */
const estimatedInput = async (page) =>
  Object.fromEntries(
    (await estimateWholeGame(page)).result.tasks.map((task) => [
      task.phase,
      task.inputTokens,
    ]),
  );

/** Requires the game's `file`, or its working copy, to hold `text`. */
function fileHolds(state, file, text, { working = false } = {}) {
  const held = working
    ? fs.readFileSync(
        path.join(guidedFolder(state), "translated", file),
        "utf8",
      )
    : JSON.stringify(gameJson(state, file));
  if (
    !JSON.stringify(JSON.parse(held)).includes(
      JSON.stringify(text).slice(1, -1),
    )
  )
    throw new Error(
      `${working ? "The working copy of" : "The game's"} ${file} does not hold ${text}.`,
    );
}

/** Translates the line-fates game's maps and events live while the provider
 * fails one scene and refuses another: the run fails, and can be resumed. */
async function failedLive({ page, state }) {
  // No request ends unsure, which would hold the run's resume back.
  standIn(state, { unsure: [] });
  await liveMaps({ page });
  const run = await lastRun(page);
  if (run.status !== "failed" || run.process?.retryBlocked)
    throw new Error(
      `The run ended ${run.status}${run.process?.retryBlocked ? ", its resume held back" : ""}.`,
    );
}

/** Keeps what the whole game's estimate counts before any line is edited. */
const estimateFirst = async ({ page, state }) => {
  state.estimated = await estimatedInput(page);
};

const linesEditedRuns = [
  [
    "Translate maps and events live while the provider fails one scene and refuses another: the run fails with lines left, and can be resumed",
    async (context) => {
      await failedLive(context);
      await estimateFirst(context);
    },
  ],
  [
    "Edit two lines the failed run left, each keeping Japanese: the saves end no run and send nothing, and the whole game's estimate reads out of date and, made again, counts neither line",
    async ({ page, state }) => {
      await editBesideRuns(page, state, "path", "refused");
      await estimateReads(page, false, "After the edits");
      const now = await estimatedInput(page);
      if (
        !(now.dialogue < state.estimated.dialogue) ||
        now.database !== state.estimated.database
      )
        throw new Error(
          `The whole game's estimate counted ${JSON.stringify(state.estimated)} before the edits and ${JSON.stringify(now)} after them.`,
        );
    },
  ],
  [
    "Resume the failed run once the provider answers the scene: it sends the request it was approved to send, the edited line in it, and what it saves keeps the user's text beside the scene's other line",
    async ({ page, state }) => {
      standIn(state, { fail: [] });
      const project_id = await openProject(page);
      const failed = await lastRun(page);
      // Review resume is offered for a failed run that may retry.
      if (failed.status !== "failed" || failed.process?.retryBlocked)
        throw new Error("The failed run can't be resumed.");
      const before = requestCount(state);
      await page.call("guided_resume", { project_id, run_id: failed.id });
      const ended = await until("the resumed run to end", async () => {
        const now = await lastRun(page);
        return (
          now.status !== "running" && now.workerStatus !== "running" && now
        );
      });
      await page.idle();
      // A run's requests are frozen when it is approved, so the scene goes
      // out whole; a refusal is an answer, which a resume does not ask for
      // again.
      const sent = sentSince(state, before);
      const [file, source] = runEdits.path;
      if (
        ended.status !== "complete" ||
        !sent.includes(source) ||
        sent.includes(runEdits.refused[1])
      )
        throw new Error(
          `The resumed run ended ${ended.status} and sent ${JSON.stringify(sent)}.`,
        );
      await editHolds(page, runEdits.path);
      await editHolds(page, runEdits.refused);
      fileHolds(state, file, runEdits.path[2], { working: true });
      // The scene's other line, and the other map that holds the scene,
      // read the run's translation.
      await leftLines(page, file, null);
      await leftLines(page, "Map003.json", null);
    },
  ],
  [
    "While a Live run of the database waits for the provider, a line it holds can't be edited and a map's line can; once it is stopped, the line of the request it is not sure it sent still can't, and one it never sent can. The saves end no run and send nothing, and the estimate counts the item no more",
    async ({ page, state }) => {
      standIn(state, { stall: true });
      await page.click("Database files");
      await page.click("Live");
      await page.click("Translate");
      await page.click("Start Live translation");
      await until(
        "the provider to hold the run's first request",
        async () => (await lastRun(page)).process?.submitted >= 1,
      );
      const [items, potion, text] = runEdits.potion;
      await refusedEdit(
        page,
        state,
        "An edit of a working run's line",
        atProvider,
        () => saveLine(page, items, potion, { text }),
      );
      await editBesideRuns(page, state, "tale");
      await page.click("Translation");
      await page.click(/^3Translate/);
      await page.click("Stop translation");
      await until("the run to stop", async () => {
        const run = await lastRun(page);
        return run.status === "stopped" && run.workerStatus !== "running";
      });
      standIn(state, { stall: false });
      // The request the provider held is the first actor's names.
      const unsure = (await linesOf(page, "Actors.json")).rows.find(
        (row) => row.reason === leftReasons.unsure,
      );
      if (!unsure) throw new Error("No line of Actors.json reads not sure.");
      await refusedEdit(
        page,
        state,
        "An edit of a line not sure sent",
        atProvider,
        () => saveLine(page, "Actors.json", unsure.source, { text: "Mika" }),
      );
      const before = await estimatedInput(page);
      await editBesideRuns(page, state, "potion");
      const after = await estimatedInput(page);
      if (
        !(after.database < before.database) ||
        after.dialogue !== before.dialogue
      )
        throw new Error(
          `The whole game's estimate counted ${JSON.stringify(before)} before the item's edit and ${JSON.stringify(after)} after it.`,
        );
    },
  ],
  [
    "The model answers again: the next Translate of maps and events sends exactly the lines Lines says were left, no edited line among them, and Apply writes the game with each edit as the user typed it",
    async ({ page, state }) => {
      standIn(state, { decline: [], reply: {} });
      const left = [];
      for (const file of fateMaps)
        for (const row of (await linesOf(page, file)).rows)
          if (row.reason !== null) left.push(row.source);
      const before = requestCount(state);
      await page.click("Translation");
      await page.click(/^3Translate/);
      await translateTask(page, "Maps & events");
      const sent = sentSince(state, before);
      const sorted = (lines) => JSON.stringify(lines.toSorted());
      const edited = ["path", "refused", "tale"].map((name) => runEdits[name]);
      if (
        !left.length ||
        sorted(sent) !== sorted(left) ||
        edited.some(([, source]) => sent.includes(source))
      )
        throw new Error(
          `Lines said ${JSON.stringify(left)} were left, and Translate sent ${JSON.stringify(sent)}.`,
        );
      console.log(`\n  ${sent.length} lines left and sent, no edited line`);
      await applyTask(page, "Maps & events");
      for (const edit of edited) {
        await editHolds(page, edit);
        fileHolds(state, edit[0], edit[2]);
      }
      for (const file of fateMaps) await leftLines(page, file, null);
      // The stopped run of the database is as it stopped, and its item
      // the user's.
      if ((await lastRun(page)).status === "stopped")
        throw new Error("The newest run is the stopped one.");
      const { runs } = (await page.call("workspace_snapshot")).guided;
      if (!runs.some((run) => run.status === "stopped"))
        throw new Error("The stopped run is no longer stopped.");
      await editHolds(page, runEdits.potion);
      holds(
        "The game's potion",
        gameJson(state, "Items.json")[1].name,
        runEdits.potion[2],
      );
    },
  ],
];

/** Imports the translation file holding the project's lines exported now,
 * each line of `given` ([file, source, translation]) translated, as the
 * Project page's Import does: the import's summary, or its refusal. */
async function importLines(page, state, given) {
  const project_id = await openProject(page);
  const file = path.join(state.work, "import.json");
  await page.call("project_translation_export", { project_id, path: file });
  const document = JSON.parse(fs.readFileSync(file, "utf8"));
  for (const [group, source, translation] of given) {
    const line = document.lines.find(
      (item) => item.group === group && item.source === source,
    );
    if (!line) throw new Error(`The export holds no ${source} in ${group}.`);
    line.translation = translation;
  }
  fs.writeFileSync(file, JSON.stringify(document));
  const { sha256 } = await page.call("project_translation_preview", {
    project_id,
    path: file,
  });
  try {
    return await page.call("project_translation_import", {
      project_id,
      path: file,
      sha256,
    });
  } catch (error) {
    return { problem: String(error.message) };
  }
}

// A database line the held Batch asks for, and a map's line it doesn't.
const heldItem = ["Items.json", "ポーション", "Potion (imported)"];
const mapLine = ["Map001.json", "はい", "Yes (imported)"];

const importBatch = [
  [
    "While the provider holds the Batch, and again once DazedTL is closed and opened with it not collected, an import of a line in a file the Batch writes is refused and changes nothing, and one of a map's line goes in",
    async ({ page, state, restart }) => {
      // While the Batch's worker waits, DazedTL refuses any change to the
      // game; once it is closed and opened, the file's run refuses it.
      const refused = async (reason) => {
        const before = editedFiles(state);
        const result = await importLines(page, state, [heldItem, mapLine]);
        if (!result.problem?.includes(reason))
          throw new Error(
            `An import beside the held Batch was not refused: ${JSON.stringify(result)}.`,
          );
        const changed = filesChanged(before, editedFiles(state));
        if (changed.length)
          throw new Error(`The refused import changed ${changed.join(", ")}.`);
      };
      await refused("project_translation_import: ");
      page = await restart(() => {});
      await refused("Items.json is with the provider");
      const result = await importLines(page, state, [mapLine]);
      if (result.problem || result.added !== 1)
        throw new Error(`The map's import read ${JSON.stringify(result)}.`);
    },
  ],
  [
    "The provider answers: the collected Batch translates every line it held, and the imported map line holds",
    async ({ page, state }) => {
      standIn(state, { hold: false });
      await until(
        "the Batch to end",
        async () => {
          const run = await lastRun(page);
          return run.status !== "running" && run.process?.resultsCollected;
        },
        5 * 60_000,
      );
      await page.idle();
      await leftLines(page, "Items.json", null);
      const item = await lineRow(page, heldItem[0], heldItem[1]);
      if (item.translation === heldItem[2])
        throw new Error("The Batch's item reads the refused import.");
      const line = await lineRow(page, mapLine[0], mapLine[1]);
      if (line.translation !== mapLine[2])
        throw new Error(`The imported map line reads ${line.translation}.`);
    },
  ],
];

/** The stand-in's record of each create sent to `route`: Mistral's Batch
 * jobs at /batch/jobs, OpenAI's Batches at /batches. */
const creates = (state, route) =>
  recordedRequests(path.join(state.work, "provider")).filter(
    (item) => item.method === "POST" && item.route === route,
  );

/** Requires every Batch the stand-in was asked for to be a Mistral job,
 * each line of its file naming only a custom ID and a body, as Mistral's
 * lines do, and the job its one model; returns how many it created. One it
 * refused for billing (refuseBatches) counts as none. */
function mistralJobs(state) {
  const jobs = creates(state, "/batch/jobs").filter(
    (item) => item.status !== 402,
  );
  if (creates(state, "/batches").length)
    throw new Error("An OpenAI Batch was sent on the Mistral connection.");
  for (const { status, body } of jobs) {
    if (status !== 200)
      throw new Error(`The stand-in refused a job (HTTP ${status}).`);
    const file = path.join(
      state.work,
      "provider/batches",
      `${body.input_files[0]}.jsonl`,
    );
    const lines = fs
      .readFileSync(file, "utf8")
      .split("\n")
      .filter(Boolean)
      .map((line) => JSON.parse(line));
    const wrong = lines.find(
      (line) => Object.keys(line).join() !== "custom_id,body",
    );
    if (wrong || body.model !== model || body.timeout_hours !== 24)
      throw new Error(
        `The job read ${JSON.stringify({ ...body, line: wrong && Object.keys(wrong) })}.`,
      );
  }
  return jobs.length;
}

const mistralBatch = [
  [
    "Connect the Mistral preset, which reaches the stand-in",
    ({ page }) => connect(page, "", "mistral"),
  ],
  batch[1],
  [
    "The stand-in holds the database's Batch as a Mistral job",
    ({ state }) => {
      if (mistralJobs(state) !== 1)
        throw new Error("The database's Batch sent no single Mistral job.");
    },
  ],
  [
    "The provider answers: the collected Batch's database is applied",
    async ({ page, state }) => {
      standIn(state, { hold: false });
      const run = await until(
        "the Batch to end",
        async () => {
          const now = await lastRun(page);
          return (
            now.status !== "running" && now.process?.resultsCollected && now
          );
        },
        5 * 60_000,
      );
      if (run.status !== "complete")
        throw new Error(`The Batch's run ended ${run.status}.`);
      await page.idle();
      await applyTask(page, "Database files");
      await leftLines(page, "Items.json", null);
    },
  ],
  [
    "Mistral refuses a Batch of maps and events at Submit, as on an account without billing: the run stops with Mistral's reason, having created nothing",
    async ({ page, state }) => {
      standIn(state, { refuseBatches: 402 });
      const before = creates(state, "/batch/jobs").length;
      await page.click("Maps & events");
      await page.click("Batch");
      await page.click("Translate");
      // Its names and labels translate Live first.
      await page.click("Translate names (Live)");
      await until(
        "an enabled Submit Batch control",
        async () => (await page.locate("Submit Batch")) && true,
        5 * 60_000,
      );
      await page.click("Submit Batch");
      await page.waitText("Batches need billing turned on for this account.");
      const run = await lastRun(page);
      const sent = creates(state, "/batch/jobs").slice(before);
      if (
        run.status !== "failed" ||
        run.process?.uncertain ||
        sent.map((item) => item.status).join() !== "402"
      )
        throw new Error(
          `The refused run reads ${run.status}, ${run.process?.uncertain} unsure, after jobs ${JSON.stringify(sent.map((item) => item.status))}.`,
        );
      standIn(state, { refuseBatches: 0 });
    },
  ],
  [
    "A copy of the game opened Assistant-led starts on API Batch, which its Options recommend",
    async ({ page, state }) => {
      state.game = path.join(path.dirname(state.game), "コピー");
      await makeGame(state.variants, state.game);
      await openFolder(page, state, state.game, "Assistant-led");
      const { project } = (await page.call("workspace_snapshot")).application;
      const { options } = await page.call("translation_state", {
        project_id: project.id,
      });
      const text = await page.text();
      if (
        options.mode !== "batch" ||
        !/API Batch\s*Recommended\s*Your API key translates in one provider job/.test(
          text,
        )
      )
        throw new Error(
          `The copy starts on ${options.mode}, and its Options read: ${text}`,
        );
      await page.call("translation_prepare", { project_id: project.id });
    },
  ],
  [
    "The assistant sets up the game",
    ({ page, state }) => assistant(page, state, "setup"),
  ],
  [
    "The assistant organizes all the text into an API Batch estimate",
    ({ page, state }) => assistant(page, state, "organize", "--complete"),
  ],
  [
    "Approve the estimate on Progress: its Batch runs as a Mistral job and completes",
    async ({ page, state }) => {
      await openProgress(page);
      await page.click("Approve and submit Batch");
      const run = await until(
        "the Assistant-led run to complete",
        async () => {
          const job = await batchRun(page);
          if (["failed", "uncertain", "stopped"].includes(job?.status))
            throw new Error(`Run ${job.id}: ${job.status}, ${job.message}`);
          return job?.status === "complete" && job;
        },
        5 * 60_000,
      );
      if (mistralJobs(state) < 2)
        throw new Error("The Assistant-led Batch sent no Mistral job.");
      console.log(`\n  Run ${run.id}: ${run.batches.length} Mistral jobs`);
    },
  ],
];

// The scene the provider fails in failedLive, whose two maps each send it.
const failedScene = ["この先は森の小道だ。", "森でも提供元の失敗が起きた。"];

const linesResumed = [
  [
    "Translate maps and events live while the provider fails one scene: the run fails, the map that paid for something first saved in part",
    failedLive,
  ],
  [
    "Translate the database live, whose start takes the partly saved map as its working copy",
    async ({ page }) => {
      await page.click("Database files");
      await page.click("Live");
      await page.click("Translate");
      await page.click("Start Live translation");
      const run = await until("the database's run to end", async () => {
        const now = await lastRun(page);
        return (
          now.files?.includes("Actors.json") &&
          now.status !== "running" &&
          now.workerStatus !== "running" &&
          now
        );
      });
      if (run.status !== "complete")
        throw new Error(`The database's run ended ${run.status}.`);
    },
  ],
  [
    "Resume the failed run once the provider answers the scene: Lines reads the scene's maps translated, and the next Translate of maps and events sends none of their lines",
    async ({ page, state }) => {
      standIn(state, { fail: [] });
      const project_id = await openProject(page);
      const { runs } = (await page.call("workspace_snapshot")).guided;
      const failed = runs.find((run) => run.status === "failed");
      if (!failed || failed.process?.retryBlocked)
        throw new Error("The failed run can't be resumed.");
      await page.call("guided_resume", { project_id, run_id: failed.id });
      const ended = await until("the resumed run to end", async () => {
        const now = (await page.call("workspace_snapshot")).guided.runs.find(
          (run) => run.id === failed.id,
        );
        return (
          now.status !== "running" && now.workerStatus !== "running" && now
        );
      });
      await page.idle();
      if (ended.status !== "complete")
        throw new Error(`The resumed run ended ${ended.status}.`);
      for (const file of ["Map002.json", "Map003.json"])
        await leftLines(page, file, null);
      // The other maps' lines are left for the next Translate to finish.
      standIn(state, { decline: [], reply: {} });
      const before = requestCount(state);
      await page.click("Translation");
      await page.click(/^3Translate/);
      await translateTask(page, "Maps & events");
      const again = sentSince(state, before).filter((line) =>
        failedScene.includes(line),
      );
      if (again.length)
        throw new Error(
          `The next Translate sent the resumed run's ${JSON.stringify(again)} again.`,
        );
    },
  ],
];

// A failed run whose connection was removed in Settings and added again:
// the new connection is another one, so its Resume could only fail.
const removedNotice = "The connection this run used was removed from Settings";
const resumeRemoved = [
  [
    "Translate the database live while the provider rejects every request: the run fails, and its Resume dialog says it keeps the run's saved model, not the one selected now",
    async ({ page, state }) => {
      standIn(state, { fail: [""], failStatus: 400, unsure: [] });
      await page.click("3Translate");
      await translateTask(page, "Database files", { failed: true });
      await page.idle();
      const run = await lastRun(page);
      if (run.status !== "failed" || run.resumeUnavailable)
        throw new Error(`The run ended ${run.status}: ${run.message}`);
      await page.click("Review resume");
      await page.waitText("Resume the saved run?");
      const dialog = (await page.text()).split("Resume the saved run?")[1];
      if (!dialog.includes("not the ones selected now"))
        throw new Error(`The Resume dialog reads ${JSON.stringify(dialog)}.`);
      await page.click("Cancel");
    },
  ],
  [
    "Remove the connection the run used in Settings and add the same provider and key again",
    async ({ page, state }) => {
      await page.click("Settings");
      await page.click("Remove…");
      await page.waitText("Remove it anyway");
      await page.click("Remove it anyway");
      await page.click("Remove connection");
      await page.waitText("Connect your API");
      await connect(page, state.provider.url);
    },
  ],
  [
    "The failed run says its connection was removed and to press Translate, and offers Resume nowhere: not on its task, Lines or the Runs list, nor through the helper",
    async ({ page }) => {
      const project_id = await openProject(page);
      const run = await lastRun(page);
      if (!run.resumeUnavailable || !run.message.includes(removedNotice))
        throw new Error(`The failed run reads ${JSON.stringify(run.message)}.`);
      await page.click("Translation");
      await page.click(/^3Translate/);
      await page.click("Database files");
      await page.waitText(removedNotice);
      const views = { task: await page.text() };
      await page.click("Lines");
      await page.idle();
      views.Lines = await page.text();
      await page.click("Project");
      await page.click("Checkpoints");
      await page.click("Runs");
      await page.waitText(removedNotice);
      views.Runs = await page.text();
      for (const [where, text] of Object.entries(views))
        if (text.includes("Review resume"))
          throw new Error(`${where} still offers Review resume.`);
      const refused = await page
        .call("guided_resume", { project_id, run_id: run.id })
        .then(
          () => "",
          (error) => String(error.message || error),
        );
      if (!refused.includes(removedNotice))
        throw new Error(`Resume answered ${JSON.stringify(refused)}.`);
    },
  ],
  [
    "Translate then sends the database with the connection added again and finishes it",
    async ({ page, state }) => {
      standIn(state, { fail: [] });
      await page.click("Translation");
      await page.click(/^3Translate/);
      await translateTask(page, "Database files");
      const run = await lastRun(page);
      if (run.status !== "complete")
        throw new Error(`The new run ended ${run.status}: ${run.message}`);
    },
  ],
];

// A failed run saves what it paid for of the scene's maps even where the
// user's hand edit was in the copy it started from.
const linesEditedFailed = [
  [
    "Edit the scene's first line in both of its maps by hand before any run",
    async ({ page }) => {
      for (const file of ["Map002.json", "Map003.json"])
        await editLine(page, file, failedScene[0], {
          text: "The forest path lies ahead.",
        });
    },
  ],
  [
    "Translate maps and events live while the provider fails the scene: the map that paid for something first reads it translated, and only the scene's other line and the other map's name are left",
    async (context) => {
      await failedLive(context);
      const left = {};
      for (const file of ["Map002.json", "Map003.json"])
        left[file] = (await linesOf(context.page, file)).rows
          .filter((row) => row.reason !== null)
          .map((row) => row.source);
      const saved = Object.values(left).filter(
        (rows) => rows.length === 1 && rows[0] === failedScene[1],
      );
      if (saved.length !== 1)
        throw new Error(
          `Lines leaves ${JSON.stringify(left)}: no one map kept what the failed run paid for.`,
        );
    },
  ],
];

// An import into a file a failed run already translated, then the run
// resumed: what the run collects keeps the imported line.
const linesResumedImport = [
  [
    "Translate maps and events live while the provider fails one scene: the run fails, Map001 translated",
    failedLive,
  ],
  [
    "Import a translation of a Map001 line the failed run translated: it goes in",
    async ({ page, state }) => {
      const result = await importLines(page, state, [mapLine]);
      if (result.problem)
        throw new Error(`The import did not go in: ${JSON.stringify(result)}.`);
      const row = (await linesOf(page, mapLine[0])).rows.find(
        (item) => item.source === mapLine[1],
      );
      if (row?.translation !== mapLine[2])
        throw new Error(`Lines reads ${mapLine[1]} as ${row?.translation}.`);
    },
  ],
  [
    "Once the provider answers the scene, the failed run, which would write its Map001 over the import, can't be resumed, and the next Translate of maps and events finishes the scene, sends no line of Map001 it had translated and keeps the import",
    async ({ page, state }) => {
      standIn(state, { fail: [], decline: [], reply: {} });
      const project_id = await openProject(page);
      const failed = (await page.call("workspace_snapshot")).guided.runs.find(
        (run) => run.files?.includes(mapLine[0]),
      );
      if (failed.status !== "canceled")
        throw new Error(
          `The failed run reads ${failed.status}, not set aside.`,
        );
      const resumed = await page
        .call("guided_resume", { project_id, run_id: failed.id })
        .then(
          () => null,
          (error) => String(error.message),
        );
      if (!resumed?.includes("Your translations"))
        throw new Error(`The set-aside run's Resume answered ${resumed}.`);
      const translated = (await linesOf(page, mapLine[0])).rows.filter(
        (row) => row.translation !== null,
      );
      const before = requestCount(state);
      await page.click("Translation");
      await page.click(/^3Translate/);
      await translateTask(page, "Maps & events");
      const sent = sentSince(state, before);
      if (!failedScene.every((line) => sent.includes(line)))
        throw new Error(`The next Translate sent ${JSON.stringify(sent)}.`);
      const map = (await linesOf(page, mapLine[0])).rows;
      const again = translated.filter((row) => sent.includes(row.source));
      if (again.length)
        throw new Error(
          `The next Translate sent Map001's ${JSON.stringify(again.map((row) => row.source))} again.`,
        );
      const row = map.find((item) => item.source === mapLine[1]);
      if (row?.translation !== mapLine[2])
        throw new Error(
          `After the next Translate, Lines reads ${mapLine[1]} as ${row?.translation}, not the import.`,
        );
    },
  ],
];

/** The game text of each line the Batches submitted so far asked for. */
function batchedLines(state) {
  const store = path.join(state.work, "provider/batches");
  return fs
    .readdirSync(store)
    .filter((name) => name.endsWith(".jsonl"))
    .flatMap((name) =>
      fs.readFileSync(path.join(store, name), "utf8").split("\n"),
    )
    .filter(Boolean)
    .map((line) => JSON.parse(line).body)
    .flatMap((body) => (body ? Object.values(sourceLines(body) ?? {}) : []))
    .map(String);
}

// The default game's items edited around a Batch of its database, and the
// skill the Batch holds meanwhile.
const batchEdits = {
  potion: ["Items.json", "ポーション", "Potion (ポーション)"],
  heals: ["Items.json", "HPを50回復する。", "Restores 50 HP (体力)."],
  again: ["Items.json", "ポーション", "Healing potion (回復薬)"],
};
const heldSkill = ["Skills.json", "ファイア"];

const linesEditedBatch = [
  [
    "Edit an item before any run, keeping Japanese, and bring a Batch of the database to its cost review; an edit of the item's description then goes through and sends nothing, the review stays, and Submit Batch is refused, saying the files changed",
    async ({ page, state }) => {
      const [file, potion, text] = batchEdits.potion;
      await editLine(page, file, potion, { text });
      await page.click("3Translate");
      if ((await reviewBatch(page, "Database files")) !== "ready")
        throw new Error("The database Batch has no review.");
      const waiting = await lastRun(page);
      const sent = requestCount(state);
      const [, heals, healsText] = batchEdits.heals;
      await editLine(page, file, heals, { text: healsText });
      const now = await lastRun(page);
      if (
        now.id !== waiting.id ||
        now.status !== "waiting" ||
        requestCount(state) !== sent ||
        !(await page.locate("Submit Batch"))
      )
        throw new Error(
          `The edit ended the review, ${now.status}, or sent a request.`,
        );
      await page.click("Submit Batch");
      await page.waitText(
        "The files or settings changed after preparation. Click Translate for a fresh estimate.",
      );
      await page.shot(path.join(state.work, "logs", "lines-edited-stale.png"));
      if (requestCount(state) !== sent || batchedLines(state).length)
        throw new Error("The refused Submit Batch sent a request.");
    },
  ],
  [
    "A fresh estimate, submitted, asks for neither edited line; while the provider holds the Batch, a line in it can't be edited and the item can be edited again, and the same holds after DazedTL is closed and opened with the Batch not collected",
    async ({ page, state, restart }) => {
      standIn(state, { hold: true });
      await page.click("Try again");
      if ((await batchReview(page)) !== "ready")
        throw new Error("The fresh estimate has no review.");
      await page.click("Submit Batch");
      await page.waitText("Files fill in when");
      const asked = batchedLines(state);
      const edited = [batchEdits.potion[1], batchEdits.heals[1]];
      if (
        !asked.includes(heldSkill[1]) ||
        edited.some((line) => asked.includes(line))
      )
        throw new Error(
          `The Batch asked for ${JSON.stringify(asked.slice(0, 12))}…, an edited line among them or no ${heldSkill[1]}.`,
        );
      const held = () =>
        refusedEdit(
          page,
          state,
          "An edit of a line a Batch holds",
          atProvider,
          () => saveLine(page, ...heldSkill, { text: "Fire" }),
        );
      await held();
      const [file, potion, text] = batchEdits.again;
      await editLine(page, file, potion, { text });
      page = await restart(() => {});
      await held();
      const row = await lineRow(page, file, potion);
      if (!row.edited || row.translation !== text)
        throw new Error(`Lines reads the item as ${JSON.stringify(row)}.`);
    },
  ],
  [
    "The provider answers: the collected Batch keeps both edits beside its translations, and Apply writes the game with them",
    async ({ page, state }) => {
      standIn(state, { hold: false });
      await until(
        "the Batch to end",
        async () => {
          const run = await lastRun(page);
          return run.status !== "running" && run.process?.resultsCollected;
        },
        5 * 60_000,
      );
      await page.idle();
      const edits = [batchEdits.again, batchEdits.heals];
      const rows = (await linesOf(page, "Items.json")).rows;
      for (const [, source, text] of edits) {
        const row = rows.find((item) => item.source === source);
        if (!row?.edited || row.translation !== text || row.reason !== null)
          throw new Error(
            `After the Batch, Lines reads ${source} as ${JSON.stringify(row)}.`,
          );
        fileHolds(state, "Items.json", text, { working: true });
      }
      const skill = await lineRow(page, ...heldSkill);
      if (skill.translation === null || skill.edited)
        throw new Error(`The Batch left ${JSON.stringify(skill)}.`);
      await page.click("Translation");
      await page.click(/^3Translate/);
      await page.click("Database files");
      await applyTask(page, "Database files");
      const item = gameJson(state, "Items.json")[1];
      holds("The game's item", item.name, batchEdits.again[2]);
      holds("The game's description", item.description, batchEdits.heals[2]);
      holds(
        "The game's skill",
        gameJson(state, "Skills.json")[1].name,
        skill.translation,
      );
    },
  ],
];

// The default game's lines edited once an earlier version's estimate is
// read, each keeping Japanese: an item it quoted, and the chief's farewell,
// which a cost review of the database never quotes.
const estimateEdits = {
  potion: batchEdits.potion,
  farewell: ["Map001.json", "頼んだぞ。", "I'm counting on you (頼んだぞ)."],
};

/** What the database Batch's cost review quotes, once `reached`
 * (batchReview). */
async function reviewQuote(page, reached) {
  if (reached !== "ready") throw new Error("The database Batch has no review.");
  return (await lastRun(page)).estimate;
}

const linesEditedEstimates = [
  [
    "The update alone leaves the whole game's estimate current, and a cost review of the database in this version quotes the requests and the input it counted",
    async ({ page, state }) => {
      await estimateReads(page, true, "After the update");
      const counted = (await wholeEstimate(page)).result.tasks.find(
        (task) => task.phase === "database",
      );
      await page.click("Translation");
      await page.click(/^3Translate/);
      state.review = await reviewQuote(
        page,
        await reviewBatch(page, "Database files"),
      );
      if (
        state.review.requests !== counted.requests ||
        state.review.input_tokens !== counted.inputTokens
      )
        throw new Error(
          `The estimate counted ${counted.requests} requests of ${counted.inputTokens} tokens, and the review quotes ${state.review.requests} of ${state.review.input_tokens}.`,
        );
    },
  ],
  [
    "Edit an item both quoted, keeping Japanese: the estimate reads out of date and Submit Batch is refused, saying the files changed, with nothing sent; a fresh review leaves the item out",
    async ({ page, state }) => {
      const sent = requestCount(state);
      const [file, potion, text] = estimateEdits.potion;
      await editLine(page, file, potion, { text });
      await estimateReads(page, false, "After the item's edit");
      await page.click("Submit Batch");
      await page.waitText(
        "The files or settings changed after preparation. Click Translate for a fresh estimate.",
      );
      if (requestCount(state) !== sent || batchedLines(state).length)
        throw new Error("The refused Submit Batch sent a request.");
      await page.click("Try again");
      const review = await reviewQuote(page, await batchReview(page));
      if (!(review.input_tokens < state.review.input_tokens))
        throw new Error(
          `The review quoted ${state.review.input_tokens} tokens before the edit and ${review.input_tokens} after it.`,
        );
      state.review = review;
    },
  ],
  [
    "With that review waiting, edit a map's line, which it never quoted, keeping Japanese: the review stays, and its Batch, submitted, holds the requests it quoted, neither edited line among them",
    async ({ page, state }) => {
      const waiting = await lastRun(page);
      const sent = requestCount(state);
      const [file, farewell, text] = estimateEdits.farewell;
      await editLine(page, file, farewell, { text });
      const now = await lastRun(page);
      if (
        now.id !== waiting.id ||
        now.status !== "waiting" ||
        requestCount(state) !== sent
      )
        throw new Error(
          `The edit ended the review, ${now.status}, or sent a request.`,
        );
      standIn(state, { hold: true });
      await page.click("Submit Batch");
      await page.waitText("Files fill in when");
      const asked = batchedLines(state);
      const { submitted } = (await lastRun(page)).process;
      const edited = [estimateEdits.potion[1], farewell];
      if (
        submitted !== state.review.requests ||
        !asked.includes(heldSkill[1]) ||
        edited.some((line) => asked.includes(line))
      )
        throw new Error(
          `The review quoted ${state.review.requests} requests, and its Batch holds ${submitted}: ${JSON.stringify(asked)}.`,
        );
    },
  ],
];

// The two actors' profiles edited before version 1.1, which rewords the
// first and leaves the second as it was.
const profileEdits = {
  reworded: [
    "Actors.json",
    "森の村に住む元気な女の子。\n魔法の杖を探している。",
    "A lively girl of the forest village.\nShe seeks the 杖.",
  ],
  same: ["Actors.json", "ミカの幼なじみ。", "Mika's oldest friend (幼なじみ)."],
};
const droppedEdit =
  "The game's text changed, so your edit “A lively girl of the forest village. She seeks the 杖.” was dropped. Translate sends this line.";

const linesEditedUpdate = [
  [
    "Edit both actors' profiles on Lines, each keeping Japanese",
    async ({ page, state }) => {
      for (const edit of Object.values(profileEdits)) {
        await editLine(page, edit[0], edit[1], { text: edit[2] });
        await editHolds(page, edit);
        fileHolds(state, edit[0], edit[2]);
      }
    },
  ],
  ...updateGame(),
  [
    "Apply the update and reload the file: the reworded profile's edit is dropped, which its line says, and the other profile keeps its edit",
    async ({ page, state }) => {
      await page.click(`Apply update to ${release.version}`);
      await page.waitText("Translate the new text", 5 * 60_000);
      await page.idle();
      const [, first, second] = gameJson(state, "Actors.json");
      holds("The first actor's profile", first.profile, release.profile);
      holds("The second actor's profile", second.profile, profileEdits.same[2]);
      await page.click("Open Database files");
      await page.click("Reload from game…");
      await page.click("Reload files");
      await page.waitText("reloaded from the game");
      await page.idle();
      const row = await lineRow(page, "Actors.json", release.profile);
      if (row.edited || row.translation !== null || row.reason !== droppedEdit)
        throw new Error(
          `Lines reads the reworded profile as ${JSON.stringify(row)}.`,
        );
      await editHolds(page, profileEdits.same);
      await openLinesFile(page, "Actors.json");
      await page.waitText(droppedEdit);
      await page.shot(
        path.join(state.work, "logs", "lines-edited-dropped.png"),
      );
    },
  ],
  [
    "Translate what the update brought: the reworded profile is sent and the edited one is not, and Apply leaves the edit in the game",
    async ({ page, state }) => {
      const before = requestCount(state);
      await page.click("Translation");
      await page.click(/^3Translate/);
      await translateTask(page, "Database files");
      const sent = sentSince(state, before);
      if (
        !sent.includes(release.profile) ||
        sent.includes(profileEdits.same[1])
      )
        throw new Error(`Translate sent ${JSON.stringify(sent)}.`);
      await applyTask(page, "Database files", () =>
        translated(gameJson(state, "Actors.json")[1].profile),
      );
      holds(
        "The second actor's profile",
        gameJson(state, "Actors.json")[2].profile,
        profileEdits.same[2],
      );
      await editHolds(page, profileEdits.same);
      const row = await lineRow(page, "Actors.json", release.profile);
      if (row.edited || row.reason !== null || row.translation === null)
        throw new Error(
          `Lines reads the translated profile as ${JSON.stringify(row)}.`,
        );
    },
  ],
];

// The VX Ace game's one message, edited to two rows and then to one, each
// keeping Japanese.
const aceEdits = {
  file: "Map001.json",
  message: "いい天気ですね。",
  rows: "Nice weather,\nisn't it? (天気)",
  row: "Fine 天気 today.",
};
const aceMessage = (state) =>
  gameJson(state, aceEdits.file).events[0].pages[0].list[1].parameters[0];

const linesEditedAce = [
  [
    "Edit the message of a VX Ace game on Lines, typing a line break: its converted file and its packed data hold the rows as typed, as one checkpoint, and undoing it restores every byte",
    async ({ page, state }) => {
      const before = editedFiles(state);
      const saved = await checkpoints(page);
      const { file, message, rows } = aceEdits;
      await editLine(page, file, message, { text: rows });
      holds("The game's converted message", aceMessage(state), rows);
      const packed = gameData(state).get("Data/Map001.rvdata2");
      if (!packed.includes(Buffer.from(rows)))
        throw new Error("The game's packed map does not hold the edit.");
      const changed = filesChanged(before, editedFiles(state));
      const wanted = [
        "Data/Map001.rvdata2",
        "ace_json/Map001.json",
        "hand-edits.json",
        "translated/Map001.json",
      ];
      const now = await checkpoints(page);
      if (
        changed.length !== wanted.length ||
        wanted.some((name) => !changed.includes(name)) ||
        now.length !== saved.length + 1 ||
        now[0].title !== "Edit a line"
      )
        throw new Error(
          `The edit wrote ${changed.join(", ")} in ${now.length - saved.length} checkpoints, the newest "${now[0].title}".`,
        );
      const row = await lineRow(page, file, message);
      if (!row.edited || row.translation !== rows)
        throw new Error(`Lines reads ${JSON.stringify(row)}.`);
      await page.click("Project");
      await page.click("Checkpoints");
      await page.click(/^More actions for Edit a line,/);
      await page.click(/^Undo this change/);
      await page.waitText("Undone;");
      await page.idle();
      const undone = filesChanged(before, editedFiles(state));
      const back = await lineRow(page, file, message);
      if (undone.length || back.edited)
        throw new Error(
          `After the undo ${undone.join(", ") || "no file"} differs from before the edit, and its line reads ${JSON.stringify(back)}.`,
        );
    },
  ],
  [
    "Text QA's only correction is of a line edited by hand: its apply ends well and writes nothing, and the Check stage says the correction was left out and why",
    async ({ page, state }) => {
      const { file, message, row } = aceEdits;
      await editLine(page, file, message, { text: row });
      const before = editedFiles(state);
      const corrections = path.join(state.work, "edited-corrections.json");
      fs.writeFileSync(
        corrections,
        JSON.stringify([
          {
            translation: row,
            correction: "The weather is fine today.",
            category: "meaning",
            summary: "The line says something else.",
          },
        ]),
      );
      await reviewQa({ page, state }, "--corrections", corrections);
      const qaState = await helper(page, state, "qa");
      const kept = `You edited “${row}” by hand on Lines, and a line you edited keeps your text.`;
      const changed = filesChanged(before, editedFiles(state));
      if (
        !qaState.applied ||
        qaState.left_out?.length !== 1 ||
        qaState.left_out[0].reason !== kept ||
        changed.length
      )
        throw new Error(
          `Text QA changed ${changed.join(", ") || "no file"} and reads ${JSON.stringify({ ...qaState, progress: undefined })}`,
        );
      holds("The game's converted message", aceMessage(state), row);
      await page.click("Translation");
      await page.click("CheckCompleted");
      await page.waitText("No corrections applied · 1 left out");
      await page.waitText(`Apply left this correction out: ${kept}`);
      await page.shot(path.join(state.work, "logs", "lines-edited-ace-qa.png"));
    },
  ],
];

// Lines of an Assistant-led or Manual game edited by hand (the backend's
// translation/unit_edits), each method's record beside its other files.

/** The game's record of the lines `method` (its folder in .dazedtl) keeps
 * edited by hand, by unit ID. */
const unitEdits = (state, method = "len-method") => {
  const file = path.join(state.game, ".dazedtl", method, "hand-edits.json");
  return fs.existsSync(file)
    ? JSON.parse(fs.readFileSync(file, "utf8")).edits
    : {};
};

/** Everything a save of an Assistant-led or Manual line may write, as bytes
 * by name: the game's data files and each method's record of hand edits. */
function unitFiles(state) {
  const files = gameData(state);
  for (const method of ["len-method", "manual"]) {
    const record = path.join(state.game, ".dazedtl", method, "hand-edits.json");
    files.set(
      `${method}/hand-edits.json`,
      fs.existsSync(record) ? fs.readFileSync(record) : Buffer.alloc(0),
    );
  }
  return files;
}

/** The open project's runs as the run store keeps them: each one's status,
 * approval and how many of its requests are in each state. */
const storedRuns = async (page) =>
  JSON.stringify(
    (
      await page.call("translation_state", {
        project_id: await openProject(page),
      })
    ).jobs.map((job) => [job.id, job.status, job.approved, job.counts]),
  );

/**
 * Saves the line of the Assistant-led or Manual group `file` whose source is
 * or holds `source` as saveLine does, which must end saved: written into the
 * game by its operation, or saved at once with what its row then says beside
 * it (`said`).
 */
async function saveUnit(page, file, source, change, said = "") {
  const reply = await saveLine(page, file, source, change);
  if (
    reply.problem ||
    (reply.operation
      ? reply.ended?.status !== "complete"
      : reply.saved !== said)
  )
    throw new Error(
      `The edit of ${source} was not saved as wanted: ${JSON.stringify({ problem: reply.problem, saved: reply.saved, ended: reply.ended?.message })}`,
    );
  return reply;
}

/**
 * Runs `attempt`, a save of an Assistant-led or Manual line that must be
 * refused with a sentence holding `reason`: it starts no operation, sends
 * the provider nothing, makes no checkpoint and leaves the game and every
 * record of hand edits as they were.
 */
async function refusedUnit(page, state, what, reason, attempt) {
  const before = unitFiles(state);
  const saved = (await checkpoints(page)).length;
  const sent = requestCount(state);
  const reply = await attempt();
  if (reply.operation || !reply.problem.includes(reason))
    throw new Error(
      `${what} was not refused with "${reason}": ${JSON.stringify({ operation: reply.operation, problem: reply.problem })}`,
    );
  const changed = filesChanged(before, unitFiles(state));
  if (
    changed.length ||
    (await checkpoints(page)).length !== saved ||
    requestCount(state) !== sent
  )
    throw new Error(
      `${what} was refused, yet it wrote ${changed.join(", ") || "a checkpoint or sent a request"}.`,
    );
  return reply;
}

/**
 * The lines the stand-in was asked to translate since `since`, an ISO time:
 * those of each Live request and of each Batch input uploaded since, never
 * the lines a request carries before them as context; a message is sent
 * behind its speaker's name, which is left out.
 */
function askedSince(state, since) {
  const folder = path.join(state.work, "provider");
  const asked = (body) =>
    Object.values(keyedLines(body) ?? sourceLines(body) ?? {}).map((line) =>
      String(line).replace(/^\[[^\]]*\]: /, ""),
    );
  const lines = recordedRequests(folder)
    .filter((item) => item.time >= since && item.route === "/chat/completions")
    .flatMap((item) => asked(item.body));
  const batches = path.join(folder, "batches");
  for (const name of fs.readdirSync(batches)) {
    const file = path.join(batches, name);
    if (
      !/^file-(?!output).*\.jsonl$/.test(name) ||
      fs.statSync(file).mtime.toISOString() < since
    )
      continue;
    for (const line of fs.readFileSync(file, "utf8").split("\n"))
      if (line.trim()) lines.push(...asked(JSON.parse(line).body));
  }
  return lines;
}

/** Requires the stand-in to have been asked since `since` to translate each
 * line of `sent` and none of `edited`, the sources of lines edited by hand. */
function askedFor(state, since, sent, edited) {
  const asked = askedSince(state, since);
  const wrong = [
    ...sent
      .filter((text) => !asked.includes(text))
      .map((text) => `not asked for ${text}`),
    ...edited
      .filter((text) => asked.includes(text))
      .map((text) => `asked for the edited ${text}`),
  ];
  if (wrong.length)
    throw new Error(
      `The stand-in was ${wrong.join("; ")}: ${JSON.stringify(asked)}.`,
    );
}

/** The row of the Assistant-led group `file` whose source is `source`,
 * which must read edited, with `text` and the note `note`. */
async function unitHolds(page, file, source, text, note = "Edited by you") {
  const row = await lineRow(page, file, source);
  const said = ["Edited by you", row.note].filter(Boolean).join(" · ");
  if (
    !row.edited ||
    row.translation !== text ||
    row.reason !== null ||
    said !== note
  )
    throw new Error(
      `Lines reads the edited ${source} as ${JSON.stringify(row)}.`,
    );
  return row;
}

// The event-text and code-122 game's lines the Assistant-led scenario edits,
// each [group, source] as its assistant's units hold them.
const chiefEvent = "/events/1/pages/0/list";
const unitLines = {
  greeting: ["Map001", "おお、ミカよ。よく来てくれた。"],
  wand: ["Map001", "森の奥に魔法の杖が眠っているそうじゃ。"],
  off: ["Map001", "わかりました！行ってきます！"],
  fire: ["Skills", "ファイア"],
  cast: ["Skills", "%1は魔法を唱えた！"],
  sleep: ["States", "睡眠"],
  poison: ["States", "毒"],
  level: ["System", "レベル"],
  mapName: ["Map001", "マップ表示名"],
  popup: ["Map001", "共鳴度"],
  notice: ["Map001", "宝箱を見つけた"],
  shrine: ["Map001", "森の奥の祠"],
};

/** The value at `pointer` in the game's database file `name`. */
const valueAt = (state, name, pointer) =>
  pointer
    .split("/")
    .slice(1)
    .reduce((node, part) => node[part], gameJson(state, name));

/** The approved Assistant-led run on Progress once it stops working. */
const progressRunEnd = (
  page,
  state,
  wanted = ["complete", "failed", "uncertain", "stopped"],
) =>
  until(
    "the run to end",
    async () => {
      const job = await organizedRun(page, state);
      return wanted.includes(job.status) && job;
    },
    5 * 60_000,
  );

/** Resumes the stopped Assistant-led run `run` as the run strip's Resume
 * saved run does, again until it starts: a Resume while its paused worker is
 * still exiting changes nothing. */
async function resumeRun(page, state, run) {
  const project_id = await openProject(page);
  await until(
    "the paused run to resume",
    async () => {
      await page.call("translation_start", {
        project_id,
        run_id: run.id,
        approval_token: "",
      });
      return (await organizedRun(page, state)).status !== "stopped";
    },
    60_000,
    500,
  );
}

/** Cancels the unsent requests of the project's newest Assistant-led run,
 * as its Cancel unsent requests does, so organize may quote their lines
 * again. */
async function cancelUnsent(page, state) {
  const { id } = await organizedRun(page, state);
  await page.call("translation_stop", {
    project_id: await openProject(page),
    run_id: id,
    cancel_provider: true,
  });
}

const linesEditedAssistant = [
  reorganized[0],
  assistantLed[1],
  [
    "An older extractor organizes the text without saying where each line is, and the approved Live run fails at the skills, leaving them, the states and the system terms",
    async ({ page, state }) => {
      standIn(state, { fail: [unitLines.cast[1]] });
      await assistant(page, state, "organize", "--complete", "--unlocated");
      await openProgress(page);
      await page.click("Approve and start Live");
      const run = await progressRunEnd(page, state);
      console.log(`\n  Run ${run.id}: ${run.status}, ${run.message}`);
      if (run.status !== "failed") throw new Error("The run did not fail.");
      const units = JSON.parse(
        fs.readFileSync(
          path.join(state.game, ".dazedtl/len-method/work/source-units.json"),
          "utf8",
        ),
      ).units;
      if (units.some((unit) => unit.location))
        throw new Error("The older extractor said where a line is.");
    },
  ],
  [
    "Edit a translated line the game's assistant didn't locate: it saves at once without touching the game, ends no run and sends nothing; and its row and the panel at the top of Lines say it is not in the game yet",
    async ({ page, state }) => {
      const before = unitFiles(state);
      const runs = await storedRuns(page);
      const sent = requestCount(state);
      const marks = (await checkpoints(page)).length;
      const [file, source] = unitLines.greeting;
      await saveUnit(page, file, source, { text: "Mika! Welcome, welcome." });
      const changed = filesChanged(before, unitFiles(state));
      if (
        changed.join() !== "len-method/hand-edits.json" ||
        (await storedRuns(page)) !== runs ||
        requestCount(state) !== sent ||
        (await checkpoints(page)).length !== marks
      )
        throw new Error(
          `The save wrote ${changed.join(", ")}, changed a run or sent a request.`,
        );
      await unitHolds(
        page,
        file,
        source,
        "Mika! Welcome, welcome.",
        "Edited by you · Saved, not in the game yet",
      );
      const project_id = await openProject(page);
      const listing = await page.call("project_lines_files", { project_id });
      if (
        JSON.stringify(listing.waiting) !==
        JSON.stringify({ lines: 1, files: ["Map001"] })
      )
        throw new Error(
          `Lines lists ${JSON.stringify(listing.waiting)} waiting.`,
        );
      await openLinesFile(page, file);
      await page.waitText("Edits for your assistant");
      await page.waitText("1 line, in Map001");
      await page.shot(
        path.join(state.work, "logs", "lines-edited-waiting.png"),
      );
      // In the smallest window the panel scrolls with the page, so a row's
      // editor opened under it shows whole, its buttons with it.
      const size = await page.evaluate(
        "({ width: outerWidth, height: outerHeight })",
      );
      const app = { root: state.root, inspect: state.app.inspect };
      await page.resize(900, 520, app);
      await clickAt(
        page,
        await until("the line's Edit", () =>
          inLine(page, source, ".lines-edit"),
        ),
      );
      await until("the editor to open", () =>
        page.evaluate(
          `!!document.querySelector(".lines-view .lines-edit-box")`,
        ),
      );
      // Once it has scrolled itself into view.
      await pause(300);
      const cut = await page.evaluate(`(() => {
        const row = document.querySelector(".lines-view .lines-edit-box")
          .closest(".lines-line").getBoundingClientRect();
        const list = document.querySelector(".lines-view .virtual-list").getBoundingClientRect();
        const bottom = Math.min(list.bottom, innerHeight);
        return row.top >= list.top && row.bottom <= bottom + 1
          ? "" : \`its row spans \${row.top}-\${row.bottom} in \${list.top}-\${bottom}\`;
      })()`);
      await page.shot(
        path.join(state.work, "logs", "lines-edited-waiting-small.png"),
      );
      if (cut) throw new Error(`The open editor is cut off: ${cut}.`);
      await clickAt(
        page,
        await until("the editor's Cancel", () =>
          inLine(page, source, ".lines-edit-actions button", "Cancel"),
        ),
      );
      await page.resize(size.width, size.height, app);
      const handoff = await page.call("translation_prepare", { project_id });
      if (!handoff.handoff)
        throw new Error("The prompt to resume holds nothing.");
    },
  ],
  [
    "Cancel the failed run's unsent requests and organize the rest into a Live estimate, then keep Japanese in a skill's name it holds: the save leaves the estimate waiting and sends nothing, and Approve refuses it, saying why, sending nothing",
    async ({ page, state }) => {
      standIn(state, { fail: [] });
      await cancelUnsent(page, state);
      await assistant(page, state, "organize", "--complete", "--unlocated");
      const runs = await storedRuns(page);
      const sent = requestCount(state);
      const [file, source] = unitLines.fire;
      await saveUnit(page, file, source, { text: sakura });
      await unitHolds(
        page,
        file,
        source,
        sakura,
        "Edited by you · Saved, not in the game yet",
      );
      if ((await storedRuns(page)) !== runs || requestCount(state) !== sent)
        throw new Error("The save changed the estimate or sent a request.");
      await openProgress(page);
      await page.click("Approve and start Live");
      await page.waitText(
        "A line this estimate would pay to translate was edited by hand since",
      );
      await page.shot(
        path.join(state.work, "logs", "lines-edited-estimate.png"),
      );
      const run = await organizedRun(page, state);
      if (run.approved || requestCount(state) !== sent)
        throw new Error(`Approve went on: ${run.status}, ${run.message}`);
    },
  ],
  [
    "Organize again and approve Live while the provider is slow and unsure of the states: the run, paused and resumed, is asked for no edited line; a line of the request it is unsure of can't be edited, and one of a later request can",
    async ({ page, state }) => {
      await assistant(page, state, "organize", "--complete", "--unlocated");
      const since = new Date().toISOString();
      standIn(state, { delay: 1500, unsure: [unitLines.sleep[1]] });
      await openProgress(page);
      // The refused estimate's reason stays until a poll shows the new one,
      // and Approve before that is the refused estimate's.
      await until(
        "Progress to show the new estimate",
        async () =>
          !(await page.text()).includes(
            "A line this estimate would pay to translate was edited by hand since",
          ),
      );
      await page.click("Approve and start Live");
      await page.click("Pause at the next safe point");
      const paused = await progressRunEnd(page, state, ["stopped"]);
      console.log(`\n  Run ${paused.id}: ${paused.status}, ${paused.message}`);
      standIn(state, { delay: 0 });
      await resumeRun(page, state, paused);
      const run = await progressRunEnd(page, state, ["uncertain"]);
      console.log(`\n  Run ${run.id}: ${run.status}, ${run.message}`);
      askedFor(
        state,
        since,
        [unitLines.cast[1], unitLines.sleep[1]],
        [unitLines.fire[1], unitLines.greeting[1]],
      );
      const [file, source] = unitLines.poison;
      await refusedUnit(
        page,
        state,
        "An edit of a line the provider may hold",
        "provider",
        () => saveLine(page, file, source, { text: "Venom" }),
      );
      const runs = await storedRuns(page);
      await saveUnit(page, ...unitLines.level, { text: "Lv (レベル)" });
      if ((await storedRuns(page)) !== runs)
        throw new Error("The edit beside the unsure run changed a run.");
      const { request } = await helper(
        page,
        state,
        "request",
        "--run",
        run.id,
        "--index",
        `${run.issues.find((issue) => issue.state === "uncertain").index}`,
      );
      await helper(
        page,
        state,
        "resolve-uncertain",
        "--run",
        run.id,
        "--batch",
        request.id,
        "--request-sha256",
        request.fingerprint,
        "--retry-reviewed",
      );
      await saveUnit(page, ...unitLines.sleep, { text: "Nemuri (睡眠)" });
    },
  ],
  [
    "Organize the rest into a Batch and approve it, then pause it while the provider holds it and resume it: the stand-in's Batch holds the states and system terms left, and no line edited by hand",
    async ({ page, state }) => {
      standIn(state, { unsure: [], hold: true });
      const project_id = await openProject(page);
      const current = await page.call("translation_state", { project_id });
      await page.call("translation_save", {
        project_id,
        revision: current.revision,
        values: { ...current.options, mode: "batch" },
      });
      await assistant(page, state, "organize", "--complete", "--unlocated");
      const since = new Date().toISOString();
      await openProgress(page);
      await page.click("Approve and submit Batch");
      await until(
        "the Batch to reach the provider",
        () => askedSince(state, since).length > 0,
      );
      await page.click("Pause at the next safe point");
      const paused = await progressRunEnd(page, state, ["stopped"]);
      console.log(`\n  Run ${paused.id}: ${paused.status}, ${paused.message}`);
      standIn(state, { hold: false });
      await resumeRun(page, state, paused);
      const run = await progressRunEnd(page, state, [
        "complete",
        "failed",
        "uncertain",
      ]);
      console.log(`\n  Run ${run.id}: ${run.status}, ${run.message}`);
      if (run.status !== "complete")
        throw new Error("The Batch did not complete.");
      askedFor(
        state,
        since,
        [unitLines.poison[1]],
        [unitLines.sleep[1], unitLines.level[1], unitLines.fire[1]],
      );
      await unitHolds(
        page,
        ...unitLines.sleep,
        "Nemuri (睡眠)",
        "Edited by you · Saved, not in the game yet",
      );
      await page.call("translation_save", {
        project_id,
        revision: (await page.call("translation_state", { project_id }))
          .revision,
        values: { ...current.options, mode: "live" },
      });
    },
  ],
  [
    "Copy the prompt to resume: the extraction worker extracts again, saying where each line is, so every line keeps its translation and edit and nothing is left to send, and the injection worker, whose brief names each line edited by hand the game doesn't hold, writes them in, after which Lines lists none waiting",
    async ({ page, state }) => {
      const sent = requestCount(state);
      const project_id = await openProject(page);
      await page.call("translation_prepare", { project_id });
      const { phases } = await orchestrator(
        page,
        state,
        "--complete",
        "--until",
        "checks",
      );
      if (!named(phases).includes("injection"))
        throw new Error(`orchestrate named ${named(phases).join(", ")}.`);
      const units = JSON.parse(
        fs.readFileSync(
          path.join(state.game, ".dazedtl/len-method/work/source-units.json"),
          "utf8",
        ),
      ).units;
      if (
        !units
          .filter((unit) => !unit.id.includes("#"))
          .every((unit) => unit.location)
      )
        throw new Error("The units still lack locations.");
      const brief = fs.readFileSync(
        path.join(state.game, ".dazedtl/len-method/work/brief-injection.txt"),
        "utf8",
      );
      for (const [file, source] of [
        unitLines.greeting,
        unitLines.fire,
        unitLines.sleep,
        unitLines.level,
      ]) {
        const row = await lineRow(page, file, source);
        if (!brief.includes(`\`${row.id}\``))
          throw new Error(`The injection brief does not name ${source}.`);
      }
      if (!brief.includes("The user edited 4 lines by hand"))
        throw new Error("The injection brief does not count the edited lines.");
      for (const group of ["Map001", "Skills", "States", "System"])
        await leftLines(page, group, null);
      const listing = await page.call("project_lines_files", { project_id });
      if (listing.waiting?.lines)
        throw new Error(
          `Lines still lists ${JSON.stringify(listing.waiting)} waiting.`,
        );
      await unitHolds(page, ...unitLines.greeting, "Mika! Welcome, welcome.");
      holds(
        "The game's greeting",
        valueAt(state, "Map001.json", `${chiefEvent}/1/parameters/0`),
        "Mika! Welcome, welcome.",
      );
      holds(
        "The game's skill name",
        gameJson(state, "Skills.json")[1].name,
        sakura,
      );
      holds(
        "The game's state name",
        gameJson(state, "States.json")[1].name,
        "Nemuri (睡眠)",
      );
      if (requestCount(state) !== sent)
        throw new Error("Extracting again sent a request.");
    },
  ],
  [
    "Edit the chief's second line, now located: it is written into the game at once as one checkpoint, changing that command alone, and the accepted results give the same text; Checkpoints undoes it with its edit",
    async ({ page, state }) => {
      const project_id = await openProject(page);
      const marks = (await checkpoints(page)).length;
      const [file, source] = unitLines.wand;
      const text = "A wand sleeps deep in the woods.";
      const before = unitFiles(state);
      const edits = JSON.stringify(unitEdits(state));
      const was = (await lineRow(page, file, source)).translation;
      const commands = valueAt(state, "Map001.json", chiefEvent);
      await saveUnit(page, file, source, { text });
      const after = valueAt(state, "Map001.json", chiefEvent);
      onlyChanged("The edit", commands, after, [2]);
      holds("The game's line", after[2].parameters[0], text);
      if ((await checkpoints(page)).length !== marks + 1)
        throw new Error("The edit made no checkpoint of its own.");
      const row = await unitHolds(page, file, source, text);
      const run = await organizedRun(page, state);
      const saved = await helper(page, state, "results", "--run", run.id);
      const results = JSON.parse(
        fs.readFileSync(path.join(state.game, saved.path), "utf8"),
      );
      holds(
        "The accepted results",
        (results.translations ?? results)[row.id],
        text,
      );
      const [latest] = await checkpoints(page);
      const undo = await page.call("project_checkpoint", {
        project_id,
        action: "checkpoint_undo",
        commit: latest.commit,
      });
      const ended = await until("the undo to end", () =>
        page
          .call("translation_state", { project_id })
          .then(({ jobs }) =>
            jobs.find(
              (job) =>
                job.id === undo.id &&
                !["ready", "running"].includes(job.status),
            ),
          ),
      );
      await page.idle();
      const changed = filesChanged(before, unitFiles(state)).filter(
        (name) => !name.endsWith("hand-edits.json"),
      );
      const back = await lineRow(page, file, source);
      if (
        ended.status !== "complete" ||
        changed.length ||
        back.edited ||
        back.translation !== was ||
        JSON.stringify(unitEdits(state)) !== edits
      )
        throw new Error(
          `After the undo (${ended.status}) ${changed.join(", ") || "no file"} differs and the line reads ${JSON.stringify(back)}.`,
        );
      await saveUnit(page, file, source, { text });
    },
  ],
  [
    "Open a plugin command's line on Lines: it reads Game code, says why only its words change, shows the rest of the command fixed around them, and a save changes only those words in the game",
    async ({ page, state }) => {
      const [file, source] = unitLines.mapName;
      await openLinesFile(page, file);
      const note = await until(
        "the plugin command's line to read Game code",
        () => inLine(page, source, ".lines-note"),
      );
      if (!note.text.includes("Game code"))
        throw new Error(`The plugin command's line reads ${note.text}.`);
      await clickAt(
        page,
        await until("its translation", () =>
          inLine(page, source, ".lines-edit"),
        ),
      );
      const fixed = await until("the editor's fixed parts", () =>
        page.evaluate(`(() => {
          const line = [...document.querySelectorAll(".lines-view .lines-line")]
            .find((row) => row.textContent.includes(${JSON.stringify(source)}));
          const chips = [...(line?.querySelectorAll(".lines-chip[data-fixed]") ?? [])];
          return chips.length ? chips.map((chip) => chip.textContent) : null;
        })()`),
      );
      if (JSON.stringify(fixed) !== JSON.stringify(["D_TEXT [", "] 24"]))
        throw new Error(`The editor shows ${JSON.stringify(fixed)} fixed.`);
      await page.waitText(
        "Game code: the plugin reads the rest of this command, so only its words can change. Your assistant checks the game still starts.",
      );
      await page.shot(path.join(state.work, "logs", "lines-edited-code.png"));
      await clickAt(
        page,
        await until("the editor's Cancel", () =>
          inLine(page, source, ".lines-edit-actions button", "Cancel"),
        ),
      );
      const commands = valueAt(state, "Map001.json", chiefEvent);
      const shown = await typeLine(page, source, ["Map name"]);
      if (!shown.includes("Map name"))
        throw new Error(`The saved line reads ${shown}.`);
      const after = valueAt(state, "Map001.json", chiefEvent);
      onlyChanged("The plugin command's edit", commands, after, [9]);
      holds(
        "The plugin command",
        after[9].parameters[0],
        "D_TEXT [Map_name] 24",
      );
    },
  ],
  [
    "Edits of text the game reads as code that would break it are refused, saying why, and write nothing; those that keep it reading the same are written with only their text changed, again over an earlier edit",
    async ({ page, state }) => {
      const refusals = [
        [unitLines.notice, "It's here!", "ends at a '"],
        [unitLines.notice, "A chest\\", "backslash"],
        [unitLines.notice, "A chest\nfound", "one row"],
        [unitLines.popup, "Bond, deeper", "“,”"],
        [unitLines.popup, "Bond [up]", "“[” “]”"],
        [unitLines.shrine, 'The "old" shrine', 'ends at a "'],
      ];
      for (const [[file, source], text, reason] of refusals)
        await refusedUnit(
          page,
          state,
          `The edit ${JSON.stringify(text)} of ${source}`,
          reason,
          () => saveLine(page, file, source, { text }),
        );
      const commands = valueAt(state, "Map001.json", chiefEvent);
      await saveUnit(page, ...unitLines.notice, { text: "It\\'s a chest!" });
      await saveUnit(page, ...unitLines.popup, { text: "Bond up" });
      const after = valueAt(state, "Map001.json", chiefEvent);
      onlyChanged("The code edits", commands, after, [11, 13]);
      holds(
        "The script",
        after[13].parameters[0],
        "Notice.show('It\\'s a chest!');",
      );
      holds(
        "The popup",
        after[11].parameters[0].replace(/text:\S*\+3/, ""),
        "CommonPopup add  count:60",
      );
      if (!after[11].parameters[0].includes("text:Bond_up+3"))
        throw new Error(`The popup reads ${after[11].parameters[0]}.`);
      // The game still reads each as it did: the script parses, and the
      // variable's script is one string.
      new vm.Script(after[13].parameters[0]);
      await saveUnit(page, ...unitLines.popup, { text: "Bond grows" });
      holds(
        "The popup edited again",
        valueAt(state, "Map001.json", chiefEvent)[11].parameters[0],
        "CommonPopup add text:Bond_grows+3 count:60",
      );
      await saveUnit(page, ...unitLines.shrine, { text: "The old shrine" });
      const sign = gameJson(state, "Map001.json").events[2].pages[0].list[0]
        .parameters[4];
      holds("The sign's script", sign, '"The old shrine"');
    },
  ],
  [
    "The injection writes the game again: every edit holds, in plain text and in code",
    async ({ page, state }) => {
      const before = gameData(state);
      await assistant(page, state, "write");
      const changed = filesChanged(before, gameData(state));
      if (changed.length)
        throw new Error(
          `Writing the game again changed ${changed.join(", ")}.`,
        );
    },
  ],
  [
    "Text QA's only corrections are of lines edited by hand: the chief's message, which holds one edit the injection wrote in and one saved straight into the game, and a state's name the injection wrote in; its apply leaves both out, saying why, and writes nothing",
    async ({ page, state }) => {
      const rows = valueAt(state, "Map001.json", chiefEvent)
        .slice(1, 3)
        .map((command) => command.parameters[0]);
      const sleep = "Nemuri (睡眠)";
      const corrections = path.join(state.work, "edited-corrections.json");
      fs.writeFileSync(
        corrections,
        JSON.stringify(
          [rows.join("\n"), rows.join(" "), sleep].map((translation) => ({
            translation,
            correction: "The weather is fine today.",
            category: "meaning",
            summary: "The line says something else.",
          })),
        ),
      );
      const before = unitFiles(state);
      await reviewQa({ page, state }, "--corrections", corrections);
      const qaState = await helper(page, state, "qa");
      const kept = (text) =>
        `You edited “${text}” by hand on Lines, and a line you edited keeps your text.`;
      const reasons = (qaState.left_out ?? []).map((row) => row.reason);
      const changed = filesChanged(before, unitFiles(state));
      if (
        !qaState.applied ||
        reasons.length !== 2 ||
        !reasons.includes(kept(sleep)) ||
        !rows.some((row) => reasons.includes(kept(row))) ||
        changed.length
      )
        throw new Error(
          `Text QA changed ${changed.join(", ") || "no file"} and reads ${JSON.stringify({ ...qaState, progress: undefined })}`,
        );
    },
  ],
  [
    "Switch the project to Manual, load a translation file and edit its line there, then switch back and forth: each method keeps its own edits, none lost, and the game is left as it was",
    async ({ page, state }) => {
      const project_id = await openProject(page);
      const mine = JSON.stringify(unitEdits(state));
      const game = gameData(state);
      await page.call("project_method", { project_id, method: "manual" });
      const file = path.join(state.work, "manual-text.json");
      const [, greeting] = unitLines.greeting;
      fs.writeFileSync(
        file,
        JSON.stringify({
          format: "dazedtl-translation",
          version: 1,
          lines: [
            {
              id: `Map001.json#${chiefEvent}/1`,
              scene: `Map001.json#${chiefEvent}`,
              group: "Map001.json",
              kind: "dialogue",
              source: greeting,
              translation: null,
            },
          ],
        }),
      );
      await page.call("manual_load", { project_id, path: file });
      await saveUnit(
        page,
        "Map001.json",
        greeting,
        { text: "Hello, Mika." },
        manualSaved,
      );
      const manual = () =>
        JSON.stringify(
          Object.values(unitEdits(state, "manual")).map((edit) => edit.text),
        );
      if (
        JSON.stringify(unitEdits(state)) !== mine ||
        manual() !== '["Hello, Mika."]'
      )
        throw new Error(
          `The records hold ${JSON.stringify(unitEdits(state))} and ${manual()}.`,
        );
      await page.call("project_method", { project_id, method: "len" });
      await unitHolds(page, ...unitLines.greeting, "Mika! Welcome, welcome.");
      await unitHolds(
        page,
        ...unitLines.wand,
        "A wand sleeps deep in the woods.",
      );
      await unitHolds(page, ...unitLines.sleep, "Nemuri (睡眠)");
      await page.call("project_method", { project_id, method: "manual" });
      await unitHolds(page, "Map001.json", greeting, "Hello, Mika.");
      await page.call("project_method", { project_id, method: "len" });
      const changed = filesChanged(game, gameData(state));
      if (
        changed.length ||
        JSON.stringify(unitEdits(state)) !== mine ||
        manual() !== '["Hello, Mika."]'
      )
        throw new Error(
          `Switching methods changed ${changed.join(", ") || "an edit"}.`,
        );
    },
  ],
  [
    "Units that place a line where the game holds another line: its edit waits for the assistant, and the injection leaves that other line as it was",
    async ({ page, state }) => {
      const relative = ".dazedtl/len-method/work/source-units.json";
      const file = path.join(state.game, relative);
      const value = JSON.parse(fs.readFileSync(file, "utf8"));
      const [group, source] = unitLines.off;
      const unit = value.units.find(
        (row) => row.group === group && row.source === source,
      );
      const other = `${chiefEvent}/8/parameters/0`;
      unit.location.pointers = [other];
      fs.writeFileSync(file, JSON.stringify(value));
      await helper(page, state, "organize", "--input", relative, "--complete");
      const was = valueAt(state, "Map001.json", other);
      const text = "Understood, I am off!";
      await saveUnit(page, group, source, { text });
      await unitHolds(
        page,
        group,
        source,
        text,
        "Edited by you · Saved, not in the game yet",
      );
      await assistant(page, state, "write");
      holds("The other line", valueAt(state, "Map001.json", other), was);
      holds(
        "The edited line",
        valueAt(state, "Map001.json", `${chiefEvent}/4/parameters/0`),
        text,
      );
    },
  ],
  [
    "Remove the wand's edit, so the greeting, a unit of one of its two rows, is the chief's message's one edit; the older extractor organizes again without saying where each line is, and Text QA, reviewing every line again, corrects lines edited by hand that the injection wrote in, that message among them: its apply leaves each out, saying why, and writes nothing",
    async ({ page, state }) => {
      await saveUnit(page, ...unitLines.wand, { remove: true });
      await assistant(page, state, "organize", "--complete", "--unlocated");
      // The skill's name was reviewed unchanged before.
      await helper(page, state, "qa", "--prepare", "--everything");
      const greeting = "Mika! Welcome, welcome.";
      const rows = valueAt(state, "Map001.json", chiefEvent)
        .slice(1, 3)
        .map((command) => command.parameters[0]);
      const edited = [sakura, "Nemuri (睡眠)", "Understood, I am off!"];
      const corrections = path.join(state.work, "unlocated-corrections.json");
      fs.writeFileSync(
        corrections,
        JSON.stringify(
          [rows.join("\n"), rows.join(" "), ...edited].map((translation) => ({
            translation,
            correction: "The weather is fine today.",
            category: "meaning",
            summary: "The line says something else.",
          })),
        ),
      );
      const before = unitFiles(state);
      await reviewQa({ page, state }, "--corrections", corrections);
      const qaState = await helper(page, state, "qa");
      const kept = (text) =>
        `You edited “${text}” by hand on Lines, and a line you edited keeps your text.`;
      const reasons = (qaState.left_out ?? []).map((row) => row.reason);
      holds(
        "The game's skill name",
        gameJson(state, "Skills.json")[1].name,
        sakura,
      );
      holds(
        "The game's greeting",
        valueAt(state, "Map001.json", `${chiefEvent}/1/parameters/0`),
        greeting,
      );
      const changed = filesChanged(before, unitFiles(state));
      if (
        [greeting, ...edited].some((text) => !reasons.includes(kept(text))) ||
        changed.length
      )
        throw new Error(
          `Text QA changed ${changed.join(", ") || "no file"} and reads ${JSON.stringify({ ...qaState, progress: undefined })}`,
        );
    },
  ],
  [
    "Checkpoints' Runs list holds every approved run of the project, though more than 30 of the assistant's later tasks and estimates are newer",
    async ({ page, state }) => {
      const runs = path.join(state.profile, "workspace/translation/runs");
      const jobs = fs
        .readdirSync(runs)
        .filter((name) => fs.existsSync(path.join(runs, name, "job.json")));
      const approved = jobs.filter((name) =>
        fs.existsSync(path.join(runs, name, "authorization.json")),
      ).length;
      if (jobs.length <= 30 || !approved)
        throw new Error(
          `The project holds ${jobs.length} saved jobs, ${approved} approved; the check needs more than 30 and one approved.`,
        );
      await page.click("Project");
      await page.click("Checkpoints");
      await page.click("Runs");
      const rows = () =>
        page.evaluate(
          `[...document.querySelectorAll(".runs-list [role=row]")].slice(1).map((row) => row.textContent)`,
        );
      const paid = async () =>
        (await rows()).filter((row) => !row.includes("Waiting for approval"));
      await until("the Runs list", () =>
        page.evaluate(`!!document.querySelector(".runs-foot")`),
      );
      // The list reads the runs past the poll's newest after it opens.
      await until(
        "every approved run in the Runs list",
        async () => (await paid()).length === approved,
        5_000,
      ).catch(async () => {
        throw new Error(
          `The Runs list holds ${(await paid()).length} of the ${approved} approved runs: ${JSON.stringify(await rows())}.`,
        );
      });
    },
  ],
];

// The Manual fixture's lines the Manual scenario edits, each [group, source]
// as its own extractor (manual_tools.py) writes them.
const manualLines = {
  chief: [
    "Map001.json",
    "おお、ミカよ。よく来てくれた。\n森の奥に魔法の杖が眠っているそうじゃ。",
  ],
  yes: ["Map001.json", "はい"],
  last: ["Map001.json", "頼んだぞ。"],
};
const manualEdits = {
  chief: ["Mika, welcome.", "A wand sleeps in the woods."],
  yes: "はい (Yes)",
  last: "I'm counting on you.",
};
const manualSaved =
  "Saved. Export translations on Progress, and your tools write it into the game.";

/** The lines of the Manual project's translation file, exported to `name`
 * in the scenario's folder, by their source. */
async function manualExport(page, state, name) {
  const file = path.join(state.work, name);
  await page.call("project_translation_export", {
    project_id: await openProject(page),
    path: file,
  });
  return Object.fromEntries(
    JSON.parse(fs.readFileSync(file, "utf8")).lines.map((line) => [
      line.source,
      line.translation,
    ]),
  );
}

const linesEditedManual = [
  manualLed[0],
  manualLed[1],
  [
    "Progress estimates the lines; then, on Lines, the chief's message is edited with a row break typed and a choice keeps its Japanese: each saves at once, saying to export, writes Manual's record alone, leaves the estimate waiting and sends nothing, and Approve refuses that estimate, saying why",
    async ({ page, state }) => {
      await page.click("Progress");
      await page.click("Estimate cost");
      await page.waitText("Nothing is sent until you approve this estimate.");
      const runs = await storedRuns(page);
      const sent = requestCount(state);
      const before = unitFiles(state);
      const [file, chief] = manualLines.chief;
      await openLinesFile(page, file);
      const shown = await typeLine(page, "おお、ミカよ", manualEdits.chief);
      if (!shown.includes(manualSaved))
        throw new Error(`The chief's line reads ${shown} once saved.`);
      await page.shot(path.join(state.work, "logs", "lines-edited-manual.png"));
      await saveUnit(
        page,
        file,
        manualLines.yes[1],
        { text: manualEdits.yes },
        manualSaved,
      );
      const changed = filesChanged(before, unitFiles(state));
      const edits = Object.values(unitEdits(state, "manual")).map(
        (edit) => edit.text,
      );
      if (
        changed.join() !== "manual/hand-edits.json" ||
        JSON.stringify(edits.sort(byText)) !==
          JSON.stringify(
            [manualEdits.chief.join("\n"), manualEdits.yes].sort(byText),
          ) ||
        (await storedRuns(page)) !== runs ||
        requestCount(state) !== sent
      )
        throw new Error(
          `The saves wrote ${changed.join(", ")}, kept ${JSON.stringify(edits)}, changed a run or sent a request.`,
        );
      await unitHolds(page, file, chief, manualEdits.chief.join("\n"));
      await unitHolds(page, file, manualLines.yes[1], manualEdits.yes);
      await page.click("Translation");
      await page.click("Progress");
      await page.click("Approve and start Live");
      await page.waitText(
        "A line this estimate would pay to translate was edited by hand since",
      );
      if ((await latestRun(page)).approved || requestCount(state) !== sent)
        throw new Error("Approve sent the estimate that holds an edited line.");
    },
  ],
  [
    "Estimate again and approve Live while the provider is slow, pausing and resuming the run: the stand-in is asked for every other line and neither edited one",
    async ({ page, state }) => {
      const since = new Date().toISOString();
      await page.click("Estimate again");
      await page.waitText("Nothing is sent until you approve this estimate.");
      standIn(state, { delay: 1500 });
      await page.click("Approve and start Live");
      await page.click("Pause at the next safe point");
      await until(
        "the run to pause",
        async () => (await latestRun(page))?.status === "stopped",
        60_000,
      );
      standIn(state, { delay: 0 });
      // Again until it starts: a Resume while the paused worker is still
      // exiting changes nothing.
      await until(
        "the run to resume",
        async () => {
          if ((await latestRun(page))?.status !== "stopped") return true;
          await page.click(/^Resume( saved run)?$/);
          return false;
        },
        60_000,
        2000,
      );
      const run = await until(
        "the Live run to end",
        async () => {
          const job = await latestRun(page);
          return job?.approved &&
            ["complete", "failed", "uncertain"].includes(job.status)
            ? job
            : null;
        },
        5 * 60_000,
      );
      if (run.status !== "complete")
        throw new Error(`Run ${run.id}: ${run.status}, ${run.message}`);
      askedFor(
        state,
        since,
        [manualLines.last[1], "いいえ"],
        [manualLines.chief[1], manualLines.yes[1]],
      );
    },
  ],
  [
    "Export the translations on Progress: the file holds both edits as typed, and your own injector writes them into the game",
    async ({ page, state }) => {
      const file = path.join(state.work, "translated.json");
      await chooseFile({ root: state.root, inspect: state.app.inspect }, file);
      await page.click("Export translations…");
      await page.waitText("Saved ");
      const lines = Object.fromEntries(
        JSON.parse(fs.readFileSync(file, "utf8")).lines.map((line) => [
          line.source,
          line.translation,
        ]),
      );
      holds(
        "The export",
        lines[manualLines.chief[1]],
        manualEdits.chief.join("\n"),
      );
      holds("The export", lines[manualLines.yes[1]], manualEdits.yes);
      manualTools(state, "inject", "--file", file);
      const list = eventCommands(state, "村長");
      holds(
        "The game's message",
        JSON.stringify(
          list.slice(1, 3).map((command) => command.parameters[0]),
        ),
        JSON.stringify(manualEdits.chief),
      );
      holds("The game's choice", list[5].parameters[0][0], manualEdits.yes);
    },
  ],
  [
    "Edit a line the run translated: it saves at once, and the next export holds it beside the earlier edits",
    async ({ page, state }) => {
      const [file, source] = manualLines.last;
      await saveUnit(
        page,
        file,
        source,
        { text: manualEdits.last },
        manualSaved,
      );
      const lines = await manualExport(page, state, "again.json");
      holds("The export", lines[source], manualEdits.last);
      holds(
        "The export",
        lines[manualLines.chief[1]],
        manualEdits.chief.join("\n"),
      );
    },
  ],
];

const linesEditedAssistantAce = [
  [
    "Open the game Assistant-led, the assistant translating, without image text",
    async (context) => {
      await assistantLed[0][1](context);
      const project_id = await openProject(context.page);
      const current = await context.page.call("translation_state", {
        project_id,
      });
      await context.page.call("translation_save", {
        project_id,
        revision: current.revision,
        values: { ...current.options, include_images: false },
      });
    },
  ],
  orchestratedSetup,
  orchestratedWrite(),
  [
    "Edit the VX Ace game's message on Lines, typing a row break: its converted file and its packed data hold the rows as typed, as one checkpoint, the accepted results give the same text, and the injection writes the game again unchanged",
    async ({ page, state }) => {
      const { message, rows } = aceEdits;
      const marks = (await checkpoints(page)).length;
      const before = gameData(state);
      await saveUnit(page, "Map001", message, { text: rows });
      holds("The game's converted message", aceMessage(state), rows);
      const changed = filesChanged(before, gameData(state));
      if (
        changed.sort(byText).join() !==
          "Data/Map001.rvdata2,ace_json/Map001.json" ||
        !gameData(state)
          .get("Data/Map001.rvdata2")
          .includes(Buffer.from(rows)) ||
        (await checkpoints(page)).length !== marks + 1
      )
        throw new Error(
          `The edit wrote ${changed.join(", ")} in ${(await checkpoints(page)).length - marks} checkpoints.`,
        );
      const row = await unitHolds(page, "Map001", message, rows);
      const run = await organizedRun(page, state);
      const saved = await helper(page, state, "results", "--run", run.id);
      const results = JSON.parse(
        fs.readFileSync(path.join(state.game, saved.path), "utf8"),
      );
      holds(
        "The accepted results",
        (results.translations ?? results)[row.id],
        rows,
      );
      const written = gameData(state);
      await assistant(page, state, "write");
      const again = filesChanged(written, gameData(state));
      if (again.length)
        throw new Error(`Writing the game again changed ${again.join(", ")}.`);
    },
  ],
];

/** The many-maps game's Maps & events file list, dragged by its scroll bar's
 * thumb as it is first opened, when few of its rows have been drawn and
 * measured: every move of the pointer must scroll it, to its last file. */
const listDragged = [
  "Drag the scroll bar of the Maps & events file list, opened anew, to its end",
  async ({ page }) => {
    await page.click("3Translate");
    await page.click("Maps & events");
    const read = () =>
      page.evaluate(`(() => {
        const list = document.querySelector(
          '.virtual-list[aria-label="Files to include in this pass"]');
        const rows = [...(list?.querySelectorAll("[data-virtual-key]") ?? [])];
        if (rows.length < 2) return null;
        const box = list.getBoundingClientRect();
        const last = rows.at(-1).getBoundingClientRect();
        return {
          // The scroll bar, right of the rows, and its thumb under the
          // arrow at its top.
          x: (box.left + list.clientWidth + box.right) / 2,
          y: box.top + 18,
          height: list.clientHeight,
          top: list.scrollTop,
          length: list.scrollHeight,
          files: Number(rows[0].getAttribute("aria-setsize")),
          last: {
            file: rows.at(-1).dataset.virtualKey,
            place: rows.at(-1).getAttribute("aria-posinset"),
            bottom: last.bottom - box.top,
          },
        };
      })()`);
    const opened = await until("the file list to draw its rows", read);
    const mouse = (type, y, buttons) =>
      page.send("Input.dispatchMouseEvent", {
        type,
        x: opened.x,
        y,
        button: "left",
        buttons,
        clickCount: 1,
      });
    await mouse("mouseMoved", opened.y, 0);
    await mouse("mousePressed", opened.y, 1);
    let before = opened;
    // Past the end of the track, where the thumb stops.
    for (let moved = 8; moved <= opened.height + 40; moved += 8) {
      await mouse("mouseMoved", opened.y + moved, 1);
      await pause(50);
      const now = await read();
      if (now.length !== opened.length)
        throw new Error(
          `The file list was ${opened.length}px long when its scroll bar was grabbed and ${now.length}px with the thumb ${moved}px down: a list that changes length under a held thumb loses the pointer's next move.`,
        );
      if (now.top <= before.top && now.top < now.length - now.height - 1)
        throw new Error(
          `Moving the thumb from ${moved - 8}px to ${moved}px down left the file list at ${now.top}px.`,
        );
      before = now;
    }
    const held = await read();
    await mouse("mouseReleased", opened.y + opened.height + 40, 0);
    await pause(300);
    const released = await read();
    for (const [when, list] of [
      ["with the thumb held at the end of its track", held],
      ["once the thumb was let go there", released],
    ]) {
      if (
        Number(list.last.place) !== list.files ||
        list.last.bottom > list.height + 1
      )
        throw new Error(
          `The file list did not show its last file whole ${when}: its last row drawn, ${list.last.file}, is file ${list.last.place} of ${list.files} and ends ${list.last.bottom}px down a list ${list.height}px tall.`,
        );
    }
    if (released.top < released.length - released.height - 1)
      throw new Error(
        `Let go at the end of its track, the file list was at ${released.top}px of ${released.length - released.height}px.`,
      );
    console.log(
      `\n  Dragged ${opened.files} files: ${opened.length}px long while held, ${released.length}px once let go, ending on ${released.last.file}`,
    );
  },
];

/** The many-maps game's Maps & events list after a run of two of its 401
 * maps: sorted by Status, those two lead it and the second click sends them
 * to its end; the status menu counts each status and shows only one, whose
 * files alone the heading's checkbox then ticks; leaving the step starts both
 * over. */
const listSorted = [
  "Translate two maps, then sort and filter the file list by status",
  async ({ page }) => {
    const shown = ["Map250.json", "Map318.json"];
    const search = async (text) => {
      await page.evaluate(`(() => {
        const input = document.querySelector('input[aria-label="Search game files"]');
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")
          .set.call(input, ${JSON.stringify(text)});
        input.dispatchEvent(new Event("input", { bubbles: true }));
      })()`);
      await until(`the search to read "${text}"`, () =>
        page.evaluate(
          `document.querySelector('input[aria-label="Search game files"]').value === ${JSON.stringify(text)}`,
        ),
      );
    };
    // The rows drawn at the list's top, or at its end, by file and place.
    const rows = (end = false) =>
      page.evaluate(`(async () => {
        const list = document.querySelector(
          '.virtual-list[aria-label="Files to include in this pass"]');
        list.scrollTop = ${end ? "list.scrollHeight" : "0"};
        await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
        return [...list.querySelectorAll("[data-virtual-key]")].map((row) => ({
          file: row.dataset.virtualKey,
          place: Number(row.getAttribute("aria-posinset")),
          of: Number(row.getAttribute("aria-setsize")),
          status: row.querySelector(".translation-file-status")?.textContent.trim(),
        }));
      })()`);
    const ends = async (want, end) => {
      const drawn = await until(
        `the list's ${end ? "end" : "top"} to show ${want.join(", ")}`,
        async () => {
          const all = await rows(end);
          const edge = end
            ? all.slice(-want.length)
            : all.slice(0, want.length);
          return edge.map((row) => row.file).join() === want.join() && all;
        },
      ).catch(async (error) => {
        throw new Error(
          `${error.message}; it drew ${JSON.stringify((await rows(end)).slice(end ? -4 : 0, end ? undefined : 4))}`,
        );
      });
      return drawn;
    };
    await page.click("3Translate");
    await page.click("Maps & events");
    await selectShown(page, false);
    for (const name of shown) {
      await search(name.slice(0, 6));
      await selectShown(page, true);
    }
    await search("");
    await page.waitText("2 selected");
    await page.click("Live");
    await page.click("Translate");
    await page.click("Start Live translation", 5 * 60_000);
    await until(
      "the run of two maps to end",
      async () => /Run finished\b/.test(await page.text()),
      5 * 60_000,
    );
    await page.idle();

    await page.click(/^Sort by status, needs attention first$/);
    const top = await ends([...shown, "CommonEvents.json"], false);
    if (top[0].status !== "Ready to apply" || top[2].status !== "Not started")
      throw new Error(
        `Sorted by status, the list starts ${JSON.stringify(top.slice(0, 3))}.`,
      );
    // Troops.json, with no text to translate, is Done.
    await page.click(/^Sort by status, finished first$/);
    await ends(["Troops.json", "CommonEvents.json"], false);
    const end = await ends(shown, true);
    if (end.at(-1).place !== 403)
      throw new Error(
        `The reversed list ends on file ${end.at(-1).place} of 403.`,
      );

    await page.click(/^All statuses/);
    const menu = await page.evaluate(
      `[...document.querySelectorAll('[role=menu][aria-label="Status shown"] [role=menuitem]')].map((item) => item.innerText.replace(/\\s+/g, " ").trim())`,
    );
    if (
      menu.join() !== "All statuses 403,Ready to apply 2,Not started 400,Done 1"
    )
      throw new Error(`The status menu reads ${JSON.stringify(menu)}.`);
    await page.click(/^Not started ?400$/);
    await page.waitText("400 files · 2 selected outside this filter");
    await selectShown(page, true);
    await page.waitText("Selected 400 matching files.");
    await selectShown(page, false);
    await page.waitText("Cleared 400 matching files.");
    await page.click(/^Not started/);
    await page.click(/^Ready to apply ?2$/);
    await page.waitText("2 files");
    const ready = await rows();
    if (ready.map((row) => row.file).join() !== shown.join())
      throw new Error(
        `Showing Ready to apply, the list holds ${JSON.stringify(ready)}.`,
      );

    // Away and back, the list opens by name with every status.
    await page.click("Database files");
    await page.click("Maps & events");
    await page.waitText("All statuses");
    await ends(["CommonEvents.json", "Map001.json"], false);
    console.log("\n  Sorted and filtered 403 files by status");
  },
];

// ------------------------------------------------------------------ movies

/** The system's ffmpeg on the PATH, which the movie scenarios give the app
 * as IMAGEIO_FFMPEG_EXE, so it reads and draws movies with it and never
 * downloads its own, and read the game's movies with. */
function systemFfmpeg() {
  const name = process.platform === "win32" ? "ffmpeg.exe" : "ffmpeg";
  for (const folder of (process.env.PATH || "").split(path.delimiter)) {
    const file = path.join(folder, name);
    if (folder && fs.statSync(file, { throwIfNoEntry: false })?.isFile())
      return file;
  }
  throw new Error(
    "The movie scenarios need ffmpeg on the PATH, which the app reads and draws movies with instead of downloading its own.",
  );
}

/** What ffmpeg reads of the movie at `file`: its video format, picture
 * size and length in seconds. */
function movieInfo(file) {
  const { stderr } = spawnSync(systemFfmpeg(), ["-hide_banner", "-i", file], {
    encoding: "utf8",
  });
  const length = /Duration: (\d+):(\d+):(\d+(?:\.\d+)?)/.exec(stderr);
  const video = /Stream #[^\n]*?: Video: (\w+)[^\n]*?, (\d+)x(\d+)/.exec(
    stderr,
  );
  if (!length || !video)
    throw new Error(`ffmpeg can't read ${file}: ${stderr.trim()}`);
  return {
    codec: video[1],
    size: `${video[2]}x${video[3]}`,
    duration: Number(length[1]) * 3600 + Number(length[2]) * 60 + +length[3],
  };
}

/** How many pixels of the bottom third of the frames at `at` seconds of
 * the movies `a` and `b` differ by more than a quarter of their range, as
 * a drawn subtitle's do and encoding the picture again doesn't. */
function bottomPixelsChanged(a, b, at) {
  // The frame's brightness, a byte a pixel, row by row.
  const frame = (file) =>
    execFileSync(
      systemFfmpeg(),
      ["-v", "error", "-i", file, "-ss", String(at), "-frames:v", "1"].concat([
        "-f",
        "rawvideo",
        "-pix_fmt",
        "gray",
        "-",
      ]),
      { maxBuffer: 64 * 1024 * 1024 },
    );
  const [before, after] = [frame(a), frame(b)];
  let changed = 0;
  for (
    let index = Math.floor((before.length * 2) / 3);
    index < before.length;
    index++
  )
    if (Math.abs(before[index] - after[index]) > 64) changed += 1;
  return changed;
}

/** The movie variants' file `name` as the game had it before DazedTL. */
const originalMovie = (state, variant, name) =>
  fs.readFileSync(
    path.join(state.root, "tests/fixtures/game-variants", variant, name),
  );

/** The open project's movie `movie` as the Movies view reads it. */
async function movieRow(page, movie) {
  const project_id = (await page.call("workspace_snapshot")).application.project
    .id;
  const state = await page.call("movies_state", { project_id });
  return state.movies.find((row) => row.path === movie);
}

/** The Movies view's tiles as they read: each movie's name, length, status
 * and whether its poster shows. */
const movieTiles = (page) =>
  page.evaluate(`[...document.querySelectorAll(".movie-grid .movie-tile")].map((tile) => ({
    name: tile.querySelector(".image-tile-name")?.textContent || "",
    length: tile.querySelector(".movie-tile-length")?.textContent || "",
    status: tile.querySelector(".image-tile-status")?.getAttribute("aria-label") || "",
    poster: (tile.querySelector(".movie-tile-preview img")?.naturalWidth || 0) > 0,
  }))`);

/** Opens the Movies view beside Images and waits until it lists the movies
 * `names` with their posters; returns its tiles. */
async function openMovies(page, names) {
  await page.click(/^Images\b/);
  await page.click("Movies");
  return until(
    `Movies to list ${names.join(", ")} with their posters`,
    async () => {
      const tiles = await movieTiles(page);
      return (
        tiles.map((tile) => tile.name).join() === names.join() &&
        tiles.every((tile) => tile.poster) &&
        tiles
      );
    },
  );
}

/** What a movie player in `scope` shows: its address, whether its picture
 * is loaded, its time and the subtitle over it. */
const playerShows = (page, scope) =>
  page.evaluate(`(() => {
    const video = document.querySelector(${JSON.stringify(`${scope} .movie-stage:not(.movie-stage-original) video`)});
    return video && {
      src: video.src,
      loaded: video.readyState >= 2 && !video.error && !video.seeking,
      metadata: video.readyState >= 1,
      time: video.currentTime,
      caption: document.querySelector(${JSON.stringify(`${scope} .movie-caption`)})?.textContent || "",
    };
  })()`);

/**
 * Previews the movie `name` from its tile and moves its player to the
 * middle of `line`, once it has loaded the movie through the app's movie
 * protocol; fails unless the picture loads there with the line's
 * translation over it. Returns the preview's lines and status as they read.
 */
async function previewMovie(page, name, line) {
  const tile = await page.evaluate(`(() => {
    if (document.querySelector(".movie-viewer-footer .file-name")?.textContent === ${JSON.stringify(name)})
      return null;
    const tile = [...document.querySelectorAll(".movie-grid .movie-tile")]
      .find((item) => item.querySelector(".image-tile-name")?.textContent === ${JSON.stringify(name)});
    tile.scrollIntoView({ block: "center" });
    const preview = tile.querySelector(".movie-tile-preview");
    const box = preview.getBoundingClientRect();
    const x = box.x + box.width / 2;
    const y = box.y + box.height / 2;
    const top = document.elementFromPoint(x, y);
    return { x, y, shown: !!top && preview.contains(top) };
  })()`);
  // Unless it is previewed already, a user clicks its tile, which shows
  // whole once scrolled to, not cut off by a grid squeezed to nothing.
  if (tile && !tile.shown)
    throw new Error(`The tile of ${name} is out of reach in the grid.`);
  if (tile) await clickAt(page, tile);
  // A movie the player can't play waits for its copy first.
  await until(
    `the preview of ${name} to load it`,
    async () => (await playerShows(page, ".movie-viewer"))?.metadata,
    2 * 60_000,
  );
  const at = (line.start + line.end) / 2;
  await page.evaluate(
    `document.querySelector(".movie-viewer video").currentTime = ${at}`,
  );
  const shown = await until(
    `the preview to show ${name} at ${at} s`,
    async () => {
      const seen = await playerShows(page, ".movie-viewer");
      return seen?.loaded && Math.abs(seen.time - at) < 0.05 && seen;
    },
  );
  if (
    !shown.src.startsWith("dazedtl-movie://") ||
    shown.caption !== line.translation
  )
    throw new Error(`The preview of ${name} shows ${JSON.stringify(shown)}.`);
  return page.evaluate(`({
    lines: [...document.querySelectorAll(".movie-viewer .movie-lines li")].map((item) =>
      [...item.querySelectorAll(".movie-line-text > span")].map((part) => part.textContent)),
    status: document.querySelector(".movie-viewer-status")?.textContent || "",
  })`);
}

/**
 * Fails unless the app's movie protocol answers a range of the movie
 * `movie` as that range, 206 with its place in the file, as the player
 * asks for it when it seeks; a whole-file answer leaves a movie longer
 * than the player buffered unseekable.
 */
async function moviePlaysInRanges(page, state, movie) {
  const project = (await page.call("workspace_snapshot")).application.project
    .id;
  const url = `dazedtl-movie://play/${encodeURIComponent(project)}/${encodeURIComponent(movie)}`;
  const main = await Page.connect(state.app.inspect, {
    root: state.root,
    node: true,
  });
  let answer;
  try {
    answer = await main.evaluate(`(async () => {
      const { net } = process.mainModule.require("electron");
      const response = await net.fetch(${JSON.stringify(url)}, { headers: { Range: "bytes=100-199" } });
      return {
        status: response.status,
        range: response.headers.get("content-range"),
        bytes: (await response.arrayBuffer()).byteLength,
      };
    })()`);
  } finally {
    main.close();
  }
  if (
    answer.status !== 206 ||
    !/^bytes 100-199\/\d+$/.test(answer.range ?? "") ||
    answer.bytes !== 100
  )
    throw new Error(
      `The movie protocol answers bytes 100-199 of ${movie} with ${JSON.stringify(answer)}.`,
    );
}

/** Opens Compare for the previewed movie, plays `line` from its row and
 * waits until both pictures show its start, the line over the subtitled
 * one only; leaves the dialog open. */
async function compareMovie(page, line) {
  // The preview's own Compare, not the sidebar's page of that name.
  const compare = await page.evaluate(`(() => {
    const button = [...document.querySelectorAll(".movie-viewer-footer button")]
      .find((item) => item.textContent === "Compare");
    const box = button.getBoundingClientRect();
    return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  })()`);
  await clickAt(page, compare);
  await page.waitText("With subtitles");
  // A user scrolls the dialog to the line's Play line, which then shows
  // whole, not cut off by a table squeezed to nothing.
  const play = await until("the line's Play line", () =>
    page.evaluate(`(() => {
      const row = [...document.querySelectorAll(".movie-compare-lines [role=row]")]
        .find((item) => item.querySelector("input")?.value === ${JSON.stringify(line.translation)});
      const button = [...(row?.querySelectorAll("button") ?? [])]
        .find((item) => item.textContent === "Play line");
      if (!button) return null;
      button.scrollIntoView({ block: "center" });
      const box = button.getBoundingClientRect();
      const x = box.x + box.width / 2;
      const y = box.y + box.height / 2;
      const top = document.elementFromPoint(x, y);
      return {
        x, y,
        shown: !!top && (top === button || button.contains(top)),
        table: Math.round(document.querySelector(".movie-compare-lines").getBoundingClientRect().height),
      };
    })()`),
  );
  if (!play.shown)
    throw new Error(
      `Compare's Play line is out of reach, its lines ${play.table} px tall.`,
    );
  await clickAt(page, play);
  await until(`Compare to show both pictures at ${line.start} s`, async () => {
    const [subtitled, original] = await Promise.all([
      playerShows(page, ".movie-compare"),
      page.evaluate(`(() => {
        const video = document.querySelector(".movie-compare .movie-stage-original video");
        return video && video.readyState >= 2 && !video.seeking && video.currentTime;
      })()`),
    ]);
    return (
      subtitled?.loaded &&
      Math.abs(subtitled.time - line.start) < 0.05 &&
      Math.abs(original - line.start) < 0.05 &&
      subtitled.caption === line.translation
    );
  });
}

/** Saves the Movies view previewing the movie `name` at `line`, and Compare
 * playing that line, at the window's size and at the smallest window, as
 * <work>/logs/movies-preview.png, movies-compare-900x520.png and so on. */
async function movieShots(page, state, name, line) {
  for (const small of [false, true]) {
    if (small)
      await page.resize(900, 520, {
        root: state.root,
        inspect: state.app.inspect,
      });
    const shot = (what) =>
      path.join(
        state.work,
        "logs",
        `movies-${what}${small ? "-900x520" : ""}.png`,
      );
    await previewMovie(page, name, line);
    await page.shot(shot("preview"));
    await compareMovie(page, line);
    await page.shot(shot("compare"));
    await page.click("Done");
    await until(
      "Compare to close",
      async () =>
        !(await page.evaluate(`!!document.querySelector(".movie-compare")`)),
    );
  }
}

/** The movie scenarios' app reads and draws movies with the system's
 * ffmpeg. */
const movieEnv = () => ({ IMAGEIO_FFMPEG_EXE: systemFfmpeg() });

const subtitleMovies = [
  "The assistant subtitles the game's movies through the movie steps, saving each one's stills first",
  async ({ page, state }) => {
    console.log(
      `\n  ${(await assistant(page, state, "movies")).trim().replaceAll("\n", "\n  ")}`,
    );
  },
];

/** The movies game's subtitled movie and the one without words. */
const opening = "movies/opening.webm";
const logo = "movies/logo.webm";

/** What movie.cjs saw as a game that is a page played `movie`, as the
 * game names it; the first line's picture goes to `shot`. */
function pagePlays(state, movie, shot) {
  const played = spawnSync(
    electronOf(state.root),
    [path.join(import.meta.dirname, "movie.cjs"), state.game, movie, shot],
    {
      encoding: "utf8",
      env: { ...process.env, ...state.display?.env },
      timeout: 3 * 60_000,
    },
  );
  if (played.status !== 0)
    throw new Error(
      `The game did not play the movie: ${played.stderr.trim().split("\n").slice(-10).join("\n")}`,
    );
  return JSON.parse(played.stdout.trim().split("\n").at(-1));
}

/**
 * Plays `movie`, as the game names it, on the game's own engine (movie.cjs,
 * or kirikiri.mjs for the KiriKiri game, whose opening it is) and fails
 * unless each of `lines` showed over it at its time and nothing was left
 * once it ended; the first line's picture goes to
 * <work>/logs/movie-in-game.png.
 */
async function enginePlays(state, lines, movie) {
  const shot = path.join(state.work, "logs", "movie-in-game.png");
  const seen = fs.existsSync(path.join(state.game, "data.xp3"))
    ? await playKirikiri({
        game: state.game,
        folder: path.join(state.work, "played"),
        display: state.display,
        shot,
      })
    : pagePlays(state, movie, shot);
  const { samples } = seen;
  // A line shows within a few frames of its start and leaves within a
  // few frames of its end, and nothing shows between lines.
  const near = (time, mark) => time >= mark - 0.05 && time <= mark + 0.25;
  for (const line of lines) {
    const at = samples.findIndex((item) => item.text === line.translation);
    if (
      at < 0 ||
      !near(samples[at].t, line.start) ||
      !near(samples[at + 1]?.t ?? seen.duration, line.end)
    )
      throw new Error(
        `"${line.translation}" (${line.start} to ${line.end} s) showed as ${JSON.stringify(samples)}.`,
      );
  }
  const stray = samples.filter(
    (item) =>
      item.text &&
      !lines.some(
        (line) =>
          line.translation === item.text &&
          item.t >= line.start - 0.05 &&
          item.t < line.end,
      ),
  );
  if (stray.length || seen.after.box || seen.errors.length)
    throw new Error(`The game showed ${JSON.stringify(seen)}.`);
  console.log(
    `\n  ${samples.map((item) => `${item.t.toFixed(2)} s ${item.text || "-"}`).join("; ")}`,
  );
}

/** The TyranoScript game's subtitled movie. */
const pageOpening = "data/video/opening.webm";

const shownByPage = [
  [
    "The game shows the opening's lines through DazedTL's add-on, which index.html loads once; the movie stays as it was, and the checkpoint holds the files",
    async ({ page, state }) => {
      const { lines, status } = await movieRow(page, pageOpening);
      if (status !== "applied" || lines.length !== 3)
        throw new Error(`The opening is ${status} with ${lines.length} lines.`);
      const shown = (
        await page.call("movies_state", {
          project_id: (await page.call("workspace_snapshot")).application
            .project.id,
        })
      ).shown;
      if (shown !== "game")
        throw new Error(`Movies reads the subtitles as ${shown}.`);
      const vtt = fs.readFileSync(
        path.join(state.game, "data/video/opening.vtt"),
        "utf8",
      );
      if (!lines.every((line) => vtt.includes(`\n${line.translation}\n`)))
        throw new Error(`data/video/opening.vtt reads:\n${vtt}`);
      const script = "data/others/DazedTL_MovieSubtitles.js";
      if (
        !fs
          .readFileSync(path.join(state.game, script))
          .equals(
            fs.readFileSync(
              path.join(
                state.root,
                "backend/dazedtl/engine/util/movie_subtitles/DazedTL_MovieSubtitles.js",
              ),
            ),
          )
      )
        throw new Error(`${script} is not DazedTL's add-on.`);
      const loads = fs
        .readFileSync(path.join(state.game, "index.html"), "utf8")
        .split(`<script src="./${script}"></script>`).length;
      if (loads !== 2)
        throw new Error(`index.html loads the add-on ${loads - 1} times.`);
      if (
        !fs
          .readFileSync(path.join(state.game, pageOpening))
          .equals(originalMovie(state, "movies", opening))
      )
        throw new Error("Applying changed the movie file.");
      const git = (...args) =>
        execFileSync("git", ["-C", state.game, ...args], { encoding: "utf8" });
      const commit = git("log", "-1", "--format=%H", "--", script).trim();
      const changed = git("show", "--name-only", "--format=", commit).split(
        "\n",
      );
      for (const file of ["data/video/opening.vtt", script, "index.html"])
        if (!changed.includes(file))
          throw new Error(`The checkpoint lacks ${file}: ${changed.join(" ")}`);
    },
  ],
  [
    "TyranoScript's own engine plays the opening through its [movie] tag with each line over it at its time, gone once the movie ends",
    async ({ page, state }) => {
      await enginePlays(
        state,
        (await movieRow(page, pageOpening)).lines,
        "opening.webm",
      );
    },
  ],
];

/** Reads `file` as KiriKiri does a text file saved with its mark. */
const utf16 = (file) => {
  const raw = fs.readFileSync(file);
  if (raw[0] !== 0xff || raw[1] !== 0xfe)
    throw new Error(`${file} does not start with UTF-16's mark.`);
  return raw.subarray(2).toString("utf16le");
};

const shownByKirikiri = [
  [
    "The game shows the opening's lines through DazedTL's script, loose in the game folder beside the subtitle file; the movie stays as it was, and the patch archive the assistant packed holds the one line that loads the script",
    async ({ page, state }) => {
      const { lines, status } = await movieRow(page, looseMovie);
      if (status !== "applied" || lines.length !== 3)
        throw new Error(`The opening is ${status} with ${lines.length} lines.`);
      const shown = (
        await page.call("movies_state", {
          project_id: (await page.call("workspace_snapshot")).application
            .project.id,
        })
      ).shown;
      if (shown !== "game")
        throw new Error(`Movies reads the subtitles as ${shown}.`);
      const vtt = utf16(path.join(state.game, "DazedTL_MovieSubtitles/op.vtt"));
      if (!lines.every((line) => vtt.includes(`\n${line.translation}\n`)))
        throw new Error(`DazedTL_MovieSubtitles/op.vtt reads:\n${vtt}`);
      const script = "DazedTL_MovieSubtitles/DazedTL_MovieSubtitles.tjs";
      if (
        !fs
          .readFileSync(path.join(state.game, script))
          .equals(
            fs.readFileSync(
              path.join(
                state.root,
                "backend/dazedtl/engine/util/movie_subtitles/DazedTL_MovieSubtitles.tjs",
              ),
            ),
          )
      )
        throw new Error(`${script} is not DazedTL's script.`);
      const git = (...args) =>
        execFileSync("git", ["-C", state.game, ...args], { encoding: "utf8" });
      if (git("log", "--format=%H", "--", looseMovie).trim().includes("\n"))
        throw new Error("Applying changed the movie file.");
      const commit = git("log", "-1", "--format=%H", "--", script).trim();
      const changed = git("show", "--name-only", "--format=", commit).split(
        "\n",
      );
      for (const file of ["DazedTL_MovieSubtitles/op.vtt", script])
        if (!changed.includes(file))
          throw new Error(`The checkpoint lacks ${file}: ${changed.join(" ")}`);
      const held = path.join(state.work, "patch-held");
      fs.rmSync(held, { recursive: true, force: true });
      execFileSync(python, [
        "-I",
        "-B",
        path.join(
          state.root,
          "backend/dazedtl/engine/data/skills/game-translation/tools/Game Archives/KiriKiri XP3/unpack_xp3.py",
        ),
        path.join(state.game, "patch.xp3"),
        held,
      ]);
      const loading = fs.readFileSync(path.join(held, "Override.tjs"), "utf8");
      if (
        !git("ls-files", "patch.xp3").trim() ||
        !loading.includes(`Scripts.execStorage(System.exePath + "${script}")`)
      )
        throw new Error(`patch.xp3's Override.tjs reads: ${loading}`);
    },
  ],
  [
    "KiriKiri's own engine, under Wine, plays a copy of the game as a player holds it: the opening on a layer through KAG's [video] tags with each line over it at its time, gone once the movie ends",
    async ({ page, state }) => {
      await enginePlays(
        state,
        (await movieRow(page, looseMovie)).lines,
        "op.mpg",
      );
    },
  ],
];

const shownByGame = [
  [
    "The game shows the opening's lines through DazedTL's plugin, which plugins.js loads; the movie stays as it was, and the checkpoint holds both",
    async ({ page, state }) => {
      const { lines, status } = await movieRow(page, opening);
      if (status !== "applied" || lines.length !== 3)
        throw new Error(`The opening is ${status} with ${lines.length} lines.`);
      const unworded = await movieRow(page, logo);
      if (unworded.chosen || unworded.lines.length)
        throw new Error("The logo, without words, was subtitled.");
      const vtt = fs.readFileSync(
        path.join(state.game, "movies/opening.vtt"),
        "utf8",
      );
      // WebVTT's time, such as 00:00:01.500.
      const time = (seconds) =>
        new Date(seconds * 1000).toISOString().slice(11, 23);
      if (
        !vtt.startsWith("WEBVTT") ||
        !lines.every((line) =>
          vtt.includes(
            `${time(line.start)} --> ${time(line.end)}\n${line.translation}\n`,
          ),
        )
      )
        throw new Error(`movies/opening.vtt reads:\n${vtt}`);
      if (fs.existsSync(path.join(state.game, "movies/logo.vtt")))
        throw new Error("The logo got subtitles.");
      const plugin = "js/plugins/DazedTL_MovieSubtitles.js";
      if (
        !fs
          .readFileSync(path.join(state.game, plugin))
          .equals(
            fs.readFileSync(
              path.join(
                state.root,
                "backend/dazedtl/engine/util/movie_subtitles/DazedTL_MovieSubtitles.js",
              ),
            ),
          )
      )
        throw new Error(`${plugin} is not DazedTL's plugin.`);
      const registry = fs.readFileSync(
        path.join(state.game, "js/plugins.js"),
        "utf8",
      );
      const loaded = JSON.parse(
        registry.slice(registry.indexOf("["), registry.lastIndexOf("]") + 1),
      );
      if (
        !loaded.some(
          (entry) => entry.name === "DazedTL_MovieSubtitles" && entry.status,
        )
      )
        throw new Error("js/plugins.js doesn't load the movie subtitles.");
      if (
        !fs
          .readFileSync(path.join(state.game, opening))
          .equals(originalMovie(state, "movies", opening))
      )
        throw new Error("Applying changed the movie file.");
      const git = (...args) =>
        execFileSync("git", ["-C", state.game, ...args], { encoding: "utf8" });
      const commit = git(
        "log",
        "-1",
        "--format=%H %s",
        "--",
        "movies/opening.vtt",
      );
      const changed = git(
        "show",
        "--name-only",
        "--format=",
        commit.split(" ")[0],
      ).split("\n");
      for (const file of ["movies/opening.vtt", plugin, "js/plugins.js"])
        if (!changed.includes(file))
          throw new Error(`The checkpoint ${commit.trim()} lacks ${file}.`);
      console.log(`\n  Checkpoint: ${commit.trim()}`);
    },
  ],
  [
    "Movies lists both movies with their length, the opening applied, previews it with its lines and plays it from the app's movie protocol with each line over it",
    async ({ page, state }) => {
      const { lines } = await movieRow(page, opening);
      const tiles = await openMovies(page, ["logo.webm", "opening.webm"]);
      if (
        tiles.map((tile) => `${tile.name} ${tile.length}`).join() !==
          "logo.webm 0:03,opening.webm 0:04" ||
        tiles[0].status === "Applied" ||
        tiles[1].status !== "Applied"
      )
        throw new Error(`Movies reads ${JSON.stringify(tiles)}.`);
      await moviePlaysInRanges(page, state, opening);
      const preview = await previewMovie(page, "opening.webm", lines[1]);
      if (
        JSON.stringify(preview.lines) !==
          JSON.stringify(
            lines.map((line) => [line.source, line.translation]),
          ) ||
        preview.status !== "Applied"
      )
        throw new Error(`The preview shows ${JSON.stringify(preview)}.`);
      await movieShots(page, state, "opening.webm", lines[1]);
    },
  ],
  [
    "RPG Maker MV's engine plays the opening through its Play Movie event with each line over it at its time, gone once the movie ends",
    async ({ page, state }) => {
      await enginePlays(
        state,
        (await movieRow(page, opening)).lines,
        "opening",
      );
    },
  ],
  [
    "Select's Untick all shown unticks both movies and Tick all shown ticks both",
    async ({ page }) => {
      const ticks = async () =>
        [
          (await movieRow(page, logo)).chosen,
          (await movieRow(page, opening)).chosen,
        ].join();
      for (const [item, expected] of [
        ["Tick all shown (2)", "true,true"],
        ["Untick all shown", "false,false"],
        ["Tick all shown (2)", "true,true"],
      ]) {
        await page.click("Select");
        await page.click(item);
        await until(
          `${item} to leave the movies ticked ${expected}`,
          async () => (await ticks()) === expected,
          10_000,
        ).catch(async (error) => {
          throw new Error(`${error.message} They read ${await ticks()}.`);
        });
      }
    },
  ],
  [
    "A quick click on Compare's Copy revision task right after typing a note saves the note and copies the task with it",
    async ({ page, state }) => {
      const { lines } = await movieRow(page, opening);
      await previewMovie(page, "opening.webm", lines[1]);
      await compareMovie(page, lines[1]);
      const note = "Say the second line more softly.";
      await page.type(".movie-compare-note textarea", note);
      // Press and release at once, as a touchpad tap, still in the note.
      await page.click("Copy revision task");
      const requests = path.join(state.game, ".dazedtl/movies/requests");
      await until(
        "a revision task holding the note",
        () =>
          fs
            .readdirSync(requests)
            .some(
              (name) =>
                name.endsWith(".md") &&
                fs
                  .readFileSync(path.join(requests, name), "utf8")
                  .includes(note),
            ),
        10_000,
      );
      if ((await movieRow(page, opening)).note !== note)
        throw new Error("The note was not saved.");
      await page.click("Done");
    },
  ],
];

/** The loose-movie game's opening, which the app's player can't play. */
const looseMovie = "video/op.mpg";

const drawnIn = [
  [
    "The opening's lines are drawn into a copy that replaced video/op.mpg: MPEG-1 of the same picture and length, changed at the bottom only during a line",
    async ({ page, state }) => {
      const { lines, status } = await movieRow(page, looseMovie);
      if (status !== "applied") throw new Error(`video/op.mpg is ${status}.`);
      const original = path.join(state.work, "op-original.mpg");
      fs.writeFileSync(
        original,
        originalMovie(state, "loose-movie", looseMovie),
      );
      const drawn = path.join(state.game, looseMovie);
      if (fs.readFileSync(drawn).equals(fs.readFileSync(original)))
        throw new Error("The movie is the original still.");
      const [before, after] = [movieInfo(original), movieInfo(drawn)];
      if (
        after.codec !== "mpeg1video" ||
        after.size !== before.size ||
        Math.abs(after.duration - before.duration) > 0.2
      )
        throw new Error(
          `The drawn copy is ${JSON.stringify(after)}, the original ${JSON.stringify(before)}.`,
        );
      const during = lines.map((line) =>
        bottomPixelsChanged(original, drawn, (line.start + line.end) / 2),
      );
      // Between the first two lines.
      const between = bottomPixelsChanged(
        original,
        drawn,
        (lines[0].end + lines[1].start) / 2,
      );
      if (during.some((count) => count < 100) || between > 10)
        throw new Error(
          `The bottom third changed in ${during.join(", ")} pixels during the lines and ${between} between them.`,
        );
      console.log(
        `\n  Changed pixels at the bottom: ${during.join(", ")} during the lines, ${between} between them`,
      );
    },
  ],
  [
    "Movies reads it applied and plays it from a copy the app's player can play, the line over it",
    async ({ page, state }) => {
      const { lines } = await movieRow(page, looseMovie);
      const tiles = await openMovies(page, ["op.mpg"]);
      if (tiles[0].length !== "0:03" || tiles[0].status !== "Applied")
        throw new Error(`Movies reads ${JSON.stringify(tiles)}.`);
      const preview = await previewMovie(page, "op.mpg", lines[1]);
      // The copy it plays, once made.
      await moviePlaysInRanges(page, state, looseMovie);
      if (preview.status !== "Applied" || preview.lines.length !== lines.length)
        throw new Error(`The preview shows ${JSON.stringify(preview)}.`);
      await page.shot(path.join(state.work, "logs/movies-drawn-preview.png"));
    },
  ],
  [
    "Taking the subtitles out of the game puts the original movie back",
    async ({ page, state }) => {
      await page.click("More");
      await page.click("Take the subtitles out of the game");
      await until(
        "the movie to be ready to apply again",
        async () => (await movieRow(page, looseMovie)).status === "ready",
      );
      if (
        !fs
          .readFileSync(path.join(state.game, looseMovie))
          .equals(originalMovie(state, "loose-movie", looseMovie))
      )
        throw new Error("Restore left the drawn copy in the game.");
      await until("the tile to read Ready to apply", async () =>
        (await movieTiles(page)).every(
          (tile) => tile.status === "Ready to apply",
        ),
      );
    },
  ],
];

/** Follows the movie task the Movies button `name` copies, as the scripted
 * assistant its user pastes it into, with nothing but its text and the
 * helper (assistant.py movie-task), and prints what it did. */
async function movieTask(page, state, name) {
  const task = path.join(state.work, "movie-task.md");
  fs.writeFileSync(task, await copyTask(page, state, name));
  console.log(
    `\n  ${(await assistant(page, state, "movie-task", "--task", task)).trim().replaceAll("\n", "\n  ")}`,
  );
}

/** The open project's Movies view as the app reads it. */
async function moviesState(page) {
  const project_id = (await page.call("workspace_snapshot")).application.project
    .id;
  return page.call("movies_state", { project_id });
}

/**
 * A Guided user's Movies view on a game set up, whose movies `names` list
 * and whose `movie` holds words: the copied tasks a scripted assistant
 * follows, Apply to game, the checks `inGame` of what it wrote, a patch ZIP
 * that passes `patched(files, state)`, and the checks `after` in Movies.
 * `shown` is how the game gets its subtitles, "game" or "drawn".
 */
const guidedMovies = ({ names, movie, shown, inGame, patched, after }) => [
  [
    `Images' Movies tab lists the game's movies under the task's own footer; its investigation task, followed with the helper's tools alone, recommends ${movie} and finds the subtitles ${shown === "game" ? "shown by the game" : "drawn in"}`,
    async ({ page, state }) => {
      await page.click("3Translate");
      await openMovies(page, names);
      const text = await page.text();
      const footer = [];
      for (const name of ["Back", "Copy investigation task", /^Continue to /])
        footer.push(!!(await page.locate(name)));
      if (
        !text.includes("Subtitle the game's movies.") ||
        footer.includes(false)
      )
        throw new Error(
          `Movies reads ${JSON.stringify(text.slice(-400))} with its footer's controls ${footer.join()}.`,
        );
      await page.shot(path.join(state.work, "logs/movies-guided.png"));
      await movieTask(page, state, "Copy investigation task");
      const found = await until("the investigation's findings", async () => {
        const current = await moviesState(page);
        return current.investigation.status === "done" && current;
      });
      if (
        found.shown !== shown ||
        !found.shownChecked ||
        !(await movieRow(page, movie)).recommended
      )
        throw new Error(
          `The investigation left ${JSON.stringify({ ...found, movies: undefined })}.`,
        );
    },
  ],
  [
    "Its subtitle task gives the movie its lines; the helper won't apply them for a Guided project's assistant, and Apply to game puts them in the game",
    async ({ page, state }) => {
      await movieTask(page, state, "Copy subtitle task (1)");
      await until(
        "the movie's lines",
        async () => (await movieRow(page, movie)).status === "ready",
      );
      let refusal = "";
      try {
        await helper(page, state, "movies", "--apply");
      } catch (error) {
        refusal = String(error.stderr || error.message);
      }
      if (
        !refusal.includes(
          "applies the subtitles in the Images task's Movies view",
        )
      )
        throw new Error(
          `movies --apply answered a Guided project ${JSON.stringify(refusal)}.`,
        );
      if ((await movieRow(page, movie)).status !== "ready")
        throw new Error("The helper applied a Guided project's subtitles.");
      // Enabled once the lines are drawn into a copy, where they are.
      await page.click("Apply to game (1)");
      await until(
        "the movie to read applied",
        async () => (await movieRow(page, movie)).status === "applied",
      );
    },
  ],
  ...inGame,
  [
    "Applying the database's translation leaves the subtitles in the game, and a patch ZIP holds them",
    async ({ page, state }) => {
      await setup[1][1]({ page, state });
      // The stage reads "In progress" too once its movies are applied.
      await page.click(/^3Translate/);
      await translateTask(page, "Database files", { failed: true });
      await applyTask(page, "Database files");
      const files = await buildPatch(page);
      const held = (name) =>
        !!files.get(name)?.equals(fs.readFileSync(path.join(state.game, name)));
      if (!patched(files, held))
        throw new Error(
          `The patch ZIP holds ${[...files.keys()].filter((name) => !/^data\//i.test(name)).join(", ")}.`,
        );
      await page.click(/^3Translate/);
    },
  ],
  ...after,
];

export const scenarios = {
  fresh: {
    description: "An untouched game and an empty profile.",
    steps: () => [],
  },
  opened: {
    description: "The game open in Guided steps, before setup.",
    steps: () => [open],
  },
  "set-up": {
    description: "Set up in Guided steps, the stand-in provider connected.",
    steps: () => [open, ...setup],
  },
  "list-dragged": {
    description:
      "Set up on the many-maps game: the Maps & events file list, opened anew with few of its 403 rows drawn and measured, is dragged by its scroll bar's thumb to the end of its track. The list keeps its length while the thumb is held, every move of the pointer scrolls it, and it ends on its last file, with the thumb held there and once let go.",
    game: "many-maps",
    steps: () => [open, ...setup, listDragged],
  },
  "list-sorted": {
    description:
      "Set up on the many-maps game, two of its 401 maps translated live: sorted by Status, the Maps & events file list leads with those two and a second click ends with them; its status menu counts each status, shows only one, whose files alone the heading's checkbox ticks and clears, and the list starts over by name with every status once the step is left and opened again.",
    game: "many-maps",
    steps: () => [open, ...setup, listSorted],
  },
  translated: {
    description:
      "Database, maps and events translated live by the stand-in and applied.",
    steps: () => [open, ...setup, ...translateAll],
  },
  "lmstudio-plamo": {
    description:
      "translated through the LM Studio preset with PLaMo 3 Translate, which the stand-in answers as LM Studio does with that model's chat template, refusing any request the template can't render: one line a call, with its glossary and earlier lines, and no instructions or JSON.",
    steps: () => [
      open,
      setup[0],
      [
        "Connect LM Studio with PLaMo 3 Translate",
        ({ page }) => connect(page, "", "lmstudio", "plamo-3-translate-8b"),
      ],
      ...translateAll,
      plamoRequests,
    ],
  },
  "update-stopped": {
    description:
      "Translated and applied, then version 1.1 brought in under Checkpoints, its apply stopped at Git's conflict in Actors.json; Checkpoints offers to continue or cancel.",
    steps: () => [open, ...setup, ...translateAll, ...stoppedUpdate],
  },
  released: {
    description:
      "Translated, applied and released as a patch ZIP, then updated to version 1.1 to the end, its new text translated and released again, and that Apply undone in Checkpoints.",
    steps: () => [open, ...setup, ...translateAll, ...releasing()],
  },
  "released-ace": {
    description:
      "released on a VX Ace game shipped as an encrypted Game.rgss3a, its 1.1 a patch of the new Game.rgss3a alone; a complete 1.2 is then previewed and discarded.",
    game: "ace+encrypted",
    steps: () => [
      open,
      ...setup,
      ...translateAll,
      ...releasing({ patch: true }),
    ],
  },
  "released-mv": {
    description: "released on an RPG Maker MV game deployed in www.",
    game: "mv",
    steps: () => [open, ...setup, ...translateAll, ...releasing()],
  },
  "qa-done": {
    description:
      "Translated and applied, then Text QA reviewed by a scripted assistant, one correction applied, and tool feedback given as its copied task's last step, which Release shows to copy, view and save.",
    steps: () => [open, ...setup, ...translateAll, qa, guidedFeedback],
  },
  "qa-voice": {
    description:
      "Translated and applied on the voice-drift game, whose princess turns from lordly to casual between her two events: Text QA's task names her under its voice items, a scripted reviewer reports her casual line from that item alone, and its correction is applied, undone and applied again through the project helper, Lines showing the line as the game holds it each time.",
    game: "voice-drift",
    steps: () => [open, ...setup, ...translateAll, voiceQa],
  },
  "plugins-applied": {
    description:
      "Text QA's correction applied, then the plugin-text game's Plugin files translated by a scripted assistant and applied.",
    game: "plugin-text",
    steps: () => [open, ...setup, ...translateAll, qa, plugins],
  },
  moved: {
    description:
      "plugins-applied with a whole-game estimate and a Text QA task reviewing every line, then the game moved into a Game folder inside its own and opened there, then renamed while Compare models shows and found from the Project page; each must keep the project, its estimates and its Text QA task unchanged.",
    game: "plugin-text",
    steps: () => [open, ...setup, ...translateAll, qa, plugins, ...moved],
  },
  "moved-relabeled": {
    description:
      "moved, its project's engine saved as Investigation pending each time, as versions before 2.33.2 saved it once the old folder was opened again, and the Game folder first opened as an empty project.",
    game: "plugin-text",
    steps: () => [open, ...setup, ...translateAll, qa, plugins, ...relabeled],
  },
  "assistant-led": {
    description:
      "An Assistant-led project its orchestrator runs: the session the prompt is pasted into starts a worker for each phase, each a process of its own reading only its line, its brief and the helper; set up, investigated, its text organized and the first request translated by a translation worker, the rest waiting.",
    steps: () => [
      assistantLed[0],
      orchestratedSetup,
      [
        "The extraction worker organizes the text, and the orchestrator's first translation worker translates the first request",
        async ({ page, state }) => {
          const { reply } = await orchestrator(page, state, "--requests", "1");
          const run = await helper(page, state, "run", "--run", reply.run_id);
          console.log(`\n  Run ${run.id}: ${run.status}, ${run.message || ""}`);
        },
      ],
    ],
  },
  "assistant-stopped": {
    description:
      "An Assistant-led project its orchestrator runs, set up and investigated, whose extraction worker's model won't go on: it ends with a stopped report, which orchestrate passes on to the user, naming no other worker, and Progress shows until the user copies the prompt again.",
    steps: () => [
      assistantLed[0],
      orchestratedSetup,
      [
        "The extraction worker's model won't go on, and orchestrate names no other worker",
        async ({ page, state }) => {
          const [start] = (await helper(page, state, "orchestrate")).start;
          const worker = ["--phase", "extraction", "--worker", start.worker];
          await helper(page, state, "brief", ...worker);
          await helper(
            page,
            state,
            "finish",
            ...worker,
            "--stopped",
            "The model won't translate the scene in Map012 (Bathhouse).",
          );
          const told = await helper(page, state, "orchestrate");
          if (told.start || !told.stopped)
            throw new Error(`orchestrate went on: ${told.next}`);
        },
      ],
    ],
  },
  images: {
    description:
      "An Assistant-led project on the many-images game its orchestrator runs on an API Batch the user approved and the stand-in holds, whose images worker, started beside that Batch, indexes and investigates the images and recommends the 40 with lettering while the Batch waits.",
    game: "many-images",
    steps: () => [
      assistantLed[0],
      [
        "Connect the OpenAI preset, which reaches the stand-in, and choose API Batch",
        async ({ page }) => {
          await connect(page, "", "openai");
          const { project } = (await page.call("workspace_snapshot"))
            .application;
          const current = await page.call("translation_state", {
            project_id: project.id,
          });
          await page.call("translation_save", {
            project_id: project.id,
            revision: current.revision,
            values: { ...current.options, mode: "batch" },
          });
          await page.call("translation_prepare", { project_id: project.id });
        },
      ],
      orchestratedSetup,
      [
        "The extraction worker organizes the text into an API Batch estimate, which the user approves on Progress; the stand-in holds the Batch",
        async ({ page, state }) => {
          const { phases } = await orchestrator(
            page,
            state,
            "--until",
            "translation",
            "--complete",
          );
          if (named(phases).join() !== "extraction,translation")
            throw new Error(`orchestrate named ${named(phases).join(", ")}.`);
          const modeFile = path.join(state.work, "provider/mode.json");
          const mode = fs.existsSync(modeFile)
            ? JSON.parse(fs.readFileSync(modeFile, "utf8"))
            : {};
          fs.writeFileSync(modeFile, JSON.stringify({ ...mode, hold: true }));
          await openProgress(page);
          await page.click("Approve and submit Batch");
          state.held = await until(
            "the Batch to wait at the provider",
            async () => {
              const job = await batchRun(page);
              return job?.batches?.[0]?.state === "submitted" && job;
            },
            2 * 60_000,
          );
        },
      ],
      [
        "The images worker, started beside the held Batch, indexes and investigates the images, and the Batch still waits",
        async ({ page, state }) => {
          const { said } = await orchestrator(page, state, "--requests", "0");
          if (!said.images?.length)
            throw new Error("orchestrate started no images worker.");
          console.log(`  Images: ${said.images.join(", ")}`);
          const job = await batchRun(page);
          if (
            job.id !== state.held.id ||
            !["running", "waiting"].includes(job.status)
          )
            throw new Error(`The held Batch ${job.id}: ${job.status}.`);
        },
      ],
    ],
  },
  "images-revised": {
    description:
      "A Guided project on the lettered-images game: one lettered image the investigation excluded, ticked, translated by a scripted assistant and applied, revision notes written on it and on the other in Compare images, kept through leaving Images and a restart and sent in one revision task from the footer; the assistant revises the applied image and fails the other, whose note waits, and Apply to game puts the revised image back.",
    game: "lettered-images",
    steps: () => [open, setup[0], ...imagesRevised()],
  },
  "images-released": {
    description:
      "A Guided project on a VX Ace game whose lettered title picture sits in an images folder outside Graphics, which Images suggests: the game's text translated, the picture translated by a scripted assistant and applied, and a patch ZIP built in Release that holds the applied picture.",
    game: "ace+loose-images",
    steps: () => [
      open,
      ...setup,
      ...translateAll,
      [
        "Translate the lettered picture in the suggested images folder and apply it",
        async ({ page, state }) => {
          await page.click(/^Images\b/);
          await page.waitText(lettered[0]);
          await tickImage(page, lettered[0]);
          const request = await editTask(
            page,
            state,
            await copyTask(page, state, "Copy translation task (1)"),
          );
          await applyImages(page, 1);
          await until(
            "the picture to read Applied",
            async () =>
              (await imageRow(page, loosePicture))?.state === "applied",
          );
          state.loosePicture = editedCopy(state, request, loosePicture);
        },
      ],
      [
        "Build a patch ZIP that holds the applied picture",
        async ({ page, state }) => {
          const files = await buildPatch(page);
          if (!files.get(loosePicture)?.equals(state.loosePicture))
            throw new Error(
              `The patch ZIP lacks the applied ${loosePicture}: ${[...files.keys()].join(", ")}.`,
            );
        },
      ],
    ],
  },
  "images-archived": {
    description:
      "An Assistant-led project on the wolf game: the assistant decodes Data/Picture.wolf into a folder, translates its lettered title through the Images steps on that folder, packs the archive again and checkpoints it into the patch, whose download holds the title only inside the archive; Release builds a clean game ZIP without the decoded folder, and the apply is undone in Checkpoints and put back.",
    game: "wolf",
    steps: () => [
      assistantLed[0],
      assistantLed[1],
      [
        "The assistant translates the archived images and packs them again",
        async ({ page, state }) => {
          // The images phase's brief, which its worker reads.
          const { brief } = await helper(
            page,
            state,
            "brief",
            "--phase",
            "images",
            "--worker",
            "images-1",
          );
          if (!brief.includes("images --scan --root <folder>"))
            throw new Error("The images brief names no decoded image folder.");
          console.log(
            `\n  ${(await assistant(page, state, "archived-images")).trim().replaceAll("\n", "\n  ")}`,
          );
        },
      ],
      [
        "Release builds a clean game ZIP with the archive the image was packed into, not the decoded image",
        async ({ page }) => {
          await page.click("Release");
          const [folder, name] = await page.evaluate(
            `[document.querySelector("[aria-label='Save in']").value, document.querySelector(".guided-package-fields input").value]`,
          );
          await page.click("Build clean game ZIP");
          // Done, not Outdated, with the applied image it leaves out.
          await page.waitText("Last saved game ZIP\nDone", 5 * 60_000);
          const top = name.replace(/\.zip$/, "");
          const files = [...entries(fs.readFileSync(path.join(folder, name)))]
            .map((entry) => entry.path)
            .filter((entry) => !entry.endsWith("/"));
          if (
            !files.includes(`${top}/Data/Picture.wolf`) ||
            files.some((entry) => entry.startsWith(`${top}/decoded/`))
          )
            throw new Error(`The clean game ZIP holds ${files.join(", ")}.`);
        },
      ],
      [
        "Undo the image apply in Checkpoints, then undo the undo",
        async ({ page, state }) => {
          const project_id = (await page.call("workspace_snapshot")).application
            .project.id;
          const title = path.join(state.game, "decoded/Picture/text_title.png");
          const translated = fs.readFileSync(title);
          // The decoded original Images kept when it prepared the title.
          const original = fs.readFileSync(
            path.join(
              state.game,
              ".dazedtl/image_manager/guided/originals/decoded/Picture/text_title.png",
            ),
          );
          const applied = async () =>
            (await page.call("images_state", { project_id })).counts.applied;
          await page.click("Project");
          await page.click("Checkpoints");
          await page.click(/^More actions for Apply translated images,/);
          await page.click(/^Undo this change/);
          await page.waitText("Undone;");
          await page.idle();
          // It deleted the decoded title, which the archive packed again
          // would then lose.
          if (
            !fs.existsSync(title) ||
            !fs.readFileSync(title).equals(original) ||
            (await applied()) !== 0
          )
            throw new Error("The undo left the decoded title unrestored.");
          await page.click(
            /^More actions for Undid “Apply translated images”,/,
          );
          await page.click(/^Undo this change/);
          await until("the redo to finish", async () =>
            (await page.text()).includes("Redid “Apply translated images”"),
          );
          await page.idle();
          if (
            !fs.readFileSync(title).equals(translated) ||
            (await applied()) !== 1
          )
            throw new Error("Undoing the undo left the title untranslated.");
        },
      ],
    ],
  },
  "images-kirikiri": {
    description:
      "An Assistant-led project on the KiriKiri game: the assistant unpacks data.xp3 with Len's XP3 tool into a folder, translates its lettered BMP title screen and TLG menu through the Images steps on that folder, each applied in its own format, then packs them into a patch.xp3 and checkpoints it; Images lists both under their own names, applied.",
    game: "kirikiri",
    steps: () => [
      assistantLed[0],
      assistantLed[1],
      [
        "The assistant translates the images in data.xp3 and packs them into patch.xp3",
        async ({ page, state }) => {
          console.log(
            `\n  ${(await assistant(page, state, "kirikiri-images")).trim().replaceAll("\n", "\n  ")}`,
          );
        },
      ],
      [
        "Images lists the BMP and the TLG under their own names, applied",
        async ({ page }) => {
          for (const id of [
            "decoded/data/image/text_title.bmp",
            "decoded/data/image/text_menu.tlg",
          ]) {
            const row = await imageRow(page, id);
            if (row?.id !== id || row.state !== "applied" || row.staleReason)
              throw new Error(`Images reads ${id} as ${JSON.stringify(row)}.`);
          }
        },
      ],
    ],
  },
  "images-tyrano": {
    description:
      "An Assistant-led project on the TyranoScript game: the assistant translates its theme's lettered menu button, a still GIF, through the Images steps on the game's data folder, applied as a GIF; Images lists it applied, and its animated page cursor with the reason it can't be edited.",
    game: "tyrano",
    steps: () => [
      assistantLed[0],
      assistantLed[1],
      [
        "The assistant translates the theme's GIF menu button",
        async ({ page, state }) => {
          console.log(
            `\n  ${(await assistant(page, state, "tyrano-images")).trim().replaceAll("\n", "\n  ")}`,
          );
        },
      ],
      [
        "Images lists the GIF button applied and the animated cursor as one it can't edit",
        async ({ page, state }) => {
          const theme = "data/others/plugin/theme_kopanda_01/image";
          const button = await imageRow(page, `${theme}/button/text_menu.gif`);
          if (button?.state !== "applied" || button.staleReason)
            throw new Error(
              `Images reads the button as ${JSON.stringify(button)}.`,
            );
          const written = fs.readFileSync(
            path.join(state.game, theme, "button/text_menu.gif"),
          );
          if (written.subarray(0, 6).toString("latin1") !== "GIF89a")
            throw new Error("The applied button is no longer a GIF.");
          const cursor = await imageRow(page, `${theme}/system/nextpage.gif`);
          if (!/animated, with 2 frames/.test(cursor?.sourceIssue ?? ""))
            throw new Error(
              `Images reads the cursor as ${JSON.stringify(cursor)}.`,
            );
          await page.click(/^Images\b/);
          await page.waitText("text_menu.gif");
          await page.waitText("nextpage.gif");
        },
      ],
    ],
  },
  movies: {
    description:
      "An Assistant-led project on the MV-playable game with two movies, its app reading them with the system's ffmpeg: the assistant saves their stills, reports the opening with words and the game able to show subtitles, times three lines and applies them, which puts a .vtt beside the movie and DazedTL's plugin in the game in one checkpoint, the movie as it was; Movies lists both with their lengths, previews the applied opening with its lines and plays it with each line over it, and RPG Maker MV's engine plays it through its Play Movie event with each line on screen at its time.",
    game: "movies+playable",
    env: movieEnv,
    steps: () => [
      assistantLed[0],
      assistantLed[1],
      subtitleMovies,
      ...shownByGame,
    ],
  },
  "movies-tyrano": {
    description:
      "An Assistant-led project on the TyranoScript game with two movies in data/video, on the engine's own release, its app reading them with the system's ffmpeg: the assistant reports the opening with words and the game able to show subtitles, times three lines and applies them, which puts a .vtt beside the movie and DazedTL's add-on in the game, loaded by index.html, in one checkpoint, the movie as it was; TyranoScript's engine then plays the opening through its [movie] tag with each line on screen at its time.",
    game: "tyrano+movies+playable",
    env: movieEnv,
    steps: () => [
      assistantLed[0],
      assistantLed[1],
      subtitleMovies,
      ...shownByPage,
    ],
  },
  "movies-kirikiri": {
    description:
      "An Assistant-led project on the KiriKiri game with a loose MPEG-1 opening it plays on a layer, on KiriKiri Z's own release with KAG3, its app reading the movie with the system's ffmpeg: the assistant unpacks the game's scenario, reports the game able to show subtitles, times three lines and applies them, which puts DazedTL's script and a .vtt loose in the game folder in one checkpoint, the movie as it was, and packs the line that loads the script into patch.xp3; the engine, under Wine, then plays the opening with each line on screen at its time. Needs Wine, and bsdtar or 7z to unpack the engine's release.",
    game: "kirikiri+loose-movie+playable",
    env: movieEnv,
    steps: () => [
      assistantLed[0],
      assistantLed[1],
      subtitleMovies,
      ...shownByKirikiri,
    ],
  },
  "movies-drawn": {
    description:
      "An Assistant-led project on the KiriKiri game with a loose MPEG-1 opening, its app reading and drawing it with the system's ffmpeg: the assistant reports the subtitles drawn in, times three lines and applies them once they are drawn into a copy, which replaces the movie, still MPEG-1 of the same picture and length; Movies reads it applied and plays it from a copy its player can play, and taking the subtitles out puts the original back.",
    game: "kirikiri+loose-movie",
    env: movieEnv,
    steps: () => [assistantLed[0], assistantLed[1], subtitleMovies, ...drawnIn],
  },
  "movies-guided": {
    description:
      "A Guided project on the MV-playable game with two movies, set up, its app reading them with the system's ffmpeg: the Images task's Movies tab lists both movies, a scripted assistant follows the investigation and subtitle tasks it copies with the helper's tools and status alone, the helper refuses to apply for it, and Apply to game puts the opening's .vtt and DazedTL's plugin in the game in one checkpoint; a database Apply keeps them, a patch ZIP holds them, and Movies previews and plays the opening with its lines.",
    game: "movies+playable",
    env: movieEnv,
    steps: () => [
      open,
      setup[0],
      ...guidedMovies({
        names: ["logo.webm", "opening.webm"],
        movie: opening,
        shown: "game",
        inGame: [shownByGame[0]],
        // The movie itself stays out: the game shows the subtitles.
        patched: (files, held) =>
          held("movies/opening.vtt") &&
          held("js/plugins/DazedTL_MovieSubtitles.js") &&
          files.get("js/plugins.js")?.includes("DazedTL_MovieSubtitles") &&
          ![...files.keys()].some((name) => name.endsWith(".webm")),
        after: [shownByGame[1]],
      }),
    ],
  },
  "movies-guided-drawn": {
    description:
      "A Guided project on a VX Ace game with a loose MPEG-1 opening, set up, its app reading and drawing it with the system's ffmpeg: the Movies tab's copied tasks, followed by a scripted assistant, report the subtitles drawn in and time three lines, Apply to game waits for the drawn copy and replaces the movie with it, still MPEG-1 of the same picture and length; a database Apply keeps it, a patch ZIP holds the drawn copy, Movies plays it, and taking the subtitles out puts the original back.",
    game: "ace+loose-movie",
    env: movieEnv,
    steps: () => [
      open,
      setup[0],
      ...guidedMovies({
        names: ["op.mpg"],
        movie: looseMovie,
        shown: "drawn",
        inGame: [drawnIn[0]],
        patched: (_files, held) => held(looseMovie),
        after: drawnIn.slice(1),
      }),
    ],
  },
  "movies-orchestrated": {
    description:
      "An Assistant-led project on the MV-playable game with two movies, Movie subtitles ticked and Text in images unticked on Options, whose description gives the download while the speech model is missing: orchestrate starts the images worker beside the translation, its brief carrying only the movie steps, and it subtitles and applies the opening; Progress reads Images done with 1 of 1 movies subtitled, and the patch ZIP holds the opening's subtitles and DazedTL's plugin.",
    game: "movies+playable",
    env: movieEnv,
    steps: () => [
      [
        "Open the game Assistant-led, tick Movie subtitles and untick Text in images on Options, then copy the starting prompt",
        async (context) => {
          await assistantLed[0][1](context);
          const { page, state } = context;
          const project_id = (await page.call("workspace_snapshot")).application
            .project.id;
          const current = await page.call("translation_state", { project_id });
          if (current.options.include_movies)
            throw new Error("A new project subtitles its movies.");
          // The window adopts the mode saved above on its next look, which a
          // click made sooner would miss, refused as an older revision.
          await page.evaluate("window.dazedtlBeforeReload = true");
          await page.send("Page.reload");
          await until("the window to load again", () =>
            page
              .evaluate(
                "!window.dazedtlBeforeReload && document.body.innerText.includes('App ready')",
              )
              .catch(() => false),
          );
          await page.click("Translation");
          await page.idle();
          await page.click("Options");
          const description = await until(
            "the Movie subtitles option to show",
            () =>
              page.evaluate(
                `document.querySelector("#translation-movies-description")?.textContent || ""`,
              ),
          );
          const download = (
            await page.call("translation_state", { project_id })
          ).movieDownload;
          if (
            download
              ? !description.endsWith(`The first use downloads ${download}.`)
              : description.includes("downloads")
          )
            throw new Error(
              `Movie subtitles reads "${description}" with ${download || "nothing"} to download.`,
            );
          await page.click("Movie subtitles");
          await page.click("Text in images");
          await page.evaluate(
            `document.querySelector("#translation-movies").scrollIntoView({ block: "center" })`,
          );
          await page.shot(path.join(state.work, "logs", "options-movies.png"));
          await page.click("Save project options");
          await until("the choices to be saved", async () => {
            const { options } = await page.call("translation_state", {
              project_id,
            });
            return options.include_movies && !options.include_images;
          });
          // Text QA's checks only, for the shortest job.
          const saved = await page.call("translation_state", { project_id });
          await page.call("translation_save", {
            project_id,
            revision: saved.revision,
            values: { ...saved.options, text_qa: "checks" },
          });
          await page.call("translation_prepare", { project_id });
        },
      ],
      orchestratedSetup,
      [
        "The images worker subtitles the opening beside the translation, from a brief with only the movie steps, and the injection worker writes the text",
        async ({ page, state }) => {
          const { phases, said } = await orchestrator(
            page,
            state,
            "--until",
            "checks",
            "--complete",
          );
          if (
            named(phases).join() !== "extraction,translation,injection,checks"
          )
            throw new Error(`orchestrate named ${named(phases).join(", ")}.`);
          const brief = fs.readFileSync(
            path.join(state.game, ".dazedtl/len-method/work/brief-images.txt"),
            "utf8",
          );
          if (
            !brief.includes("movies --apply") ||
            brief.includes("images --scan")
          )
            throw new Error(
              "The images brief doesn't carry only the movie steps.",
            );
          const counts = JSON.parse(said.images?.[0] || "{}").movies;
          console.log(`\n  Images worker: ${JSON.stringify(counts)}`);
          if (counts?.applied !== 1 || counts.chosen !== 1)
            throw new Error(
              `The images worker left ${JSON.stringify(counts)}.`,
            );
          const { status } = await movieRow(page, opening);
          if (status !== "applied")
            throw new Error(`The opening is ${status}.`);
        },
      ],
      [
        "Progress reads Images done with 1 of 1 movies subtitled",
        async ({ page, state }) => {
          await page.click("Progress");
          await page.waitText("1 of 1 movies subtitled");
          const images = await page.evaluate(`(() => {
            const step = [
              ...document.querySelectorAll("[aria-label='Assistant phases'] > li"),
            ].find((item) => item.querySelector("span")?.firstChild?.textContent === "Images");
            return step?.dataset.state || "";
          })()`);
          if (images !== "done")
            throw new Error(`Progress reads Images ${images || "missing"}.`);
          await page.shot(path.join(state.work, "logs", "progress-movies.png"));
        },
      ],
      [
        "The patch worker packages the patch, which holds the opening's subtitles and DazedTL's plugin, and orchestrate says the translation is delivered",
        async ({ page, state }) => {
          const { reply } = await orchestrator(page, state);
          if (reply.phase !== null)
            throw new Error(`orchestrate names ${reply.phase}: ${reply.next}`);
          const project_id = (await page.call("workspace_snapshot")).application
            .project.id;
          const patch = (
            await page.call("translation_state", { project_id })
          ).release?.artifacts.find((item) => item.kind === "patch");
          const files = [...entries(fs.readFileSync(patch.path))]
            .filter((entry) => entry.type === "file")
            .map((entry) => entry.path);
          for (const wanted of [
            "movies/opening.vtt",
            "js/plugins/DazedTL_MovieSubtitles.js",
          ])
            if (!files.some((name) => name.endsWith(wanted)))
              throw new Error(
                `The patch ZIP lacks ${wanted}: ${files.join(", ")}`,
              );
        },
      ],
    ],
  },
  "assistant-checks-only": {
    description:
      "An Assistant-led project whose Options turn Text QA's review off: Options show the review's size from the census beside the choice, the assistant translates and writes the game, qa --prepare refuses, qa --check checks the RPG Maker game and its hits are answered, the game is played, Progress reads QA as Checks only with no Text QA tab, and the patch packages.",
    steps: () => [
      [
        "Open the game Assistant-led, the assistant translating, without image text",
        async (context) => {
          await assistantLed[0][1](context);
          const { page } = context;
          const project_id = (await page.call("workspace_snapshot")).application
            .project.id;
          const current = await page.call("translation_state", { project_id });
          if (current.options.text_qa !== "release")
            throw new Error(
              `A new project reviews ${current.options.text_qa}.`,
            );
          await page.call("translation_save", {
            project_id,
            revision: current.revision,
            values: { ...current.options, include_images: false },
          });
        },
      ],
      orchestratedSetup,
      orchestratedWrite("--complete"),
      [
        "Options show the full review's size from the census, and Checks only turns the review off",
        async ({ page, state }) => {
          await page.click("Options");
          const select = "#translation-text-qa";
          const note = () =>
            page.evaluate(
              `document.querySelector("#translation-text-qa-help")?.textContent || ""`,
            );
          await until("the usage note to count the review", async () =>
            /reads about [\d,]+ lines in [\d,]+ scenes/.test(await note()),
          );
          console.log(`\n  Full game text: ${await note()}`);
          await page.evaluate(
            `document.querySelector("${select}").scrollIntoView({ block: "center" })`,
          );
          await page.shot(path.join(state.work, "logs", "options-full.png"));
          // A native select's list doesn't open under CDP; this is the
          // change choosing Checks only there makes.
          await page.evaluate(`(() => {
            const field = document.querySelector("${select}");
            Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")
              .set.call(field, "checks");
            field.dispatchEvent(new Event("change", { bubbles: true }));
          })()`);
          await until("the note to describe the checks only", async () =>
            (await note()).startsWith("Skips the review."),
          );
          await page.shot(path.join(state.work, "logs", "options-checks.png"));
          await page.click("Save project options");
          await until("the choice to be saved", async () => {
            const project_id = (await page.call("workspace_snapshot"))
              .application.project.id;
            return (
              (await page.call("translation_state", { project_id })).options
                .text_qa === "checks"
            );
          });
        },
      ],
      [
        "The checks worker runs only the mechanical checks and plays the game, orchestrate naming no review; Progress reads QA as Checks only",
        async ({ page, state }) => {
          const done = await orchestrator(page, state, "--until", "patch");
          if (named(done.phases).join() !== "checks,patch")
            throw new Error(
              `orchestrate named ${named(done.phases).join(", ")}.`,
            );
          const { refused, first, play } = JSON.parse(done.said.checks.at(-1));
          console.log(`\n  qa --prepare: ${refused}`);
          console.log(
            `  qa --check: ${first.hits} hit(s) in ${first.lines} lines`,
          );
          console.log(`  Playtest: ${play.next}`);
          if (!refused.includes("review is off"))
            throw new Error(`qa --prepare refused otherwise: ${refused}`);
          await progressShowsQa(
            page,
            state,
            { state: "done", detail: "Checks only" },
            "qa-checks-only.png",
          );
          if ((await page.text()).includes("Text QA\n"))
            throw new Error("A Text QA tab shows with the review off.");
        },
      ],
      [
        "The patch worker packages the patch with no launch check, which Progress shows, and orchestrate says the translation is delivered",
        async ({ page, state }) => {
          const { reply } = await orchestrator(page, state);
          if (reply.phase !== null)
            throw new Error(`orchestrate names ${reply.phase}: ${reply.next}`);
          await page.waitText("Patch ZIP\nDone");
          await page.shot(path.join(state.work, "logs", "patch.png"));
        },
      ],
    ],
  },
  "assistant-released": {
    description:
      "An Assistant-led project the assistant translated and wrote, but for one line its extractor missed, then played, that line translated through its extraction and injection once Text QA counted it never translated, reviewed with Text QA through the project helper, one correction applied, and played again before packaging; Progress holds QA at Final check until that playtest settles, the Playtest tab then reads Skipped for the game it could not play, its Patch phase shows the patch ZIP and then the tool feedback the assistant gives last, to copy, view and save, and Release builds a clean game ZIP and saves the patch ZIP, with QA's correction and that line, where it suggests.",
    steps: () => [
      standInGame,
      [
        "Open the game Assistant-led, the assistant translating, without image text",
        async (context) => {
          await assistantLed[0][1](context);
          const { page } = context;
          const project_id = (await page.call("workspace_snapshot")).application
            .project.id;
          const current = await page.call("translation_state", { project_id });
          await page.call("translation_save", {
            project_id,
            revision: current.revision,
            values: { ...current.options, include_images: false },
          });
        },
      ],
      orchestratedSetup,
      orchestratedWrite("--complete", "--miss", `Map001${missedLine}`),
      ...assistantQa,
      [
        "The Playtest tab reads the play the game could not have as skipped, the final check ended, as Progress does",
        async ({ page, state }) => {
          // The fixture game has no engine scripts to play, and its report
          // names no crash, so the final check settled without a play.
          await page.click("Playtest");
          await until(
            "the Playtest tab to read Skipped, ending the final check",
            async () => {
              const shown = await playtestPanel(page);
              if (
                shown?.state === "skipped" &&
                shown.description.includes("final check ends without a play")
              )
                return true;
              // The timeout names what it read last.
              throw new Error(`It reads ${JSON.stringify(shown)}.`);
            },
          );
          await page.shot(
            path.join(state.work, "logs", "playtest-skipped.png"),
          );
          await page.click("Progress");
        },
      ],
      [
        "The assistant looks at the finished build: a blank picture is a fact Progress does not show, and a word in its title alone is not read",
        async ({ page, state }) => {
          const title = "Stand-in game v1.0 | TL: DazedAnon";
          const look = async (window) => {
            standInWindow(state, window);
            return launchCheck(
              page,
              state,
              "--step",
              "final",
              "--text",
              title,
              "--text",
              "New Game",
            );
          };
          let saw = await look({ title, picture: "blank" });
          if (saw.status !== "Blank picture")
            throw new Error(`A blank picture: ${JSON.stringify(saw)}`);
          await showsNoLook(page);
          await page.shot(path.join(state.work, "logs", "launch-final.png"));
          saw = await look({ title });
          if (saw.status !== "A window drew" || saw.unread.length !== 2)
            throw new Error(`Not read yet: ${JSON.stringify(saw)}`);
          saw = await launchStep(page, state, "final", "--looked", "New Game");
          if (saw.status !== "Translation seen" || saw.unread.join() !== title)
            throw new Error(`The words read: ${JSON.stringify(saw)}`);
          await showsNoLook(page);
        },
      ],
      [
        "The patch worker packages the patch, whose record and Progress say nothing of the look, and gives tool feedback last; orchestrate says the translation is delivered",
        async ({ page, state }) => {
          const { reply } = await orchestrator(page, state);
          if (reply.phase !== null)
            throw new Error(`orchestrate names ${reply.phase}: ${reply.next}`);
          await packaged(page);
          await page.waitText("Patch ZIP\nDone");
          await showsNoLook(page);
          await page.shot(path.join(state.work, "logs", "launch-packaged.png"));
        },
      ],
      [
        "Progress shows the tool feedback under the patch to copy, view and save",
        async ({ page, state }) => {
          await page.waitText("Patch ZIP\nDone");
          await toolFeedbackShown(
            page,
            state,
            "Assistant-led",
            (await helper(page, state, "feedback")).saved,
          );
        },
      ],
      [
        "Progress shows the patch; Release builds a clean game ZIP and the patch ZIP, which holds QA's correction",
        async ({ page, state }) => {
          await page.waitText("Patch ZIP\nDone");
          await page.locate("Open folder");
          await page.click("Release");
          const [folder, name] = await page.evaluate(
            `[document.querySelector("[aria-label='Save in']").value, document.querySelector(".guided-package-fields input").value]`,
          );
          // Progress showed the assistant's patch, so each ZIP's own file
          // says its build is done. While it builds, its busy button is the
          // one sign of that, with no "Running" beside it.
          const built = async (archive, kind) => {
            let doubled = false;
            await until(
              `the ${kind} ZIP`,
              async () => {
                doubled ||= await page.evaluate(
                  `!!document.querySelector(".action-bar .action-control:has(> [aria-busy]) .job-status-state")`,
                );
                return (
                  fs.existsSync(path.join(folder, archive)) &&
                  !(await page.call("workspace_snapshot")).application
                    .running &&
                  (await page.text()).includes(`Last saved ${kind} ZIP\nDone`)
                );
              },
              5 * 60_000,
            );
            if (doubled)
              throw new Error(
                `The ${kind} ZIP's build showed its state beside its busy button.`,
              );
          };
          await page.click("Build clean game ZIP");
          await built(name, "game");
          const actors = path.join(
            contentFolder([], state.game),
            "data/Actors.json",
          );
          const written = fs.readFileSync(actors);
          const game = new Map(
            [...entries(fs.readFileSync(path.join(folder, name)))].map(
              (entry) => [entry.path, entry.data],
            ),
          );
          const top = name.replace(/\.zip$/, "");
          if (!game.get(`${top}/data/Actors.json`)?.equals(written))
            throw new Error(
              "The clean game ZIP lacks the translated Actors.json.",
            );
          const own = [...game.keys()].filter((entry) =>
            entry.startsWith(`${top}/.`),
          );
          if (own.length)
            throw new Error(`The clean game ZIP holds ${own.join(", ")}.`);
          await page.click(/^Patch ZIP/);
          const patchName = await page.evaluate(
            `document.querySelector(".guided-package-fields input").value`,
          );
          await page.click("Review & build patch ZIP");
          await page.click(/^(Replace & build|Build) patch ZIP$/);
          await built(patchName, "patch");
          const patch = new Map(
            [...entries(fs.readFileSync(path.join(folder, patchName)))].map(
              (entry) => [entry.path, entry.data],
            ),
          );
          if (!patch.get("data/Actors.json")?.equals(written))
            throw new Error("The patch ZIP lacks the translated Actors.json.");
          // Nor does the patch hold DazedTL's files, the tool feedback the
          // assistant saved before it was built among them.
          const tools = [...patch.keys()].filter((entry) =>
            entry.startsWith(".dazedtl/"),
          );
          if (tools.length)
            throw new Error(`The patch ZIP holds ${tools.join(", ")}.`);
          const corrected = [...patch].filter(
            ([entry, data]) =>
              entry.endsWith(".json") && data.includes(qaCorrection),
          );
          if (
            !corrected.length ||
            corrected.some(
              ([entry, data]) =>
                !data.equals(fs.readFileSync(path.join(state.game, entry))),
            )
          )
            throw new Error("The patch ZIP lacks Text QA's correction.");
          // The line QA sent back to extraction, as the game holds it.
          const map = patch.get("data/Map001.json");
          const shown = JSON.parse(map || "{}")
            .events?.[1]?.pages[0].list.filter(
              (command) => command.code === 401,
            )
            .map((command) => command.parameters[0]);
          if (
            !map?.equals(
              fs.readFileSync(
                path.join(contentFolder([], state.game), "data/Map001.json"),
              ),
            ) ||
            !shown.length ||
            shown.some((line) => /[぀-ヿ一-鿿]/.test(line))
          )
            throw new Error(
              "The patch ZIP lacks the line Text QA counted never translated.",
            );
          console.log(
            `\n  Clean game ZIP: ${game.size} entries; patch ZIP: ${patch.size}`,
          );
        },
      ],
    ],
  },
  "assistant-written": {
    description:
      "An Assistant-led project the assistant translated whole and wrote into the game, its choice labels and help markers kept in Japanese, its lines of punctuation alone written in English form without a request, and its actor's codes shown to it as her name and written back as codes.",
    game: "choice-help+unsent-lines+name-codes",
    steps: () => [
      assistantLed[0],
      orchestratedSetup,
      orchestratedWrite(),
      unsentWritten,
      nameCodesWritten,
    ],
  },
  "assistant-hook-probes": {
    description:
      "An Assistant-led project on the Unity game, its patch a BepInEx plugin: the assistant translates all the text and builds the plugin's store with the quest reward line the game fills in kept whole, as Labyrinth City Asylum's builder did. The patch is packaged with its probes not run, not answered, with a line that is not clean, with a result out of date, every line clean once the stand-in game's self-test answers on a launch check's start, which the look reports, and a damaged result, each kept in its record and told to the assistant as its fact, which no screen shows.",
    game: "unity",
    steps: () => [
      [
        "The game's program is the stand-in window",
        ({ state }) => {
          run(
            state,
            "scripts/testkit/standin_game.py",
            "--install",
            state.game,
            "--name",
            "Fixture.exe",
          );
        },
      ],
      [
        "Open the game Assistant-led, the assistant translating, without image text or GameUpdate, with Text QA's checks only",
        async (context) => {
          await assistantLed[0][1](context);
          const { page } = context;
          const project_id = (await page.call("workspace_snapshot")).application
            .project.id;
          const current = await page.call("translation_state", { project_id });
          // The packaged patch is what it checks, so the assistant reports
          // QA complete with no review, which the review on would refuse.
          await page.call("translation_save", {
            project_id,
            revision: current.revision,
            values: {
              ...current.options,
              include_images: false,
              install_gameupdate: false,
              text_qa: "checks",
            },
          });
        },
      ],
      assistantLed[1],
      [
        "The assistant translates all the text and builds the plugin's store, the reward line kept whole",
        async ({ page, state }) => {
          await assistant(page, state, "organize", "--complete");
          const run = JSON.parse(await assistant(page, state, "translate"));
          if (run.status !== "complete")
            throw new Error(
              `Run ${run.id}: ${run.status}, ${run.message || ""}`,
            );
          await assistant(page, state, "write", "--whole-keys");
          await openProgress(page);
        },
      ],
      [
        "The patch packages with its probes not run, and before the game answered them",
        async ({ page, state }) => {
          await probesPackaged(page, state, "Not run");
          const { probe, refused } = JSON.parse(
            await assistant(page, state, "hook-probes", "--unanswered"),
          );
          console.log(`\n  Probe: ${JSON.stringify(probe)}\n  ${refused}`);
          if (probe !== "クエストクリア！\r\n報酬101ゴールドをもらった。")
            throw new Error("The probe doesn't fill the reward's amount.");
          const { reason } = await probesPackaged(
            page,
            state,
            "Could not be judged",
          );
          if (reason !== "The game has not answered yet.")
            throw new Error(`The reason: ${reason}`);
        },
      ],
      [
        "The self-test misses the filled reward line: --check and the state name it, and the patch packages",
        async ({ page, state }) => {
          const { check } = JSON.parse(
            await assistant(page, state, "hook-probes"),
          );
          console.log(`\n  Check: ${JSON.stringify(check.problems)}`);
          if (
            check.unclean !== 1 ||
            check.problems[0].unit !== "level97/reward" ||
            !check.next.includes("report plainly")
          )
            throw new Error("--check doesn't name the reward line alone.");
          const { problems } = await probesPackaged(
            page,
            state,
            `1 of ${check.lines} lines not translated cleanly, such as “クエストクリア！ 報酬{0}ゴールドをもらった。”`,
          );
          if (JSON.stringify(problems) !== JSON.stringify(check.problems))
            throw new Error("The state doesn't name the line --check named.");
        },
      ],
      [
        "Release and its patch review show nothing of it",
        async ({ page, state }) => {
          await page.click("Release");
          await page.click(/^Patch ZIP/);
          await page.click("Review & build patch ZIP");
          await page.waitText("For the matching original game");
          if (probeFacts.test(await page.text()))
            throw new Error("Release shows the probes.");
          await page.shot(path.join(state.work, "logs", "probes-release.png"));
          await page.click("Cancel");
          await page.click("Progress");
        },
      ],
      [
        "Stored as a pattern, the result is out of date and the patch packages; the game's self-test answers on a launch check's start, which the look reports, and every line is clean",
        async ({ page, state }) => {
          await assistant(page, state, "write");
          await probesPackaged(
            page,
            state,
            "Out of date: the text or the plugin changed",
          );
          // A look starts the game as its player does, so its self-test
          // answers then, as on any start.
          const staged = ".dazedtl/len-method/work/standin-answers.jsonl";
          const { results } = JSON.parse(
            await assistant(page, state, "hook-probes", "--staged", staged),
          );
          standInWindow(state, { title: "Fixture", copies: [staged, results] });
          const saw = await launchStep(
            page,
            state,
            "final",
            "--text",
            "Welcome",
          );
          console.log(`\n  ${saw.status}: ${saw.summary}`);
          const { listed, written, answered } = saw.probes ?? {};
          if (!written || !listed || answered !== listed)
            throw new Error(
              `Not answered on the start: ${JSON.stringify(saw)}`,
            );
          fs.rmSync(path.join(state.game, "standin-window.json"));
          const check = await helper(page, state, "hook-probes", "--check");
          if (check.unclean)
            throw new Error(`Not clean: ${JSON.stringify(check.problems)}`);
          await probesPackaged(
            page,
            state,
            `All ${check.lines} lines translated cleanly`,
          );
        },
      ],
      [
        "A result written by hand or damaged is none, and the patch packages",
        async ({ page, state }) => {
          const project = (await page.call("workspace_snapshot")).application
            .project.id;
          const record = path.join(
            state.profile,
            "workspace/translation/projects",
            project,
            "hook-probes.json",
          );
          const kept = fs.readFileSync(record, "utf8");
          fs.writeFileSync(
            record,
            JSON.stringify({ ...JSON.parse(kept), kept: "＜＞" }),
          );
          const { reason } = await probesPackaged(
            page,
            state,
            "Could not be judged",
          );
          if (reason !== "Its saved result can't be read.")
            throw new Error(`The reason: ${reason}`);
          fs.writeFileSync(record, kept);
          await probesPackaged(page, state, "All 3 lines translated cleanly");
        },
      ],
    ],
  },
  "launch-checked": {
    description:
      "An Assistant-led project whose game's program is the stand-in window (standin_game): the helper's launch-check starts it the way a double-click does on this system, reads its window's title and a drawn picture, saves the picture in the game folder and closes the game. A second check starts it again and replaces the first, and --report prints that check without starting the game. Asked twice for the untouched game, the second answer comes from the first look's record and starts nothing; --again starts it once more, and a third look does not start. A look still at work then gives way to the assistant's census and to the starting prompt, its game closed first, printing why it saw nothing, and Progress shows nothing of it at work or stopped.",
    steps: () => [
      standInGame,
      assistantLed[0],
      [
        "launch-check starts the game, reads its window and closes it",
        async ({ page, state }) => {
          const check = await launchCheck(page, state);
          console.log(`\n  ${check.summary}`);
          if (
            check.outcome !== "seen" ||
            check.window.caption !== "Stand-in game" ||
            check.picture.blank ||
            !check.current
          )
            throw new Error(`Not a drawn window: ${JSON.stringify(check)}`);
          const capture = path.join(state.game, check.capture);
          if (!fs.statSync(capture).size)
            throw new Error("The picture was not saved.");
          fs.copyFileSync(
            capture,
            path.join(state.work, "logs", "launch-check.png"),
          );
        },
      ],
      [
        "A second check starts the game again and replaces the first",
        async ({ page, state }) => {
          standInWindow(state, { title: "Stand-in game, again" });
          // A game the first check left running would refuse this one.
          const check = await launchCheck(page, state);
          if (
            check.outcome !== "seen" ||
            check.window.caption !== "Stand-in game, again"
          )
            throw new Error(`Not a second check: ${JSON.stringify(check)}`);
        },
      ],
      [
        "--report prints the last check without starting the game",
        async ({ page, state }) => {
          fs.rmSync(path.join(state.game, "standin-window.json"));
          const { check } = await launchCheck(page, state, "--report");
          if (check.window.caption !== "Stand-in game, again" || !check.current)
            throw new Error(`Not the last check: ${JSON.stringify(check)}`);
        },
      ],
      [
        "Asked again while the game is unchanged, the untouched game's record answers and nothing starts; --again starts it, twice at most",
        async ({ page, state }) => {
          standInWindow(state, { title: "Stand-in game, untouched" });
          let saw = await launchStep(page, state, "untouched");
          if (saw.status !== "A window drew" || saw.recorded)
            throw new Error(`Not a look: ${JSON.stringify(saw)}`);
          standInWindow(state, { title: "Stand-in game, started" });
          saw = await launchStep(page, state, "untouched");
          console.log(`\n  ${saw.next}`);
          if (
            saw.recorded?.why !== "unchanged" ||
            saw.status !== "A window drew"
          )
            throw new Error(`Not the record: ${JSON.stringify(saw)}`);
          const { check } = await launchCheck(page, state, "--report");
          if (check.window.caption !== "Stand-in game, untouched")
            throw new Error(`A game started: ${JSON.stringify(check)}`);
          saw = await launchStep(page, state, "untouched", "--again");
          if (saw.recorded || saw.window.caption !== "Stand-in game, started")
            throw new Error(`Not a look again: ${JSON.stringify(saw)}`);
          saw = await launchStep(page, state, "untouched", "--again");
          console.log(`  ${saw.next}`);
          if (saw.recorded?.why !== "limit")
            throw new Error(`A third look: ${JSON.stringify(saw)}`);
        },
      ],
      [
        "A running look gives way to the assistant's operation and to the starting prompt, which go ahead at once, its game closed first: it prints why it saw nothing, Progress shows nothing of it, and Copy starting prompt is never held",
        async ({ page, state }) => {
          const final = ["--step", "final", "--text", "New Game"];
          let { project_id, printed } = await looking(page, state, ...final);
          const working = async () =>
            (await page.call("translation_state", { project_id })).active;
          if (await working()) throw new Error("A look holds the project.");
          const started = Date.now();
          runPython([...helperCommand(state, project_id), "census"]);
          const saw = await gaveWay(printed);
          const seconds = ((Date.now() - started) / 1000).toFixed(1);
          console.log(
            `\n  The census started ${seconds} s later. ${saw.summary}`,
          );
          await until("the census to end", async () => !(await working()));
          await openProgress(page);
          await page.waitText("Assistant task");
          await showsNoLook(page);
          ({ printed } = await looking(page, state, ...final));
          await showsNoLook(page);
          await until(
            "Copy starting prompt to be enabled while the look runs",
            () => page.locate("Copy starting prompt"),
            5000,
          );
          await page.shot(path.join(state.work, "logs", "look-running.png"));
          // What copying the starting prompt runs, without the clipboard.
          await page.call("translation_prepare", { project_id });
          await gaveWay(printed);
          const [stopped] = (await launchSteps(page)).steps.slice(-1);
          if (!stopped.summary.includes("stopped before it saw anything"))
            throw new Error(`No note of the stop: ${JSON.stringify(stopped)}`);
          await showsNoLook(page);
          await page.shot(path.join(state.work, "logs", "look-stopped.png"));
          fs.rmSync(path.join(state.game, "standin-window.json"));
        },
      ],
    ],
  },
  "guided-launch-check": {
    description:
      "A Guided project whose game's program is the stand-in window: the assistant follows the copied names & glossary task, whose first step runs the launch check its LAUNCH names on the untouched game and records what it read. Translated, Release shows nothing of a look, and opening it and building a patch start no game; Text QA's task has its assistant look at the finished build, which Release does not show at work or after, read a named word in its picture (Translation seen) and name another it does not see (Translation not shown). The problem it reports and could not fix shows above the patch in its words with the picture, a build goes on beside it, and it goes once taken back or the build changes. A look that started the game and took no picture, and one that could not look with the game already open, show nothing. On Linux and Windows, with a hidden way stood in that cannot start and the real screen locked, a look gives the assistant each way's reason, which the user sees as its report, and with the real screen on it looks there, naming the real screen and why the hidden way did not.",
    steps: () => [
      open,
      ...setup,
      standInGame,
      [
        "The assistant takes the setup task's first look at the untouched game, with the command the task names",
        async ({ page, state }) => {
          await page.click("2Context");
          // The task's worker reads its text through the line the copy gives.
          const { text: task } = await taskWorker(
            page,
            state,
            await copyTask(page, state, "Copy names & glossary task"),
          );
          if (!task.includes("LAUNCH --step untouched"))
            throw new Error("The setup task has no first look to take.");
          const shell = (...args) => taskLaunch(task, ...args);
          const saw = shell("--step", "untouched");
          console.log(`\n  ${saw.status}: ${saw.summary}`);
          if (saw.status !== "A window drew")
            throw new Error(`No window drew: ${JSON.stringify(saw)}`);
          // The stand-in draws bands of colour and no text to read.
          const read = shell("--step", "untouched", "--looked");
          console.log(`  ${read.next}`);
          const untouched = (await launchSteps(page))?.steps.find(
            (step) => step.step === "untouched",
          );
          if (untouched?.state !== "drew" || !untouched.picture)
            throw new Error(
              `The untouched look is not recorded: ${JSON.stringify(untouched)}`,
            );
        },
      ],
      ...translateAll,
      [
        "Release shows nothing of a look, and opening it and building a patch start no game",
        async ({ page, state }) => {
          const before = await looks(page);
          await page.click(/^5Release/);
          await page.click(/^Patch ZIP/);
          await page.click("Review & build patch ZIP");
          await page.click("Build patch ZIP");
          await page.waitText("Last saved patch ZIP");
          await page.idle();
          await page.waitText("Matches the game");
          await showsNoLook(page);
          if ((await looks(page)) !== before)
            throw new Error("Opening Release or building started the game.");
          await page.shot(
            path.join(state.work, "logs", "release-all-well.png"),
          );
        },
      ],
      [
        "Text QA's task has its assistant look at the finished build, which Release shows neither at work nor after; it reads a named word in the picture and names another it does not see",
        async ({ page, state }) => {
          await helper(page, state, "qa", "--prepare");
          const project_id = (await page.call("workspace_snapshot")).application
            .project.id;
          const { text } = await page.call("guided_skill", {
            project_id,
            name: "qa",
          });
          if (!text.includes('LAUNCH --step final --problem "<sentence>"'))
            throw new Error("The task does not say how to tell the user.");
          // PowerShell's command on Windows quotes its words, so the command
          // is matched by name, not by how it ends.
          const launch = /LAUNCH (?:stands )?for `([^`]+)`/.exec(text)?.[1];
          if (!launch?.includes("launch-check"))
            throw new Error("The task names no launch check.");
          // A window that comes late keeps the look at work for a while.
          const { printed } = await lookingFor(
            8,
            page,
            state,
            "--step",
            "final",
            "--text",
            "New Game",
          );
          await showsNoLook(page);
          await page.shot(path.join(state.work, "logs", "release-looking.png"));
          const saw = await printed;
          if (saw.status !== "A window drew")
            throw new Error(`No window drew: ${JSON.stringify(saw)}`);
          fs.rmSync(path.join(state.game, "standin-window.json"));
          finishedLook(text, "--looked", "'New Game'");
          if ((await launchSteps(page)).steps.at(-1).state !== "seen")
            throw new Error("The word read is not recorded.");
          await showsNoLook(page);
          finishedLook(text, "--text", "'Continue'");
          finishedLook(text, "--looked");
          if ((await launchSteps(page)).steps.at(-1).state !== "not-shown")
            throw new Error("The word not seen is not recorded.");
          await showsNoLook(page);
        },
      ],
      [
        "A problem the assistant could not fix shows above the patch in its words with the picture, a build goes on beside it, and it goes once taken back or the build changes",
        async ({ page, state }) => {
          const said =
            "The title screen still shows its menu in Japanese (ニューゲーム, コンティニュー): the TitleCommandWindow plugin draws it from its own parameters, which this build leaves untranslated. Translate that plugin's parameters in Plugin files, then build the patch again.";
          await reportProblem(page, state, said);
          await page.waitText(problemLine(said));
          await showsNoLook(page);
          await page.shot(path.join(state.work, "logs", "release-problem.png"));
          await seesPicture(page, state, "release-problem-picture.png");
          // A build goes on beside it, and leaves it: the files are as they were.
          await page.click("Review & build patch ZIP");
          await page.click("Replace & build patch ZIP");
          await page.idle();
          await page.waitText("Matches the game");
          await page.waitText(problemLine(said));
          await reportProblem(page, state, "");
          await problemGone(page);
          await reportProblem(page, state, said);
          await page.waitText(problemLine(said));
          fs.appendFileSync(path.join(state.game, "data/MapInfos.json"), "\n");
          await problemGone(page);
          await showsNoLook(page);
        },
      ],
      [
        "A look that started the game and took no picture, and one that could not look with the game already open, show nothing: the assistant is told each fact",
        async ({ page, state }) => {
          standInWindow(state, { hidden: true });
          let saw = await launchStep(page, state, "final");
          if (
            saw.status !== "Started, no picture" ||
            !saw.start?.ran ||
            !saw.summary.includes("It ran for")
          )
            throw new Error(`No start's facts: ${JSON.stringify(saw)}`);
          await showsNoLook(page);
          const open = await openByHand(state);
          try {
            saw = await launchStep(page, state, "final");
            if (
              saw.status !== "Could not look" ||
              !saw.next.includes("--problem")
            )
              throw new Error(
                `Not a look that could not look: ${JSON.stringify(saw)}`,
              );
            await showsNoLook(page);
            await page.shot(
              path.join(state.work, "logs", "release-could-not-look.png"),
            );
          } finally {
            open.kill();
          }
          fs.rmSync(path.join(state.game, "standin-window.json"));
        },
      ],
      twoWays(
        async (page) => {
          await page.click("Translation");
          await page.click(/^5Release/);
        },
        (state) =>
          fs.appendFileSync(path.join(state.game, "data/MapInfos.json"), "\n"),
      ),
      projectShowsNoLook,
    ],
  },
  "look-yields": {
    description:
      "A Guided project whose game's program is the stand-in window, slow to show, its database translated: while the helper's launch-check looks at the game, the user applies the database on screen, which goes ahead at once, the look's game closed first, and the look prints that it was stopped for other work and saw nothing.",
    steps: () => [
      open,
      ...setup,
      standInGame,
      [
        "While a look runs, the user applies the translated database: nothing shows the app busy, Apply writes the game's files, and the look gave way, its game closed first",
        async ({ page, state }) => {
          await page.click("3Translate");
          await translateTask(page, "Database files", { failed: true });
          const { printed } = await looking(page, state);
          if ((await page.call("workspace_snapshot")).application.running)
            throw new Error("A look shows the app as busy.");
          await page.shot(path.join(state.work, "logs", "look-running.png"));
          await applyTask(page, "Database files");
          const saw = await gaveWay(printed);
          console.log(`\n  ${saw.summary}`);
          fs.rmSync(path.join(state.game, "standin-window.json"));
        },
      ],
    ],
  },
  "assistant-launch-gate": {
    description:
      "An Assistant-led Live API project whose game's program is the stand-in window: the untouched game draws nothing, the canary's window is hidden as behind a locked screen, which reads as a start with no picture and what the start showed, and then shows a Japanese title and picture, each reported as its fact while the estimate is approved and translates the game and Progress shows neither look; asked again with its files unchanged, the canary answers from its record until --again looks. Then the patch is packaged with no look and beside a look that started the game and took no picture, a game that does not start, a blank picture, a window that drew and closed, and one in which no named word was read, each the assistant's fact that Progress never shows, the third look at the same build starting nothing until the build changes. The problem the assistant reports and could not fix shows above the patch in its words with the picture, packaging goes on beside it, and it goes once taken back or the build changes. On Linux and Windows, with a hidden way stood in that cannot start and the real screen locked, a look gives the assistant each way's reason, which the user sees as its report, and with the real screen on it looks there, naming the real screen and why the hidden way did not.",
    steps: () => [
      standInGame,
      [
        "Open the game Assistant-led for Live API with Text QA's checks only, the stand-in connected, its window drawn blank",
        async (context) => {
          standInWindow(context.state, { title: "聖女", picture: "blank" });
          await reorganized[0][1](context);
          const { page } = context;
          const project_id = (await page.call("workspace_snapshot")).application
            .project.id;
          const current = await page.call("translation_state", { project_id });
          await page.call("translation_save", {
            project_id,
            revision: current.revision,
            values: {
              ...current.options,
              include_images: false,
              text_qa: "checks",
            },
          });
          await page.call("translation_prepare", { project_id });
        },
      ],
      [
        "The untouched game draws nothing: the assistant is told the fact and to go on, and Progress shows nothing of it",
        async ({ page, state }) => {
          const saw = await launchStep(page, state, "untouched");
          console.log(`\n  ${saw.status}: ${saw.summary}`);
          if (saw.status !== "Blank picture" || !saw.next.includes("go on"))
            throw new Error(`Not a blank picture: ${JSON.stringify(saw)}`);
          await openProgress(page);
          await page.waitText("Assistant task");
          if ((await page.text()).includes("Launch check"))
            throw new Error("Progress shows an early look.");
        },
      ],
      assistantLed[1],
      [
        "The assistant organizes all the text; nothing shows the canary's window, as behind a locked screen, so the look reports what its start showed, and the estimate can be approved",
        async ({ page, state }) => {
          const texts = ["--text", "Saint DazedTL", "--text", "New Game"];
          standInWindow(state, { title: "聖女", hidden: true });
          const saw = await launchStep(page, state, "canary", ...texts);
          console.log(`\n  ${saw.status}: ${saw.summary}`);
          // Tried two ways, each one's summary says why it saw nothing.
          const unseen =
            saw.hidden || saw.tried?.every((entry) => entry.hidden);
          if (
            saw.status !== "Started, no picture" ||
            !unseen ||
            !saw.start?.ran ||
            saw.window?.caption !== "聖女"
          )
            throw new Error(
              `Not a start with no picture: ${JSON.stringify(saw)}`,
            );
          await assistant(page, state, "organize", "--complete");
          await page.waitText("Approve and start Live");
        },
      ],
      [
        "The canary shows the Japanese title and no named word; the run is approved all the same and translates the game",
        async ({ page, state }) => {
          standInWindow(state, { title: "聖女" });
          let saw = await launchStep(page, state, "canary");
          if (saw.status !== "A window drew" || saw.unread.length !== 2)
            throw new Error(`Not unread: ${JSON.stringify(saw)}`);
          saw = await launchStep(
            page,
            state,
            "canary",
            "--looked",
            "はじめから",
          );
          if (saw.status !== "Translation not shown")
            throw new Error(`Japanese read as English: ${JSON.stringify(saw)}`);
          await page.click("Approve and start Live");
          const run = await until(
            "the Live run to end",
            async () => {
              const job = await organizedRun(page, state);
              return (
                ["complete", "failed", "uncertain"].includes(job.status) && job
              );
            },
            5 * 60_000,
          );
          if (run.status !== "complete")
            throw new Error(`Run ${run.id}: ${run.status}, ${run.message}`);
        },
      ],
      [
        "Set right, the canary's translation is seen once the assistant looks again and reads it in the picture",
        async ({ page, state }) => {
          standInWindow(state, { title: "Saint DazedTL" });
          // Its files are as they were, so only --again starts the game.
          let saw = await launchStep(page, state, "canary");
          if (saw.recorded?.why !== "unchanged")
            throw new Error(`Not the record: ${JSON.stringify(saw)}`);
          saw = await launchStep(page, state, "canary", "--again");
          if (saw.status !== "A window drew" || saw.unread.length !== 2)
            throw new Error(`The title alone: ${JSON.stringify(saw)}`);
          saw = await launchStep(page, state, "canary", "--looked", "New Game");
          if (saw.status !== "Translation seen")
            throw new Error(`Not seen: ${JSON.stringify(saw)}`);
          const { steps } = await launchSteps(page);
          const told = steps.map((step) => `${step.step} ${step.state}`).join();
          if (told !== "untouched blank,canary seen,final not-looked")
            throw new Error(`The looks as the assistant reads them: ${told}`);
        },
      ],
      [
        "The assistant writes the translation, runs QA's checks and packages the patch with no look at the build, of which Progress shows nothing",
        async ({ page, state }) => {
          await assistant(page, state, "write");
          await assistant(page, state, "checks-only");
          await packages(page, state);
          await page.waitText("Patch ZIP\nDone");
          await showsNoLook(page);
          await page.shot(path.join(state.work, "logs", "launch-none.png"));
        },
      ],
      [
        "Packaging goes ahead beside each bad look at the finished build, the assistant's fact that Progress never shows; the third look at the same build starts nothing until the build changes",
        async ({ page, state }) => {
          const texts = ["--text", "Saint DazedTL", "--text", "New Game"];
          const title = "Saint DazedTL";
          /** @type {[string, object][]} */
          const bad = [
            ["Started, no picture", { title, hidden: true }],
            ["Did not start", { title }],
            ["Blank picture", { title, picture: "blank" }],
            ["A window drew, then closed", { title, closes: 3 }],
            ["A window drew", { title }],
          ];
          // A file nothing can run in the game's place.
          const program = path.join(state.game, "Game.exe");
          const standIn = fs.readFileSync(program);
          const map = path.join(
            contentFolder([], state.game),
            "data/Map001.json",
          );
          for (const [status, window] of bad) {
            standInWindow(state, window);
            if (status === "Did not start") fs.writeFileSync(program, "GIF89a");
            let saw = await launchStep(
              page,
              state,
              "final",
              ...texts,
              "--again",
            );
            if (status === "Did not start") fs.writeFileSync(program, standIn);
            if (saw.recorded) {
              // Past two looks at the same build DazedTL starts none, until
              // a fix changes the build, which QA's checks then cover again.
              console.log(`\n  ${saw.next}`);
              if (saw.recorded.why !== "limit" || saw.next.includes("own look"))
                throw new Error(`Not the limit: ${JSON.stringify(saw)}`);
              fs.appendFileSync(map, "\n");
              await assistant(page, state, "checks-only");
              saw = await launchStep(page, state, "final", ...texts);
            }
            console.log(`\n  ${saw.status}: ${saw.summary}`);
            if (saw.status !== status)
              throw new Error(`Not “${status}”: ${JSON.stringify(saw)}`);
            if (status === "Started, no picture") await packages(page, state);
            await showsNoLook(page);
          }
          const saw = await launchStep(page, state, "final", "--looked");
          if (saw.status !== "Translation not shown")
            throw new Error(`No named word read: ${JSON.stringify(saw)}`);
          await packages(page, state);
          await page.waitText("Patch ZIP\nDone");
          await showsNoLook(page);
          await page.shot(path.join(state.work, "logs", "launch-unseen.png"));
        },
      ],
      [
        "The problem the assistant reports and could not fix shows above the patch in its words with the picture, packaging goes on beside it, and it goes once taken back or the build changes",
        async ({ page, state }) => {
          const said =
            "The game closes about two seconds after its window opens, on the hidden display and on the real screen, while the untouched game ran fine. I undid my change to the two plugins I edited and it still closes, so I could not find the cause in the build.";
          await reportProblem(page, state, said);
          await page.waitText(problemLine(said));
          await showsNoLook(page);
          await page.shot(
            path.join(state.work, "logs", "progress-problem.png"),
          );
          await seesPicture(page, state, "progress-problem-picture.png");
          await packages(page, state);
          await page.waitText("Patch ZIP\nDone");
          await page.waitText(problemLine(said));
          await reportProblem(page, state, "");
          await problemGone(page);
          await reportProblem(page, state, said);
          await page.waitText(problemLine(said));
          fs.appendFileSync(
            path.join(contentFolder([], state.game), "data/Map001.json"),
            "\n",
          );
          await problemGone(page);
          await showsNoLook(page);
        },
      ],
      twoWays(openProgress, (state) =>
        fs.appendFileSync(
          path.join(contentFolder([], state.game), "data/Map001.json"),
          "\n",
        ),
      ),
      projectShowsNoLook,
    ],
  },
  "assistant-checked": {
    description:
      "assistant-written on the TyranoScript game, which Text QA reads by its units: qa --check lists its two forest lines missing the glossary's name and its inn price's changed number; the assistant corrects two through correction receipts, answers the third and writes the game again, and no hit is open. Then qa --prepare reviews the units' scene in play order with Lili's name, Progress shows the screening, and the farewell line a scripted reviewer corrects is saved as a correction receipt, listed in the Text QA tab, written into the game, undone there and applied again.",
    game: "tyrano",
    steps: () => [
      ...assistantLed.slice(0, 2),
      assistantWrite,
      [
        "The assistant checks its translations with qa --check, corrects or answers each hit and writes the game again",
        async ({ page, state }) => {
          const { first, second } = JSON.parse(
            await assistant(page, state, "check"),
          );
          console.log(
            `\n  qa --check: ${first.open} open (${Object.entries(first.rules)
              .map(([rule, count]) => `${rule} ${count}`)
              .join(
                ", ",
              )}), then ${second.open} open and ${second.answered} answered`,
          );
          const written = fs.readFileSync(
            path.join(state.game, "data/scenario/first.ks"),
            "utf8",
          );
          for (const line of [
            "Welcome to the Elven Woods.[p]",
            "The inn costs 100 gold.[p]",
          ])
            if (!written.includes(line))
              throw new Error(`first.ks lacks the corrected line ${line}`);
        },
      ],
      unitsQa,
    ],
  },
  "assistant-updated": {
    description:
      "assistant-written, then version 1.1 brought in and applied under Checkpoints and its post-update task copied, the orchestrator's prompt in the project's mode and language pair, whose orchestrator starts at extraction and has the new text translated and written.",
    game: "choice-help",
    steps: () => [
      assistantLed[0],
      orchestratedSetup,
      orchestratedWrite(),
      ...updateGame(),
      assistantUpdate,
      [
        "The post-update task's orchestrator starts at extraction, whose worker organizes the new text; its workers translate it and write it, and an images worker looks at the new version's images",
        async ({ page, state }) => {
          const { phases, said } = await orchestrator(
            page,
            state,
            "--until",
            "checks",
            "--complete",
          );
          if (
            named(phases).join() !== "extraction,translation,injection,checks"
          )
            throw new Error(`orchestrate named ${named(phases).join(", ")}.`);
          if (!said.images?.length)
            throw new Error(
              "orchestrate started no images worker after the update.",
            );
        },
      ],
    ],
  },
  "assistant-thorough": {
    description:
      "assistant-led with Thorough investigation ticked: orchestrate gives the investigation to the orchestrator, which coordinates it from its brief itself and starts no worker for it.",
    steps: () => [
      [
        "Open the game Assistant-led with Thorough investigation ticked, the assistant translating",
        async (context) => {
          await assistantLed[0][1](context);
          const { page } = context;
          const project_id = (await page.call("workspace_snapshot")).application
            .project.id;
          const current = await page.call("translation_state", { project_id });
          await page.call("translation_save", {
            project_id,
            revision: current.revision,
            values: { ...current.options, thorough_investigation: true },
          });
          await page.call("translation_prepare", { project_id });
        },
      ],
      [
        "The orchestrator starts the preparation worker and coordinates the investigation itself",
        async ({ page, state }) => {
          const { phases, said } = await orchestrator(
            page,
            state,
            "--until",
            "extraction",
          );
          if (named(phases).join() !== "preparation,investigation,extraction")
            throw new Error(`orchestrate named ${named(phases).join(", ")}.`);
          if (said.investigation?.join() !== "coordinated itself")
            throw new Error(
              `The investigation went to ${JSON.stringify(said.investigation)}.`,
            );
        },
      ],
    ],
  },
  "lines-left": {
    description:
      "Set up in Guided steps on a game whose every map's request ends its own way, a Live run of maps and events, a speaker renamed after it, and a Live run of the database stopped while the provider holds a request: Lines says of each line a run left why, by left_reason, and of no other.",
    game: "line-fates",
    steps: () => [open, ...setup, ...linesLeft],
  },
  "lines-assistant": {
    description:
      "lines-left, then lines handed to the coding assistant from Lines: a line from its editor and a file's failed lines from the head's button join one task, which the panel above the list counts and Cancel takes back; the copied task's worker reads each in the request an Assistant only run hands its assistant, with the game's context, the glossary entries it uses and the lines before it in English, and its translations go into the game as the user's edits, a file's in one checkpoint.",
    game: "line-fates",
    steps: () => [open, ...setup, ...linesLeft, ...linesAssistant],
  },
  "lines-edited": {
    description:
      "Translated and applied on a game with a gatekeeper whose message holds codes and whose choices hold plugin conditions, then its lines edited by hand on Lines: an edit is in the game with the line breaks typed, in one checkpoint that Checkpoints undoes; a save that would break the game, or of a line that can't be edited, is refused and writes nothing; an edit that keeps Japanese is a finished line; and the edits hold through an older output applied again, Text QA's apply and narrower Line widths.",
    game: "choice-conditions+choice-help+finished-text",
    steps: () => [open, ...setup, ...translateAll, ...linesEdited],
  },
  "lines-edited-runs": {
    description:
      "The line-fates game's lines edited by hand around Live runs, each edit keeping Japanese: beside a failed run, which is then resumed, beside a run waiting for the provider and beside one stopped with a request it is not sure it sent. A save ends no run and sends nothing, a line at the provider can't be edited, and the estimate, the next Translate and Apply all treat an edited line as finished.",
    game: "line-fates",
    steps: () => [open, ...setup, ...linesEditedRuns],
  },
  "lines-resumed": {
    description:
      "The line-fates game's maps and events translated live while the provider fails a scene, then the database translated live, then the failed run resumed once the provider answers: what the resumed run saves of the scene's maps is collected, Lines reads them translated and the next Translate sends none of their lines again.",
    game: "line-fates",
    steps: () => [open, ...setup, ...linesResumed],
  },
  "resume-removed": {
    description:
      "Set up, then the database translated live while the provider rejects every request: the failed run's Resume dialog says it keeps the run's saved model; then the connection it used is removed in Settings and added again, so the run says its connection was removed and to press Translate, offers Resume nowhere, and Translate finishes the database with the new connection.",
    steps: () => [open, ...setup, ...resumeRemoved],
  },
  "lines-edited-failed": {
    description:
      "The line-fates game's scene line edited by hand in both of its maps, then maps and events translated live while the provider fails the scene: the run started from the edited copies, and what it paid for before failing is collected, so Lines reads it translated.",
    game: "line-fates",
    steps: () => [open, ...setup, ...linesEditedFailed],
  },
  "lines-resumed-import": {
    description:
      "The line-fates game's maps and events translated live while the provider fails a scene, then a translation file imported into a map the run translated: the failed run is set aside, as its Resume would write that map over the import, and the next Translate finishes the scene and keeps the imported line.",
    game: "line-fates",
    steps: () => [open, ...setup, ...linesResumedImport],
  },
  "lines-edited-older": {
    description:
      "The line-fates game's maps and events translated live by the previous release, whose run failed with lines left, then opened in this version: two of those lines are edited by hand, each keeping Japanese, and the earlier version's run, resumed, sends what it was approved to send and saves the user's text.",
    game: "line-fates",
    from: "previous",
    upgrade: true,
    steps: () => [open, ...setup, linesEditedRuns[0].with(1, failedLive)],
    after: () => [
      ["Estimate the whole game in this version", estimateFirst],
      ...linesEditedRuns.slice(1, 3),
    ],
  },
  "lines-edited-batch": {
    description:
      "Items edited by hand around a Batch of the database on the OpenAI preset: an edit beside a waiting cost review, whose Submit Batch is then refused, a fresh estimate that asks for no edited line, a line the held Batch holds that can't be edited, before and after DazedTL is closed, and a collected Batch and an Apply that keep the edits.",
    steps: () => [open, ...setup, batch[0], ...linesEditedBatch],
  },
  "lines-edited-estimates": {
    description:
      "The whole game's estimate saved on the OpenAI preset by an earlier version that freezes the same Guided settings, as --from dev builds it, then opened in this version: the update alone leaves it current, and a Batch's cost review quotes what it counted. A line edited by hand that keeps Japanese outdates it and is never asked for: the review that quoted the line is refused its Submit Batch, and the Batch of one that never did holds what the review quoted.",
    upgrade: true,
    steps: () => [
      open,
      ...setup,
      batch[0],
      ["Estimate the whole game's cost", ({ page }) => estimateWholeGame(page)],
    ],
    after: () => linesEditedEstimates,
  },
  "lines-edited-ace": {
    description:
      "Translated and applied on the VX Ace game, then its message edited by hand on Lines: the converted file and the packed data hold the rows as typed as one checkpoint, whose undo restores every byte, and a Text QA whose only correction is of the edited line applies nothing and says the correction was left out.",
    game: "ace",
    steps: () => [open, ...setup, ...translateAll, ...linesEditedAce],
  },
  "lines-edited-update": {
    description:
      "Translated and applied, both actors' profiles edited by hand on Lines, then version 1.1 brought in, which rewords the first: its edit is dropped, which its line says, and Translate sends it, while the other profile keeps its edit through the update, the reload, the Translate and the Apply.",
    steps: () => [open, ...setup, ...translateAll, ...linesEditedUpdate],
  },
  "lines-edited-assistant": {
    description:
      "An Assistant-led Live API project on a game whose chief runs plugin commands and a script and whose sign shows a script's value, its lines edited by hand on Lines: first as an older extractor left them, without locations, so each edit waits for the assistant, which the panel at the top of Lines says, an estimate that holds one is refused at Approve, and no later Live run or Batch, each paused and resumed, is asked for one; then extracted again with locations, so the injection writes the waiting edits and each later edit, a plugin command's and a script's words included, goes straight into the game as one checkpoint, a save that would break the game's code is refused, and every edit holds through the next injection and Text QA's apply; switched to Manual and back, each method keeps its own edits; units that place a line where the game holds another leave that other line to the injection as it was; and organized again without locations, Text QA's apply leaves out its corrections of the edits the injection wrote in, a message one of whose rows is an edited unit among them.",
    game: "event-text+code-122",
    steps: () => linesEditedAssistant,
  },
  "lines-edited-manual": {
    description:
      "A Manual Live API project whose lines are edited by hand on Lines: a message with a row break typed and a choice keeping its Japanese, saved at once while an estimate waits, which Approve then refuses; a new estimate, paused and resumed, asks for neither, the export holds both for the user's own injector, and a line edited after the run joins them.",
    steps: () => linesEditedManual,
  },
  "lines-edited-assistant-ace": {
    description:
      "An Assistant-led project on the VX Ace game its orchestrator translates and writes in, then its message edited by hand on Lines with a row break typed: the converted file and the packed data hold it as one checkpoint, the accepted results give it, and the injection writes the game again unchanged.",
    game: "ace",
    steps: () => linesEditedAssistantAce,
  },
  "lines-resent": {
    description:
      "lines-left, then the provider recovers and the next Translate sends exactly the lines Lines said were left, whose reasons go.",
    game: "line-fates",
    steps: () => [open, ...setup, ...linesLeft, linesResent],
  },
  "lines-code": {
    description:
      "Translated and applied on the code-read game with its own event-text settings, then Other event text's sources turned on: Lines lists each line of game code after the command before it, from its source and apart from Maps & events' count, which no source changes; Translate sends exactly the lines it lists as left, and those the engine sends again on every run say so; a pattern taken out takes its lines with it, and a message edited by hand keeps the rest.",
    game: "code-read",
    steps: () => [open, ...setup, ...translateAll, ...linesCode],
  },
  "lines-code-upgraded": {
    description:
      "The code-read game translated and applied, Other event text's sources on, by an earlier version whose engine reads its code text by itself, as --from dev builds it, then opened in this version: every file's lines read as before, Lines lists the map's game code translated, Translate sends maps and events nothing, and Other event text only the lines the engine sends again on every run.",
    game: "code-read",
    upgrade: true,
    steps: () => [open, ...setup, ...translateAll, codeSourcesTranslated],
    after: () => linesCodeUpgraded,
  },
  "lines-code-batch": {
    description:
      "The code-read game translated and applied, then Other event text, every source on, submitted as a Batch on the OpenAI preset that the stand-in holds, by an earlier version whose engine reads its code text by itself, as --from dev builds it, then opened in this version: Lines says each line of game code is in the run, and once the provider answers, each reply lands on its own line and Apply writes them.",
    game: "code-read",
    upgrade: true,
    steps: () => [
      open,
      ...setup,
      ...translateAll,
      [
        "Turn every source of Other event text on",
        ({ page }) => codeSourcesOn(page, true),
      ],
      batch[0],
      codeBatch,
    ],
    after: () => linesCodeBatch,
  },
  "lines-left-older": {
    description:
      "The line-fates game's maps and events translated live by the previous release, each map's request ending its own way, then opened in this version: Lines says what the run's requests left of each file, of no one line, and of a map reloaded from the game that it was not sent yet.",
    game: "line-fates",
    from: "previous",
    upgrade: true,
    steps: () => [open, ...setup, linesLeft[1].with(1, liveMaps)],
    after: () => linesLeftOlder,
  },
  "lines-left-batch": {
    description:
      "The line-fates game on the OpenAI preset: a Batch of maps and events whose Live names request fails, tried again and collected with a map open in Lines, then a Batch of the database canceled with two requests answered. Lines says of each line a Batch left why, a shared request's reason on every map that asked.",
    game: "line-fates",
    steps: () => [open, ...setup, batch[0], ...linesLeftBatch],
  },
  "lines-left-api": {
    description:
      "An Assistant-led Live API project on the line-fates game: all its text organized and approved, the run failing a request, resumed into one it is not sure it sent, that one reviewed, and the rest organized and approved again into a refusal. Lines says of each line a run left why, and a line a later run translated loses its reason.",
    game: "line-fates",
    steps: () => linesLeftApi,
  },
  "lines-left-manual": {
    description:
      "The line-fates game translated Manually until the provider fails a request two maps share. Lines says of each line the run left why.",
    game: "line-fates",
    steps: () => linesLeftManual,
  },
  "lines-left-assistant": {
    description:
      "An Assistant only project whose assistant translated its first request and declined the second. Lines says the declined lines were declined.",
    steps: () => linesLeftAssistant,
  },
  "assistant-reorganized": {
    description:
      "An Assistant-led Live API project on the collapsed-line game with a long scene: all its text organized, the model switched on Progress and back, then approved and translated, each later part of the split scene sent with the English the part before it got, then a glossary entry added and the text organized again, whose estimate quotes only the lines the run kept in Japanese.",
    game: "collapsed-line+long-scene",
    steps: () => reorganized,
  },
  "batch-waiting": {
    description:
      "The database submitted as a Batch the stand-in holds at the provider; provider '{\"hold\":false}' releases it.",
    steps: () => [open, ...setup, ...batch],
  },
  "batch-import": {
    description:
      "batch-waiting, then a translation file imported beside the held Batch, before and after DazedTL is closed and opened: an import of a line in a file the Batch writes is refused and changes nothing, one of a map's line goes in, and the collected Batch keeps both.",
    steps: () => [open, ...setup, ...batch, ...importBatch],
  },
  "batch-mistral": {
    description:
      "The database translated by a Batch on the Mistral preset, which the stand-in runs as Mistral's Batch jobs: held, then collected and applied. A Batch of maps and events Mistral refuses at Submit, as on an account without billing, stops with Mistral's reason. Then a copy of the game opened Assistant-led, which starts on API Batch, recommended, and whose approved Batch on the same connection runs as Mistral jobs and completes.",
    steps: () => [open, setup[0], ...mistralBatch],
  },
  "batch-queued": {
    description:
      "batch-waiting, then a copy of the game Assistant-led whose API Batch on the same OpenAI connection, with a small Batch token allowance, waits for capacity unsent until the held Batch is released, then is sent and completes.",
    steps: () => [open, ...setup, batch[0], ...queuedBatch],
  },
  repriced: {
    description:
      "A whole-game estimate in a Guided game, then a copy Assistant-led whose API Batch estimate waits on Progress, both on the OpenAI preset, saved again as a release before a pricing fix saves them: first as counts DazedTL can't price again, which must ask to be estimated again and offer no Approve, then at three times today's price, which each must show at today's price, Approve freezing the price shown.",
    steps: () => [open, ...setup, batch[0], ...repriced],
  },
  "name-over-dots": {
    description:
      "Translated and applied by release 2.95.2, whose engine leaves a name tag over a message of dots alone, \\n<花>・・・・・・・, unwritten, then opened in this version: the map reads Applied with its line left, never Needs review, and a Batch Translate, with nothing to submit after its names, writes the name from the saved replies without sending the map's text, so Apply finishes the map.",
    game: "name-over-dots",
    // The last release whose engine left the name unwritten.
    from: "v2.95.2",
    upgrade: true,
    steps: () => [open, ...setup, batch[0], ...translateAll],
    after: () => nameOverDots,
  },
  upgraded: {
    description:
      "Translated and applied by the previous release, then opened in this version, as after an update.",
    from: "previous",
    upgrade: true,
    steps: () => [open, ...setup, ...translateAll],
  },
  paged: {
    description:
      "A long English message translated and applied, then the Line widths narrowed so it pages; the game must show every word.",
    game: "long-dialogue",
    steps: () => [open, ...setup, ...translateAll, narrowWidths],
  },
  shared: {
    description:
      "Translated and applied with Guided steps and First-line names on, exported from the Project page as a translation file whose first-row nameplate is a line apart from its speech, the speech then edited onto one long row, and imported into an untranslated copy of the game, where Translate applies it: the copy shows the same text, the nameplate on its own row.",
    game: "first-line-speaker",
    steps: () => [
      open,
      ...setup,
      ["Turn on First-line names", ({ page }) => firstLineNames(page)],
      ...translateAll,
      ...sharedFile,
    ],
  },
  manual: {
    description:
      "A game translated Manually: a stand-in for the user's own extractor writes its text into a translation file, which Text loads and a Live run translates, its own injector writes the export into the game, and the Project page imports a translation edited by hand.",
    steps: () => manualLed,
  },
  playtested: {
    description:
      "Translated and applied, then played by the release playtest, which prints what it found and finds a menu command and a status page's lines past their windows; the layout check then finds every text box, among them the entry of a glossary screen that stops the game unless opened on a glossary, a plugin's help window half the screen wide as listWidth's budget, and asked again with nothing changed opens none, then after the plugin narrows that window shows only it; and the assistant of the Line widths task sets each width from the narrowest box.",
    game: "choice-help+hud+text-boxes+glossary-screen+playable",
    steps: () => [
      open,
      ...setup,
      ...translateAll,
      playtest,
      cutText,
      textBoxes,
      guidedWidths,
    ],
  },
  "assistant-widths": {
    description:
      "An Assistant-led project on a game with text boxes of its own, set up by the assistant, which runs the layout check and saves each Line width from the narrowest box whose text is fitted to it.",
    game: "text-boxes+playable",
    steps: () => [
      ...assistantLed.slice(0, 2),
      [
        "The assistant sets each Line width from the narrowest text box the layout check found",
        async ({ page, state }) => {
          const found = JSON.parse(await assistant(page, state, "widths"));
          console.log(`\n  ${JSON.stringify(found)}`);
          if (
            found.budgets.listWidth?.box !==
            "Scene_Codex/Window_CodexHelp/listWidth"
          )
            throw new Error(
              "The narrow help window is not listWidth's budget.",
            );
        },
      ],
    ],
  },
};
