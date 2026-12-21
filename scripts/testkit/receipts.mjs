// Receipts of the end-to-end runs that finished: each scenario build or live
// test that exited 0 leaves its run, as a review record names it, and the
// files it ran on, so a landing can check that the runs its record names ran
// on what it lands, not only that its author says so ("Landing" in
// docs/development.md). They are kept in the Git directory a checkout shares
// with its worktrees, so an evaluator's runs in its author's worktree count.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { e2eOptions, scenarioOptions, testedOptions } from "./options.mjs";

const receipts = "dazedtl-runs.jsonl";

/**
 * Runs Git at `cwd` and returns its trimmed output, or throws with its error.
 * @param {string} cwd
 * @param {string[]} args
 * @param {NodeJS.ProcessEnv} [env]
 */
function git(cwd, args, env = process.env) {
  const done = spawnSync("git", args, { cwd, env, encoding: "utf8" });
  if (done.status !== 0)
    throw new Error(
      `git ${args.join(" ")}: ${(done.stderr || done.error?.message || "").trim()}`,
    );
  return done.stdout.trim();
}

/**
 * A run as a review record names it, `<scenario or live> [<option> <value>]`,
 * with only the options that change what it tests, in one order, so two
 * spellings of one run read as the same run.
 * @param {string} name a scenario, or live for the live test
 * @param {Record<string, string | undefined>} values each option given and its value
 */
function runName(name, values) {
  const options = testedOptions(name === "live" ? e2eOptions : scenarioOptions)
    .filter((option) => values[option] !== undefined)
    .sort();
  return [name, ...options.map((option) => `${option} ${values[option]}`)].join(
    " ",
  );
}

/** A run named by a review record, in runName's order. */
function sameOrder(/** @type {string} */ run) {
  const [name, ...rest] = run.trim().split(/\s+/);
  /** @type {Record<string, string>} */
  const values = {};
  for (let index = 0; index + 1 < rest.length; index += 2)
    values[rest[index]] = rest[index + 1];
  return runName(name, values);
}

/**
 * The tree of the files in the checkout at `top` as they are now, uncommitted
 * changes and new files included and ignored ones left out: the tree a
 * commit of everything would have. A copy of the checkout's index keeps Git
 * from reading every file again.
 * @param {string} top
 */
function filesTree(top) {
  const index = path.resolve(
    top,
    git(top, ["rev-parse", "--git-path", "index"]),
  );
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-run-"));
  try {
    const copy = path.join(scratch, "index");
    if (fs.existsSync(index)) fs.copyFileSync(index, copy);
    const env = { ...process.env, GIT_INDEX_FILE: copy };
    git(top, ["add", "-A"], env);
    return git(top, ["write-tree"], env);
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true });
  }
}

/** The receipts file of the checkout at `top`. */
const receiptsFile = (/** @type {string} */ top) =>
  path.join(
    path.resolve(top, git(top, ["rev-parse", "--git-common-dir"])),
    receipts,
  );

/**
 * Notes the files a run starts on; `passed` leaves its receipt once it
 * finished with exit 0. A checkout Git can't read, such as an unpacked
 * release, leaves none, and says so without failing the run.
 * @param {string} top the checkout the run tests
 * @param {string} name a scenario, or live for the live test
 * @param {Record<string, string | undefined>} values each option given and its value
 * @returns {{ passed: () => void }}
 */
export function startRun(top, name, values) {
  const run = runName(name, values);
  let tree = "";
  let file = "";
  try {
    tree = filesTree(top);
    file = receiptsFile(top);
  } catch (error) {
    console.error(
      `This run leaves no receipt for a landing: ${error instanceof Error ? error.message : String(error)}`,
    );
  }
  return {
    passed() {
      if (!tree) return;
      fs.appendFileSync(
        file,
        `${JSON.stringify({ run, tree, at: new Date().toISOString() })}\n`,
      );
    },
  };
}

/**
 * Why a landing may not count the E2E runs a review record names, or null:
 * each needs a receipt for the files of the record's `head`, the commit that
 * was checked.
 * @param {string} top the branch's checkout
 * @param {string} head the record's head, a full hash
 * @param {string[]} runs the record's e2e
 */
export function unprovenRuns(top, head, runs) {
  if (!runs.length) return null;
  const tree = git(top, ["rev-parse", `${head}^{tree}`]);
  const file = receiptsFile(top);
  const ran = new Set(
    (fs.existsSync(file) ? fs.readFileSync(file, "utf8") : "")
      .split("\n")
      .flatMap((line) => {
        try {
          const receipt = JSON.parse(line);
          return receipt.tree === tree ? [receipt.run] : [];
        } catch {
          return [];
        }
      }),
  );
  const missing = runs.filter((run) => !ran.has(sameOrder(run)));
  if (!missing.length) return null;
  return [
    `The review record names E2E runs that left no receipt for the files of its head ${head.slice(0, 7)}: ${missing.join(", ")}.`,
    "A scenario build or live test leaves one when it finishes with exit 0, for the files it ran on, uncommitted changes included, so a run before a later commit counts for none.",
    ran.size
      ? `Runs that finished on those files: ${[...ran].join(", ")}.`
      : "No run finished on those files.",
    "Run each again with the head checked out and nothing uncommitted, then land again.",
  ].join("\n");
}
