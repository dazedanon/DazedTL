// Which scenario runs CI's workflow builds, the one rule for it and the list
// the behavior tests hold the workflow to. The rule:
//
//   A scenario joins CI's matrix only when it runs a step that no other run
//   of the matrix runs on its game, and `matrixRuns` names the failure it would
//   catch. Every other scenario is in `kitOnly`: built by hand, not by CI.
//
// CI's full run builds them on Windows before each release, which waits for
// it, and release-check.mjs builds them on Linux, so the list says what each
// earns. `node scripts/testkit/ci.mjs` prints the seconds of each group of
// the matrix on Windows.
import fs from "node:fs";
import path from "node:path";
import { root } from "../dependencies.mjs";
import { scenarios } from "./scenarios.mjs";

/**
 * The scenario runs CI builds, each a scenario and the options after it: the
 * seconds it takes on Windows, the median of CI's job logs on 2026-11-29, and
 * the failure it catches.
 * @type {Record<string, { windows: number, catches: string }>}
 */
export const matrixRuns = {
  "lmstudio-plamo": {
    windows: 27,
    catches:
      "a request PLaMo's chat template can't render, or the LM Studio preset failing to connect",
  },
  "update-stopped": {
    windows: 40,
    catches:
      "an update stopped at a Git conflict that can't be continued or cancelled",
  },
  released: {
    windows: 51,
    catches:
      "an MZ game's update, retranslation, second patch ZIP or undo going wrong",
  },
  "released-ace": {
    windows: 68,
    catches:
      "a VX Ace archive update, its archive-only patch or a discarded preview going wrong",
  },
  "released-mv": {
    windows: 52,
    catches: "releasing or updating an MV game deployed in www going wrong",
  },
  "qa-done": {
    windows: 34,
    catches:
      "Text QA's correction or the assistant's tool feedback lost in Guided",
  },
  "qa-done --game ace": {
    windows: 40,
    catches: "Text QA failing on a VX Ace game",
  },
  "qa-voice": {
    windows: 44,
    catches:
      "voice items missing from Text QA, or a correction's undo and redo through the helper",
  },
  moved: {
    windows: 51,
    catches:
      "a moved or renamed game losing its project, estimates or Text QA task",
  },
  "moved-relabeled": {
    windows: 41,
    catches:
      "a moved game losing its project when an old release saved its engine as unknown",
  },
  "assistant-thorough": {
    windows: 20,
    catches:
      "an orchestrator given no thorough investigation to coordinate, or a worker started for it",
  },
  "assistant-led": {
    windows: 21,
    catches:
      "an Assistant-led run that can't continue with only its first request translated",
  },
  images: {
    windows: 207,
    catches:
      "indexing or investigating thousands of images failing or taking too long, or refused beside an approved API Batch",
  },
  "images-revised": {
    windows: 36,
    catches: "an image's revision notes or its revision task lost",
  },
  "images-released": {
    windows: 41,
    catches: "a Guided VX Ace patch that leaves out an applied picture",
  },
  "images-archived": {
    windows: 28,
    catches:
      "WOLF archive repacking, its clean ZIP or a decoded image's undo going wrong",
  },
  "images-kirikiri": {
    windows: 19,
    catches: "KiriKiri XP3 unpacking or packing failing, as on Windows before",
  },
  "assistant-checks-only": {
    windows: 69,
    catches: "an Assistant-led game that can't be released with review off",
  },
  "assistant-released": {
    windows: 153,
    catches:
      "the Assistant-led path to a patch and clean ZIP breaking anywhere",
  },
  "assistant-written": {
    windows: 49,
    catches:
      "choice labels, unsent lines or name codes damaged when the assistant writes the game",
  },
  "assistant-hook-probes": {
    windows: 44,
    catches: "Unity hook probes that find or check no text",
  },
  "launch-checked": {
    windows: 37,
    catches:
      "a launch check that can't start, read or close the game, or looks again for nothing",
  },
  "guided-launch-check": {
    windows: 73,
    catches:
      "the launch check failing in Guided's setup or Text QA task, or Release showing a look or missing the assistant's problem",
  },
  "look-yields": {
    windows: 20,
    catches: "a running look blocking what the user starts",
  },
  "assistant-launch-gate": {
    windows: 378,
    catches:
      "a launch gate outcome recorded wrong, or Progress showing a look or missing the assistant's problem",
  },
  "assistant-checked": {
    windows: 45,
    catches:
      "qa --check or Text QA by units failing on an engine Text QA can't read",
  },
  "assistant-updated": {
    windows: 51,
    catches: "an Assistant-led game's task after an update starting wrong",
  },
  "assistant-reorganized": {
    windows: 38,
    catches:
      "a split scene losing its context, or organizing again paying for lines twice",
  },
  "batch-waiting": {
    windows: 14,
    catches: "a Batch held at the provider that a running app can't follow",
  },
  "batch-queued": {
    windows: 102,
    catches: "a Batch waiting for capacity sent early, twice or never",
  },
  repriced: {
    windows: 38,
    catches:
      "an estimate saved before a pricing fix approved at its wrong price",
  },
  upgraded: {
    windows: 30,
    catches: "a project the previous release saved failing to open",
  },
  paged: { windows: 26, catches: "a long message losing words when it pages" },
  shared: {
    windows: 42,
    catches: "a translation file's export or import changing text",
  },
  manual: {
    windows: 12,
    catches: "the Manual method failing to load, translate, write or import",
  },
  playtested: {
    windows: 176,
    catches:
      "the release playtest failing to play a game, or the layout check missing a text box or opening boxes nothing changed",
  },
  "assistant-widths": {
    windows: 70,
    catches:
      "an Assistant-led assistant unable to set Line widths from the layout check's narrowest boxes",
  },
};

/**
 * The scenarios CI does not build, each with why.
 * @type {Record<string, string>}
 */
export const kitOnly = {
  fresh: "It has no steps.",
  opened: "released runs its one step on the same game.",
  "set-up": "released runs its steps on the same game.",
  translated: "released runs its steps on the same game.",
  "plugins-applied": "moved runs its steps on the same game.",
};

/** The groups of runs in `workflow`'s matrix, one a job, each run as words. */
function matrix(/** @type {string} */ workflow) {
  const block = /\n(\s+)scenarios:\n((?:\1\s+- .+\n)+)/.exec(
    workflow.replaceAll("\r\n", "\n"),
  );
  if (!block) throw new Error("CI's workflow lists no scenarios.");
  return block[2]
    .trim()
    .split("\n")
    .map((line) => {
      /** @type {string[][]} */
      const runs = [];
      let previous = "";
      for (const word of line
        .replace(/^\s*- /, "")
        .trim()
        .split(/\s+/)) {
        if (word.startsWith("--") || previous.startsWith("--"))
          runs[runs.length - 1].push(word);
        else runs.push([word]);
        previous = word;
      }
      return runs;
    });
}

/** The steps a run takes, each with the game and version it takes them on. */
function stepsOf(/** @type {string} */ run, /** @type {any} */ all) {
  const [name, ...options] = run.split(" ");
  const { game = "mz", from = "", steps } = all[name];
  const given = options.indexOf("--game");
  const on = given < 0 ? game : options[given + 1];
  return steps().map(([/** @type {string} */ label]) =>
    [on, from, label].join("\n"),
  );
}

/** What in `runs` and the lists breaks this file's rule, one line each. */
function problems(
  /** @type {string[]} */ runs,
  { all, ci, kit } = { all: scenarios, ci: matrixRuns, kit: kitOnly },
) {
  const found = [];
  const named = (/** @type {string} */ run) => run.split(" ")[0];
  const listed = new Set(Object.keys(ci).map(named));
  for (const name of Object.keys(all))
    if (listed.has(name) === Object.hasOwn(kit, name))
      found.push(
        `${name} is in ${listed.has(name) ? "both" : "neither"} of matrixRuns and kitOnly; list it in one.`,
      );
  for (const run of new Set([...runs, ...Object.keys(ci), ...Object.keys(kit)]))
    if (!Object.hasOwn(all, named(run)))
      found.push(`${run} names no scenario.`);
  for (const run of runs)
    if (!Object.hasOwn(ci, run))
      found.push(`CI's matrix runs ${run}, which matrixRuns does not list.`);
  for (const [run, { windows, catches }] of Object.entries(ci)) {
    const built = runs.filter((other) => other === run).length;
    if (built !== 1)
      found.push(
        `matrixRuns lists ${run}, which CI's matrix runs ${built} times, not once.`,
      );
    if (!catches.trim() || !(windows > 0))
      found.push(`${run} names no failure it catches, or no seconds.`);
  }
  if (found.length) return found;
  for (const run of runs) {
    const others = new Set(
      runs
        .filter((other) => other !== run)
        .flatMap((other) => stepsOf(other, all)),
    );
    if (stepsOf(run, all).every((step) => others.has(step)))
      found.push(
        `${run} runs no step that other runs in CI's matrix don't; make it kit only.`,
      );
  }
  return found;
}

/**
 * The scenario runs in `workflow`'s matrix, each a name and the options after
 * it. Throws, with each reason, when the matrix and this file's lists break
 * its rule.
 * @param {string} [workflow]
 * @param {Parameters<typeof problems>[1]} [lists]
 */
export function ciScenarios(
  workflow = fs.readFileSync(
    path.join(root, ".github/workflows/ci.yml"),
    "utf8",
  ),
  lists,
) {
  const runs = matrix(workflow).flat();
  const broken = problems(
    runs.map((run) => run.join(" ")),
    lists,
  );
  if (broken.length)
    throw new Error(
      `The scenarios CI builds (.github/workflows/ci.yml) and their lists (scripts/testkit/ci.mjs) don't agree:\n${broken.join("\n")}`,
    );
  return runs;
}

if (import.meta.main) {
  ciScenarios();
  const workflow = path.join(root, ".github/workflows/ci.yml");
  for (const group of matrix(fs.readFileSync(workflow, "utf8"))) {
    const runs = group.map((run) => run.join(" "));
    console.log(
      `${runs.reduce((sum, run) => sum + matrixRuns[run].windows, 0)} s  ${runs.join(", ")}`,
    );
  }
}
