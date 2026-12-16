// The lock that lets one landing or release at a time move dev: the ref
// refs/dazedtl/land-lock in the shared repository, pointing to a blob that
// names its holder. Git's compare-and-swap ref updates take, take over and
// release it, so two sessions can never both hold it. A holder renews it
// while it works; a lock whose process has gone, or that nobody renewed for
// 20 minutes, may be taken over. It also holds the landing rules that tools
// outside land.mjs can read, such as the Discord intake: which branches get
// an evaluation (evaluationDue), how many evaluations one landing runs and
// when a re-check is due, the finding severities, and which changes are
// platform-sensitive or change a screen.
// Run as a script, it says whether a branch gets an evaluation, for which
// risks, and whether that evaluation runs the Live check:
//   node scripts/land-lock.mjs evaluation <base> <tip>
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { setTimeout as sleep } from "node:timers/promises";
import { generated } from "./contracts.mjs";

export const lockRef = "refs/dazedtl/land-lock";
const lockAge = 20 * 60_000;
const renewEvery = 5 * 60_000;
const lockPoll = 3000;
// Longer than a landing takes, so only a wait on something slower, such as a
// holder waiting for the user, is worth telling them about.
const lockNotice = 5 * 60_000;

/**
 * @typedef {(args: string[], input?: string) => { status: number, stdout: string, stderr: string }} Git
 * @typedef {{ pid: number, pidNamespace: string | null, branch: string, worktree: string, started: string }} Holder
 * @typedef {{ blob: string, holder: Holder }} Lock
 */

/** Thrown when a live holder keeps the lock past a waiter's limit. */
export class LockBusy extends Error {}

/**
 * The exit code of land.mjs --finish and release.mjs --head when dev moved
 * past the commit they were given, so the caller makes it again from dev.
 */
export const devMoved = 3;

/** Where landed reviews are recorded, one JSON line each, in the shared Git directory. */
export const reviewLog = "dazedtl-reviews.jsonl";

/**
 * The most evaluations one landing runs: the first, and a fresh re-check
 * after each FAIL. After the last FAILs, the author stops and reports to the
 * user (the dazedtl-land skill's Evaluate step).
 */
export const maxReviews = 3;

/**
 * What an evaluation finding is: blocking, which fails the evaluation (a
 * criterion not met; something broken, unsafe or worse than before; new lint
 * or test failures; a doc or runbook step that would lead someone to a wrong
 * action). Every finding has been blocking since 2026-12-02, when what an
 * evaluator notices besides went to the bug list instead (dazedtl-land,
 * Evaluator); minor, which the author then fixed without failing the
 * evaluation, still reads in records from before.
 */
export const findingSeverities = ["blocking", "minor"];

/**
 * Whether evaluation `review` failed and its fixes still need a fresh
 * re-check before the branch lands: one of its blocking findings was fixed.
 * A blocking finding the user overruled, and a finding of an older record,
 * which has no severity, need none.
 * @param {{ review?: number, severity?: string, outcome: string }[]} findings
 * @param {number} review
 */
export const recheckDue = (findings, review) =>
  findings.some(
    (finding) =>
      finding.review === review &&
      finding.severity === "blocking" &&
      finding.outcome === "fixed",
  );

/**
 * The changed paths that make a branch change a screen or user flow, so its
 * evaluation runs the Live check in the running app: what the window draws
 * and how its actions, drafts and observed state flow (the renderer), the
 * packages and build that make it, and the Electron shell's window, menus and
 * dialogs. A backend change reaches users through these, but its logic is
 * what the criteria's checks test, so it is left out.
 */
export const screenPaths = [
  /^app\/src\//,
  /^app\/electron\//,
  /^app\/(index\.html|package(-lock)?\.json|vite\.config\.ts)$/,
];

/**
 * The paths of `changed`, relative to the repository's top, that
 * screenPaths marks; none for a branch that changes no screen or flow. The
 * generated API contracts are left out: a backend change writes them again.
 * @param {string[]} changed
 */
export const screenChanging = (changed) =>
  changed.filter(
    (file) =>
      !generated.includes(file) &&
      screenPaths.some((pattern) => pattern.test(file)),
  );

/**
 * The changed paths that make a landing platform-sensitive, so land.mjs lands
 * it only with a record naming the end-to-end tests its author ran, or why
 * none fits, since none runs on Windows before CI's full run for the next
 * release: what installs, starts and updates DazedTL, the platform layer and
 * the file and process handling that broke on one system before, game
 * updates, programs the app and assistants run, and the live test, test
 * scenarios and CI themselves.
 * Add a path when a change outside these breaks on one system alone.
 */
export const platformPaths = [
  // Setup, launching and updates.
  /^START\.(bat|command|sh)$/,
  /^scripts\/((setup|start|run-copy|update|runtimes|dependencies|files|paths|shortcuts|tar|zip)\.mjs|bootstrap\.ps1|runtimes\.lock|(node|python|mingit)-version)$/,
  /^(pyproject\.toml|app\/package(-lock)?\.json)$/,
  /^app\/electron\//,
  // The classes of files that past fixes for Windows alone touched, each
  // with an example: the platform layer and its encodings (system.py);
  // checkpoints and other Git writes in the game folder (checkpoints.py);
  // worker processes, their trees and their environment (jobs.py, manual.py);
  // paths kept project-relative (files.py); folders a task moves
  // (start_over.py); release ZIPs; VX Ace's own tools.
  /^backend\/dazedtl\/(system|storage|stdio)\.py$/,
  // A launch check's hidden display runs on KDE Plasma alone, which CI has
  // not: a change here also runs tests/test_hidden_display.py with
  // DAZEDTL_TEST_KWIN=1 on a KDE Plasma machine before it lands.
  /^backend\/dazedtl\/game_launch\//,
  /^backend\/dazedtl\/compatibility\/(checkpoint\w*|game_write|original_files|\w+_worker|images)\.py$/,
  /^backend\/dazedtl\/engine\/desktop\/backend\/(\w+_worker|\w+_environment|manual)\.py$/,
  /^backend\/dazedtl\/translation\/(jobs|ownership|helper_command|files|context_setup|start_over|release|launch_check|launch_gate)\.py$/,
  /^backend\/dazedtl\/images\/service\.py$/,
  /^backend\/dazedtl\/engine\/util\/((paths|subprocess_runner|translation_task|linux_desktop|release_package)\.py$|version_update\/|ace\/)/,
  // Game updates, and the programs and tools the app and assistants run:
  // every Python script under scripts/, the engine's and the skills'.
  /^scripts\/[^/]+\.py$/,
  /^backend\/dazedtl\/engine\/(gameupdate|scripts)\//,
  /^backend\/dazedtl\/engine\/data\/skills\/.*\.(py|ps1|bat|cmd|sh|js|mjs|cjs)$/i,
  /^backend\/dazedtl\/engine\/util\/(imagetools\/resources\.py|playtest\/run\.py|wolfdawn\/(__init__\.py|build_tools\.py|bin\/))/,
  /\.(exe|dll)$/i,
  // The live test, test scenarios and CI.
  /^scripts\/((e2e|scenario|release-check)\.mjs$|testkit\/)/,
  /^tests\/fixtures\/game-variants\//,
  /^\.github\//,
];

/**
 * The paths of `changed`, relative to the repository's top, that
 * platformPaths marks; none for a change that needs no end-to-end test named.
 * @param {string[]} changed
 */
export const platformSensitive = (changed) =>
  changed.filter((file) => platformPaths.some((pattern) => pattern.test(file)));

/**
 * The risks whose changes an evaluation checks before they land, as
 * DazedTL's version of the pipeline's step 4 list in the global AGENTS.md,
 * each with the paths that hold it: the "Foundation behaviors to protect" of
 * the repository's AGENTS.md, whose bugs harm users silently. Drafts and
 * saved work (saved data), with the game-write gateway, checkpoints, original
 * files and the scripts that delete branches or an install's files; paid work
 * and its approval; project and run ownership; and credentials kept from the
 * renderer and drafts. Screens (screenPaths) and the checks every landing
 * runs call for none by themselves: their bugs show on screen or fail the
 * next run, and evaluations from 2026-11-05 to 12-02 caught no silent harm
 * there (user, 2026-12-02). A large change, such as a new screen or flow or
 * over about an hour of building, is marked by its author. What breaks on one
 * system alone (platformPaths) is left to the end-to-end tests its author
 * names and CI's run on Windows before a release, and engine parsing to its
 * tests. Add a path when a bug in one of these risks
 * got past a landing that changed none of them.
 * @type {{ risk: string, paths: RegExp[] }[]}
 */
export const riskPaths = [
  {
    risk: "saved data",
    paths: [
      /^backend\/dazedtl\/(storage|freshness|foreign_work)\.py$/,
      /^backend\/dazedtl\/projects\//,
      /^backend\/dazedtl\/engine\/util\/(freshness|guidance_documents|len_originals|original_values)\.py$/,
      /^backend\/dazedtl\/engine\/util\/qa\/schema\.py$/,
      /^backend\/dazedtl\/translation\/(backups|checkpoint_records|plan_file|saved_refusals|originals)\.py$/,
      /^backend\/dazedtl\/compatibility\/(git_blobs|original_record|original_files|game_write|checkpoint\w*)\.py$/,
      /^app\/src\/state\/(DraftSession|documentSave|documentState|useDraft|useDocumentDraft|leaveGuards)\.ts$/,
      /^scripts\/(branches|update)\.mjs$/,
    ],
  },
  {
    risk: "paid work",
    paths: [
      /^backend\/dazedtl\/actions\.py$/,
      /^backend\/dazedtl\/compatibility\/(estimate_\w+|full_estimate|pricing_worker|batch_\w+|openrouter_\w+|transmission|resends|refusal_retry|request_\w+|worker_policy|model_defaults|provider_responses)\.py$/,
      /^backend\/dazedtl\/translation\/(guided_actions|guided_runs|repricing|requests|full_estimate|batch_monitor)\.py$/,
      /^backend\/dazedtl\/engine\/util\/(provider_costs|claude_tokens|batch_providers|batch_history)\.py$/,
    ],
  },
  {
    risk: "run ownership",
    paths: [
      /^backend\/dazedtl\/translation\/(ownership|jobs|runner|project|worker|start_over)\.py$/,
      /^backend\/dazedtl\/compatibility\/(run_stops|runtime|operations|workflow_worker)\.py$/,
      /^app\/src\/app\/applicationStore\.ts$/,
    ],
  },
  {
    risk: "credentials",
    paths: [
      /^backend\/dazedtl\/settings\//,
      /^backend\/dazedtl\/api\/local\.py$/,
      /^backend\/dazedtl\/engine\/util\/api_keys\.py$/,
    ],
  },
];

/**
 * Whether a branch that changes `changed` gets an evaluation before it
 * lands, the one rule the dazedtl-land skill, land.mjs and the Discord intake
 * read: each risk riskPaths holds with the files of `changed` that make it,
 * then each risk its author `marked`, such as a multi-area rework, a new
 * screen or flow, or over about an hour of building, which no path shows.
 * None means its checks and its author's checked criteria land it.
 * @param {string[]} changed
 * @param {{ marked?: string[] }} [options]
 * @returns {{ risk: string, files: string[] }[]}
 */
export function evaluationDue(changed, { marked = [] } = {}) {
  const due = riskPaths.flatMap(({ risk, paths }) => {
    const files = changed.filter((file) =>
      paths.some((pattern) => pattern.test(file)),
    );
    return files.length ? [{ risk, files }] : [];
  });
  return [...due, ...marked.map((risk) => ({ risk, files: [] }))];
}

/**
 * The paths a branch at `tip` changes since it left `base`, relative to the
 * repository's top, a renamed file under both of its names. Throws when Git
 * can't tell, as for refs with no common commit, so no rule reads that as a
 * branch that changes nothing.
 * @param {Git} git
 * @param {string} base
 * @param {string} tip
 */
export function changedPaths(git, base, tip) {
  const diff = git([
    "diff",
    "--name-only",
    "--no-renames",
    "-z",
    `${base}...${tip}`,
  ]);
  if (diff.status !== 0)
    throw new Error(
      `Git can't list what ${tip} changes since ${base}: ${diff.stderr.trim()}`,
    );
  return diff.stdout.split("\0").filter(Boolean);
}

/** Runs Git in `cwd`. @returns {Git} */
export function gitIn(/** @type {string} */ cwd) {
  return (args, input) => {
    const result = spawnSync("git", args, { cwd, input, encoding: "utf8" });
    return {
      status: result.status ?? 1,
      stdout: result.stdout ?? "",
      stderr: result.stderr || result.error?.message || "",
    };
  };
}

/**
 * The Git directory that the checkout at `top` shares with its worktrees:
 * its main checkout's `.git`, so that checkout is the folder above it.
 * @param {Git} git runs Git at `top`
 * @param {string} top
 */
export function commonDir(git, top) {
  return path.resolve(
    top,
    git(["rev-parse", "--git-common-dir"]).stdout.trim(),
  );
}

/**
 * The other checkouts whose Git the checkout at `top` shares, which ran the
 * same code on this machine: a worktree's main checkout, and the checkout
 * whose objects a clone made with `--shared` borrows, as the Discord intake's
 * copy for rerunning a hand-off's checks does. Each is named by its real
 * path, since Git, a clone's borrowing and the caller may each spell one
 * folder differently, through a link or a Windows short name such as
 * RUNNER~1.
 * @param {Git} git runs Git at `top`
 * @param {string} top
 */
export function sharingCheckouts(git, top) {
  const common = commonDir(git, top);
  // Without Git, or outside a repository, there is no `.git` to go by.
  if (path.basename(common) !== ".git") return [];
  const objects = path.join(common, "objects");
  let borrowed = "";
  try {
    borrowed = fs.readFileSync(
      path.join(objects, "info", "alternates"),
      "utf8",
    );
  } catch {
    // Its objects are its own.
  }
  const gitDirs = [
    common,
    // Each line names an objects folder, relative to this one's when not
    // absolute.
    ...borrowed
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter((line) => line && !line.startsWith("#"))
      .map((line) => path.dirname(path.resolve(objects, line))),
  ];
  const checkouts = gitDirs
    .filter((dir) => path.basename(dir) === ".git")
    .flatMap((dir) => {
      try {
        return [fs.realpathSync.native(path.dirname(dir))];
      } catch {
        // A checkout borrowed from that has since been deleted.
        return [];
      }
    });
  const own = fs.realpathSync.native(top);
  return [...new Set(checkouts)].filter((checkout) => checkout !== own);
}

/** This process's PID namespace, so a sandboxed holder's PID is not misread. */
export function pidNamespace() {
  try {
    return fs.readlinkSync("/proc/self/ns/pid");
  } catch {
    return null;
  }
}

export function processAlive(/** @type {number} */ pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return /** @type {NodeJS.ErrnoException} */ (error).code === "EPERM";
  }
}

/**
 * Whether a holder has gone or went 20 minutes without renewing the lock. A
 * holder in another PID namespace, such as another sandbox, is judged by age.
 * @param {Holder | null} holder
 * @param {{ now: () => number, alive: (pid: number) => boolean, namespace: string | null }} context
 */
export function staleHolder(holder, { now, alive, namespace }) {
  if (!holder || typeof holder.pid !== "number") return true;
  if (!(now() - Date.parse(holder.started) < lockAge)) return true;
  return holder.pidNamespace === namespace && !alive(holder.pid);
}

/** The lock's current blob and holder, or null when nobody holds it. */
function current(/** @type {Git} */ git) {
  const blob = git(["rev-parse", "-q", "--verify", lockRef]).stdout.trim();
  if (!blob) return null;
  /** @type {Holder | null} */
  let holder = null;
  try {
    holder = JSON.parse(git(["cat-file", "blob", blob]).stdout);
  } catch {
    // Unreadable, so stale.
  }
  return { blob, holder };
}

/** Writes `holder`, stamped now, as a blob. @returns {Lock} */
function stamp(
  /** @type {Git} */ git,
  /** @type {Omit<Holder, "started">} */ who,
  /** @type {() => number} */ now,
) {
  const holder = { ...who, started: new Date(now()).toISOString() };
  const written = git(
    ["hash-object", "-w", "--stdin"],
    `${JSON.stringify(holder)}\n`,
  );
  if (written.status !== 0) throw new Error(written.stderr.trim());
  return { blob: written.stdout.trim(), holder };
}

/**
 * Takes the lock for `who`, waiting while a live holder has it and taking
 * over a stale one. A wait past 5 minutes goes to `notify` once, and so does
 * its end, so the user hears of it while the waiter runs in the background.
 * A wait past `limit` throws LockBusy.
 * @param {Git} git
 * @param {{ branch: string, worktree: string, pid?: number }} who
 * @param {{ now?: () => number, alive?: (pid: number) => boolean, namespace?: string | null, wait?: (ms: number) => Promise<unknown>, log?: (line: string) => void, notify?: (line: string) => void, limit?: number }} [options]
 * @returns {Promise<Lock>}
 */
export async function acquireLock(
  git,
  who,
  {
    now = Date.now,
    alive = processAlive,
    namespace = pidNamespace(),
    wait = sleep,
    log = () => {},
    notify = log,
    limit = Infinity,
  } = {},
) {
  const self = { pid: process.pid, pidNamespace: namespace, ...who };
  const since = now();
  const minutes = () => `${Math.round((now() - since) / 60_000)} min`;
  let shown = "";
  let noticed = false;
  for (;;) {
    const held = current(git);
    if (!held) {
      const lock = stamp(git, self, now);
      if (git(["update-ref", lockRef, lock.blob, ""]).status === 0) {
        if (noticed) notify(`Got the landing lock after ${minutes()}.`);
        return lock;
      }
      continue;
    }
    if (staleHolder(held.holder, { now, alive, namespace })) {
      const lock = stamp(git, self, now);
      if (git(["update-ref", lockRef, lock.blob, held.blob]).status === 0) {
        (noticed ? notify : log)(
          `Took over the landing lock from ${held.holder ? `${held.holder.branch} (pid ${held.holder.pid})` : "an unreadable holder"}, which had gone or not renewed it for ${lockAge / 60_000} min.`,
        );
        return lock;
      }
      continue;
    }
    const name = `${held.holder?.branch} (pid ${held.holder?.pid})`;
    if (name !== shown) log(`Waiting for the landing lock, held by ${name}.`);
    shown = name;
    if (now() - since >= limit)
      throw new LockBusy(
        `The landing lock is still held by ${name} after ${minutes()}.`,
      );
    if (!noticed && now() - since >= lockNotice) {
      notify(
        `Still waiting for the landing lock after ${minutes()}, held by ${name}.`,
      );
      noticed = true;
    }
    await wait(lockPoll);
  }
}

/** Stamps a held lock again. Resolves false when another session took it. */
export function renewLock(
  /** @type {Git} */ git,
  /** @type {Lock} */ lock,
  now = Date.now,
) {
  const { pid, pidNamespace, branch, worktree } = lock.holder;
  const next = stamp(git, { pid, pidNamespace, branch, worktree }, now);
  if (git(["update-ref", lockRef, next.blob, lock.blob]).status !== 0)
    return false;
  Object.assign(lock, next);
  return true;
}

/** Removes the lock if `lock` still holds it. */
export function releaseLock(/** @type {Git} */ git, /** @type {Lock} */ lock) {
  return git(["update-ref", "-d", lockRef, lock.blob]).status === 0;
}

/**
 * Runs `task` holding the lock, renewing it every 5 minutes and releasing it
 * when the task ends, the process exits or a signal stops it; `onStop` runs
 * first on a signal, to stop child processes. A wait for the lock past
 * `limit` throws LockBusy.
 * @template T
 * @param {Git} git
 * @param {{ branch: string, worktree: string }} who
 * @param {() => Promise<T>} task
 * @param {{ log?: (line: string) => void, notify?: (line: string) => void, onStop?: () => void, limit?: number }} [options]
 * @returns {Promise<T>}
 */
export async function withLock(
  git,
  who,
  task,
  { log = () => {}, notify = log, onStop, limit } = {},
) {
  const lock = await acquireLock(git, who, { log, notify, limit });
  let lost = false;
  const renew = setInterval(() => {
    if (!lost && !renewLock(git, lock)) {
      lost = true;
      log("Another session took over the landing lock.");
    }
  }, renewEvery);
  renew.unref();
  const release = () => releaseLock(git, lock);
  const stop = (/** @type {number} */ code) => () => {
    onStop?.();
    release();
    process.exit(code);
  };
  const interrupt = stop(130);
  const terminate = stop(143);
  process.on("exit", release);
  process.on("SIGINT", interrupt);
  process.on("SIGTERM", terminate);
  try {
    return await task();
  } finally {
    clearInterval(renew);
    process.off("exit", release);
    process.off("SIGINT", interrupt);
    process.off("SIGTERM", terminate);
    release();
  }
}

/**
 * What `node scripts/land-lock.mjs evaluation <base> <tip>` prints for the
 * branch at `tip`, run from its repository, and its exit code: 0 with the
 * risks evaluationDue finds and their paths, or a line saying it finds none,
 * and whether the Live check is due; 2 with the usage, a ref Git can't find
 * or refs it can't compare.
 * @param {Git} git
 * @param {string[]} args
 */
export function evaluationCommand(git, args) {
  const usage = "Usage: node scripts/land-lock.mjs evaluation <base> <tip>";
  const [command, ...refs] = args;
  if (command !== "evaluation" || refs.length !== 2)
    return { code: 2, lines: [usage] };
  for (const ref of refs)
    if (
      git([
        "rev-parse",
        "--verify",
        "--quiet",
        "--end-of-options",
        `${ref}^{commit}`,
      ]).status !== 0
    )
      return { code: 2, lines: [`Git can't find the commit ${ref}.`, usage] };
  let changed;
  try {
    changed = changedPaths(git, refs[0], refs[1]);
  } catch (error) {
    return {
      code: 2,
      lines: [error instanceof Error ? error.message : String(error)],
    };
  }
  const due = evaluationDue(changed);
  return {
    code: 0,
    lines: [
      ...(due.length
        ? [
            "This branch gets an evaluation before it lands, for these risks:",
            ...due.flatMap(({ risk, files }) => [
              `  ${risk}:`,
              ...files.map((file) => `    ${file}`),
            ]),
          ]
        : [
            "This branch changes no path the evaluation rule marks: unless you mark it a multi-area rework, a new screen or flow, or over about an hour of building, its checks and your checked criteria land it.",
          ]),
      !screenChanging(changed).length
        ? "It changes no screen or user flow, so the Live check is not due."
        : due.length
          ? "It changes a screen or user flow, so its evaluation runs the Live check."
          : "It changes a screen or user flow, so an evaluation you mark runs the Live check.",
    ],
  };
}

if (import.meta.main) {
  const { code, lines } = evaluationCommand(
    gitIn(process.cwd()),
    process.argv.slice(2),
  );
  for (const line of lines) (code ? console.error : console.log)(line);
  process.exitCode = code;
}
