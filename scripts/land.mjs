// Lands a finished branch on dev from its worktree, one landing at a time:
// formats it, merges dev in, runs the tests and build, fast-forwards the main
// checkout's dev and pushes it to every mirror, deleting there the branches
// branches.mjs says the mirrors no longer need. A branch that changes a path
// land-lock.mjs's platformPaths marks first passes the CI jobs ci-wait.mjs's
// landingJobs names on GitHub on Windows and Linux, without holding the lock;
// every other branch lands without waiting for CI. All of CI then runs on
// dev: the next landing says when it is red and goes on, and the session that
// cuts the next release answers for a run still red. Runs on Linux and macOS.
// A wait on the user's DazedTL or a slow landing lock is told to the user on
// the desktop too, since agents run this in the background. Each landing carries a record of its evaluation by an agent
// other than its author, or of its author's checked criteria where the
// evaluation rule (land-lock.mjs evaluationDue) calls for none, kept in the
// shared Git directory. See "Landing" in docs/development.md.
//
// A worker that may never write the main checkout, such as a Discord intake
// worker in its own clone, lands in two steps. --hand-off runs the same
// format, merge and checks against origin's dev and leaves the checked branch
// as a bundle and record in <dir>. The intake has the bundle evaluated, then
// --finish, run outside the worker's sandbox by the main checkout's own
// land.mjs, moves dev to it with Git alone.
//
//   node scripts/land.mjs --review <file.json>
//   node scripts/land.mjs --hand-off <dir> [--e2e <run>]... [--why-no-e2e <why>]
//   node scripts/land.mjs --finish <dir> --review <file.json>
//
// Exits 0 when landed, handed off or with nothing to hand off, 1 when refused
// or a check failed and 2 on a merge conflict. --finish never waits without
// a limit: it exits 3 when dev moved after the hand-off's checks, so the
// worker merges dev and hands off again, 4 at once while the user's DazedTL
// runs from the main checkout, and 5 when the main checkout cannot take it
// now, such as with uncommitted changes, while another session holds the lock
// over 10 minutes, or while the hand-off's CI runs on GitHub or can't be
// reached.
import fs from "node:fs";
import path from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as sleep } from "node:timers/promises";
import { parseArgs } from "node:util";
import {
  ciBranch,
  ciRuns,
  failedJobs,
  failedRun,
  firstFailure,
  ghToken,
  githubReader,
  githubWriter,
  landingJobs,
  landingRun,
  plainJob,
  redDev,
  rerunFailed,
  startAgain,
  unstarted,
  waitForCI,
  withOneRerun,
  workflow,
} from "./ci-wait.mjs";
import { prune } from "./branches.mjs";
import { NOTES } from "./changelog.mjs";
import { generated } from "./contracts.mjs";
import {
  commitFormat,
  finders,
  isFix,
  missingTrailers,
  readCommits,
} from "./fix-trailers.mjs";
import {
  changedPaths,
  devMoved,
  evaluationDue,
  findingSeverities,
  gitIn,
  LockBusy,
  maxReviews,
  platformSensitive,
  recheckDue,
  reviewLog,
  withLock,
} from "./land-lock.mjs";
import { repository } from "./release.mjs";
import { variants } from "./testkit/games.mjs";
import { e2eOptions, scenarioOptions } from "./testkit/options.mjs";
import { failureReport, tail, testsWithRetry } from "./testkit/retry.mjs";
import { scenarios } from "./testkit/scenarios.mjs";
import { mirrors } from "./update.mjs";

const appPoll = 30_000;
const pushRetry = 60_000;
const pushTimeout = 5 * 60_000;
const icon = path.join(import.meta.dirname, "..", "resources", "icon.png");
const reviewShape = `{"reviewer": "independent", "reviews": 1, "head": "<hash of the last commit evaluated>", "e2e": ["<scenario> [--game <variants>]", "live"], "findings": [{"summary": "...", "severity": "blocking", "outcome": "fixed", "review": 1}, {"summary": "...", "severity": "minor", "outcome": "fixed", "review": 2}]}, or where no evaluation is due, {"reviewer": "none", "head": "<hash>", "criteria": ["<each criterion you checked>"], "e2e": [...]}`;
/** The finding kinds of records from before findings carried a severity. */
const olderKinds = ["bug", "risk", "quality"];
/** The subject of the commit holding what the formatter changed. */
const formatSubject = "style: format";
/** Where a hand-off's worker keeps origin's dev in its clone. */
const originDev = "refs/remotes/origin/dev";
/** The files a hand-off leaves in its directory for --finish. */
const handoffRecord = "handoff.json";
const handoffBundle = "handoff.bundle";
/** Where --finish fetches a hand-off's branch while it checks it. */
const handoffRef = "refs/dazedtl/handoff";
/** Keeps hooks and the file system monitor from running while --finish works. */
const sealed = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"];
/** --finish's exit codes for a hand-off to retry later, beside devMoved. */
const appOpen = 4;
const mainBusy = 5;
/** How long --finish waits for another session's landing lock. */
const lockLimit = 10 * 60_000;

/**
 * Reads a landing's review record. An evaluated branch's says
 * `"reviewer": "independent"`, how many evaluations ran (1 when not given;
 * more than maxReviews when the user let it go on after the last FAIL), the
 * last commit evaluated, the E2E runs its author ran
 * (readE2e) and each finding: the evaluation that reported it, which only a
 * one-evaluation record may leave out, its severity (findingSeverities) and
 * its outcome, fixed or, with the user's reason, overruled. A record whose
 * last evaluation failed with fixes no fresh evaluator re-checked
 * (recheckDue) is refused. A branch the evaluation rule calls for none of
 * lands on `"reviewer": "none"`, its head and the criteria its author
 * checked; land.mjs refuses that record for a branch the rule marks
 * (unevaluated). Older records still read: a finding with a kind of
 * bug, risk or quality in place of a severity may be dismissed with a
 * reason, and their code-review level, lenses and marks are left out.
 * The Discord intake's records, read with `intake`, carry no E2E runs, since
 * its worker names those in the hand-off.
 * Throws with what is wrong.
 * @param {string} text
 * @param {{ intake?: boolean }} [options]
 * @returns {{ reviewer: "independent" | "none", reviews: number, head: string, criteria?: string[], e2e?: string[], whyNoE2e?: string, findings: { summary: string, severity?: string, kind?: string, outcome: "fixed" | "overruled" | "dismissed", reason?: string, review: number }[] }}
 */
export function readReview(text, { intake = false } = {}) {
  let record;
  try {
    record = JSON.parse(text);
  } catch (error) {
    throw new Error(`The review record is not JSON: ${reason(error)}`);
  }
  const filled = (/** @type {unknown} */ value) =>
    typeof value === "string" && value.trim() !== "";
  // A count of evaluations, or the number of one of them, from 1 to `most`.
  const counted = (/** @type {unknown} */ value, /** @type {number} */ most) =>
    Number.isInteger(value) && Number(value) >= 1 && Number(value) <= most;
  if (record?.reviewer !== "independent" && record?.reviewer !== "none")
    throw new Error(
      'The review record needs "reviewer": "independent" for a branch an evaluator checked, or "none" with the criteria you checked where the evaluation rule calls for none (Landing in docs/development.md).',
    );
  // A name such as HEAD would follow the branch past what was checked.
  if (typeof record.head !== "string" || !/^[0-9a-f]{7,64}$/i.test(record.head))
    throw new Error(
      "The review record needs the hash of the head commit that was checked.",
    );
  const ran = intake ? {} : readE2e(record, "The review record");
  if (record.reviewer === "none") {
    if (
      !Array.isArray(record.criteria) ||
      !record.criteria.length ||
      !record.criteria.every(filled)
    )
      throw new Error(
        'The review record of a branch with no evaluation needs "criteria", each acceptance criterion its author checked.',
      );
    if (record.findings !== undefined && record.findings.length !== 0)
      throw new Error(
        "The review record of a branch with no evaluation has no findings.",
      );
    return {
      reviewer: "none",
      reviews: 0,
      head: record.head,
      criteria: record.criteria.map((/** @type {string} */ item) =>
        item.trim(),
      ),
      ...ran,
      findings: [],
    };
  }
  const reviews = record.reviews === undefined ? 1 : record.reviews;
  if (!counted(reviews, Infinity))
    throw new Error(
      'The review record needs "reviews", how many evaluations ran, a whole number from 1.',
    );
  if (!Array.isArray(record.findings))
    throw new Error(
      "The review record needs a findings list, empty when the evaluation found nothing.",
    );
  const findings = record.findings.map(
    (/** @type {any} */ item, /** @type {number} */ index) => {
      const which = `Finding ${index + 1} of the review record`;
      if (!filled(item?.summary)) throw new Error(`${which} needs a summary.`);
      const review =
        item.review === undefined && reviews === 1 ? 1 : item.review;
      if (!counted(review, reviews))
        throw new Error(
          `${which} needs a review number from 1 to ${reviews}: the evaluation that reported it, with "reviews" saying how many ran when more than one did.`,
        );
      const older =
        item.severity === undefined && olderKinds.includes(item.kind);
      if (!older && !findingSeverities.includes(item.severity))
        throw new Error(
          `${which} needs a severity of ${findingSeverities.join(" or ")}.`,
        );
      const label = older ? { kind: item.kind } : { severity: item.severity };
      if (item.outcome === "fixed")
        return { summary: item.summary, ...label, outcome: "fixed", review };
      const outcomes = older ? ["overruled", "dismissed"] : ["overruled"];
      if (!outcomes.includes(item.outcome))
        throw new Error(
          `${which} needs an outcome of fixed, or overruled with the user's reason: every finding is fixed unless the user overrules it.`,
        );
      if (!filled(item.reason))
        throw new Error(`${which} is ${item.outcome} without a reason.`);
      return {
        summary: item.summary,
        ...label,
        outcome: item.outcome,
        reason: item.reason,
        review,
      };
    },
  );
  if (recheckDue(findings, reviews))
    throw new Error(
      reviews < maxReviews
        ? `Evaluation ${reviews} failed: a fresh evaluator re-checks its blocking findings and what changed since before the branch lands (dazedtl-land, Evaluate).`
        : `Evaluation ${reviews} failed, and a landing runs ${maxReviews} before it stops: report to the user, and record a blocking finding they overrule as "overruled" with their reason (dazedtl-land, Evaluate).`,
    );
  return {
    reviewer: "independent",
    reviews,
    head: record.head,
    ...ran,
    findings,
  };
}

/**
 * Why a branch that changes `changed` may not land on `review`, or null: a
 * record saying no evaluation was due, for a branch the evaluation rule
 * marks.
 * @param {ReturnType<typeof readReview>} review
 * @param {string[]} changed
 */
export function unevaluated(review, changed) {
  if (review.reviewer !== "none") return null;
  const due = evaluationDue(changed);
  if (!due.length) return null;
  return `The evaluation rule marks this branch (${due.map(({ risk, files }) => `${risk}: ${files.join(", ")}`).join("; ")}), so it lands only once an evaluator checked it, with "reviewer": "independent" in its record (dazedtl-land, Evaluate).`;
}

/**
 * Reads the E2E runs a record names, in `e2e`: each the arguments
 * scripts/scenario.mjs takes to run it, a scenario as `<scenario> [--game
 * <variants>] [--from <ref>]` or the live test as `live [--upgrade-from
 * <tag>]`, with `whyNoE2e` saying why it names none. Unless `required`, a
 * record may leave both out, such as one from before runs were named, and
 * reads as naming nothing, not as having run none. Without `names`, the
 * names go unchecked, for a hand-off that the worker's own land.mjs checked
 * against its branch's scenarios.
 * Throws with what is wrong, naming the record as `which`.
 * @param {any} record
 * @param {string} which
 * @param {{ required?: boolean, names?: boolean }} [options]
 * @returns {{ e2e?: string[], whyNoE2e?: string }}
 */
export function readE2e(record, which, { required = true, names = true } = {}) {
  const shape = `${which} names the scenarios and live test its author ran as "e2e", such as "translated --game choice-help" and "live", or says why it names none as "whyNoE2e"`;
  if (record.e2e === undefined && record.whyNoE2e === undefined && !required)
    return {};
  const runs =
    record.e2e === undefined && record.whyNoE2e !== undefined ? [] : record.e2e;
  if (!Array.isArray(runs)) throw new Error(`${shape}.`);
  const e2e = runs.map((/** @type {unknown} */ run) => {
    const problem =
      names || typeof run !== "string" || !run.trim() ? e2eProblem(run) : null;
    if (problem) throw new Error(`${shape}: ${problem}`);
    return String(run).trim().split(/\s+/).join(" ");
  });
  if (record.whyNoE2e === undefined) return { e2e };
  if (typeof record.whyNoE2e !== "string" || !record.whyNoE2e.trim())
    throw new Error(`${which}'s "whyNoE2e" is empty.`);
  if (e2e.length)
    throw new Error(
      `${which} names E2E runs and says why it names none; keep one.`,
    );
  return { e2e, whyNoE2e: record.whyNoE2e.trim() };
}

/**
 * The options of scenario.mjs that change what a run tests: those taking a
 * value, but for --work, which only says where it kept its files.
 * @param {Readonly<Record<string, "value" | "flag">>} options
 */
const testedOptions = (options) =>
  Object.keys(options).filter(
    (option) => options[option] === "value" && option !== "--work",
  );

/**
 * What is wrong with an E2E run a record names, or null: scenario.mjs's
 * scenarios, options and game variants decide what it may say.
 * @param {unknown} run
 */
function e2eProblem(run) {
  if (typeof run !== "string" || !run.trim()) return "a run is no text.";
  const [name, ...rest] = run.trim().split(/\s+/);
  const live = name === "live";
  if (!live && !Object.hasOwn(scenarios, name))
    return `${name} is no scenario; node scripts/scenario.mjs list shows them, and live is the live test.`;
  const all = live ? e2eOptions : scenarioOptions;
  const options = testedOptions(all);
  const seen = new Set();
  for (let index = 0; index < rest.length; index += 2) {
    const [option, value] = [rest[index], rest[index + 1]];
    if (Object.hasOwn(all, option) && !options.includes(option))
      return `"${run}" names ${option}; leave it out, since it changes nothing the run tests.`;
    if (!options.includes(option) || seen.has(option))
      return `"${run}" takes ${options.join(" and ")} once each, not ${option}.`;
    seen.add(option);
    if (!value || value.startsWith("-"))
      return `"${run}" gives ${option} no value.`;
    if (option === "--game") {
      const unknown = value.split("+").find((v) => !Object.hasOwn(variants, v));
      if (unknown !== undefined)
        return `${unknown || "an empty name"} is no game variant; node scripts/scenario.mjs list shows them.`;
    }
  }
  return null;
}

/**
 * Why a branch that changes `sensitive` paths may not land with the E2E runs
 * in `ran`, or null: a platform-sensitive branch names the E2E its author ran
 * or says why none fits, in its review record or, for a worker, its hand-off.
 * The intake keeps a hand-off's runs and reruns them itself.
 * @param {string[]} sensitive
 * @param {{ e2e?: string[], whyNoE2e?: string }} ran
 * @param {boolean} [handOff] whether a hand-off names them
 */
function missingE2e(sensitive, { e2e, whyNoE2e }, handOff = false) {
  if (!sensitive.length || e2e?.length || whyNoE2e) return null;
  const how = handOff
    ? `its hand-off names each scenario or live test its worker ran with --e2e "<run>", or why none fits with --why-no-e2e "<why>"`
    : `its review record names the scenarios or live test its author ran as "e2e", or why none fits as "whyNoE2e"`;
  return `This branch changes platform-sensitive paths (${sensitive.join(", ")}), so ${how}.`;
}

/**
 * Whether a commit of a branch adds nothing that a review or CI run of the
 * commit before it did not check: a merge of `dev`, whose commits were
 * checked as they landed, or the formatter's commit.
 * @param {ReturnType<typeof gitIn>} git
 * @param {string} parents the commit's parents, space-separated
 * @param {string} subject
 * @param {string} dev
 */
function addsNothing(git, parents, subject, dev) {
  const merged = parents.split(" ").slice(1);
  return merged.length
    ? merged.every(
        (parent) =>
          git(["merge-base", "--is-ancestor", parent, dev]).status === 0,
      )
    : subject === formatSubject;
}

/**
 * Resolves the commit a landing's record says was checked to its full hash.
 * Throws when it is not on the branch at `git`, or when the branch has
 * commits of its own after it: apart from merges of dev and the formatter's
 * commits, a change made after the check lands only once it is checked.
 * @param {ReturnType<typeof gitIn>} git
 * @param {string} head
 */
export function reviewedHead(git, head) {
  const commit = git([
    "rev-parse",
    "--verify",
    "--quiet",
    `${head}^{commit}`,
  ]).stdout.trim();
  if (
    !commit ||
    git(["merge-base", "--is-ancestor", commit, "HEAD"]).status !== 0
  )
    throw new Error(
      `The review record's head ${head} is not a commit on this branch.`,
    );
  const after = lines(
    git(["log", "--first-parent", "--format=%P\t%h %s", `${commit}..HEAD`])
      .stdout,
  ).flatMap((line) => {
    const [parents, title] = line.split("\t", 2);
    const subject = title.slice(title.indexOf(" ") + 1);
    return addsNothing(git, parents, subject, "dev") ? [] : [title];
  });
  if (after.length)
    throw new Error(
      `These commits came after the review record's head; check them as the dazedtl-land skill says and record the new head:\n${after.join("\n")}`,
    );
  return commit;
}

/**
 * Says which of the branch's own fix commits after `base`, merges left out
 * since those bring in what other landings checked, end without the
 * trailers AGENTS.md asks for (fix-trailers.mjs) or name a commit that is
 * not before them, ending with `then`; null when none do.
 * @param {ReturnType<typeof gitIn>} git
 * @param {string} base
 * @param {string} [then] what to do once they carry them
 * @returns {string | null}
 */
export function untrailedFixes(git, base, then = "") {
  const listed = git([
    "log",
    "--no-merges",
    `--format=${commitFormat}`,
    `${base}..HEAD`,
  ]);
  if (listed.status !== 0)
    return `Git can't list the branch's commits: ${listed.stderr.trim()}`;
  const untrailed = readCommits(listed.stdout)
    .filter((commit) => isFix(commit.subject))
    .flatMap((commit) => {
      const lacks = missingTrailers(commit);
      for (const hash of commit.hashes) {
        const named = git([
          "rev-parse",
          "--verify",
          "--quiet",
          `${hash}^{commit}`,
        ]).stdout.trim();
        if (!named)
          lacks.push(
            `Introduced-by ${hash} names no commit Git can find, or several; give more of the hash`,
          );
        else if (
          named === commit.commit ||
          git(["merge-base", "--is-ancestor", named, commit.commit]).status !==
            0
        )
          lacks.push(`Introduced-by ${hash} names no commit before it`);
      }
      return lacks.length
        ? [
            `${commit.commit.slice(0, 7)} ${commit.subject}: ${lacks.join("; ")}`,
          ]
        : [];
    });
  if (!untrailed.length) return null;
  return [
    "These fix commits lack the trailers AGENTS.md asks for:",
    ...untrailed,
    `End each one's message, after a blank line, with "Introduced-by: <hash>" naming the commit that brought the bug in, this branch's own included, or "Introduced-by: unknown" when the history doesn't show it or "none" when no commit did, and with "Found-by: <who>", one of ${finders.join(", ")}. Reword the last commit with git commit --amend. A rebase that rewords an earlier one gives each commit after it a new hash, so change an Introduced-by naming one of those to its new hash.${then && ` ${then}`}`,
  ].join("\n");
}

/** Whether the user's own DazedTL runs from the main checkout. */
export function appRunning(
  /** @type {string} */ main,
  /** @type {string} */ processes,
) {
  const electron = path.join(main, "app", "node_modules", "electron");
  return processes.split("\n").some((line) => line.includes(electron));
}

/**
 * Waits while the user's DazedTL runs from the main checkout, telling them
 * once when the wait starts and once when it ends. Resolves whether it waited.
 * @param {string} main
 * @param {Pick<Deps, "processes" | "wait">} deps
 * @param {(line: string) => void} tell
 */
export async function waitForApp(main, { processes, wait }, tell) {
  if (!appRunning(main, processes())) return false;
  tell(
    `Your DazedTL is open from ${main}; this lands when it closes (checking every ${appPoll / 1000} s).`,
  );
  do await wait(appPoll);
  while (appRunning(main, processes()));
  tell("Your DazedTL closed; landing now.");
  return true;
}

/**
 * Shows a desktop notification with notify-send on Linux or osascript on
 * macOS, and nothing where the command is missing; never fails the landing.
 */
function notifyDesktop(
  /** @type {string} */ title,
  /** @type {string} */ body,
) {
  const [command, ...args] =
    process.platform === "darwin"
      ? [
          "osascript",
          "-e",
          "on run argv",
          "-e",
          "display notification (item 2 of argv) with title (item 1 of argv)",
          "-e",
          "end run",
          title,
          body,
        ]
      : // The body is markup to notification servers.
        [
          "notify-send",
          "--app-name=DazedTL",
          `--icon=${icon}`,
          title,
          body.replace(
            /[&<>]/g,
            (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" })[char] ?? "",
          ),
        ];
  spawn(command, args, { stdio: "ignore", timeout: 10_000 }).on(
    "error",
    () => {},
  );
}

/**
 * Where each mirror is pushed: the "all" remote's push URL for it, which
 * holds the SSH address, or else the URL release/mirrors.json names.
 * @param {{ name: string, url: string }[]} list
 * @param {string[]} pushUrls
 */
export function pushTargets(list, pushUrls) {
  return list.map((mirror) => ({
    name: mirror.name,
    url:
      pushUrls.find((url) => repository(url) === repository(mirror.url)) ??
      mirror.url,
  }));
}

/**
 * Times the stages of one landing, to print where the minutes went.
 * @param {() => number} [now]
 */
export function timer(now = Date.now) {
  const started = now();
  let last = started;
  /** @type {[string, number][]} */
  const laps = [];
  const seconds = (/** @type {number} */ ms) => `${Math.round(ms / 1000)} s`;
  return {
    /** Ends the stage that began at the previous lap. */
    lap(/** @type {string} */ name) {
      const at = now();
      laps.push([name, at - last]);
      last = at;
    },
    /** One line: the total from start, then each stage reached. */
    summary() {
      return `Took ${seconds(now() - started)}: ${laps.map(([name, ms]) => `${name} ${seconds(ms)}`).join(", ")}.`;
    },
  };
}

const lines = (/** @type {string} */ text) =>
  text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
const reason = (/** @type {unknown} */ error) =>
  error instanceof Error ? error.message : String(error);

/** @typedef {{ code: number, report: string[] }} Outcome */

/** An exit code and the lines that report it. @returns {Outcome} */
const outcome = (
  /** @type {number} */ code,
  /** @type {string[]} */ ...report
) => ({ code, report });

/**
 * @typedef {{
 *   run: (cwd: string, command: string, args: string[], timeout?: number) => Promise<{ status: number, output: string }>,
 *   processes: () => string,
 *   read: ((route: string) => Promise<any>) | null,
 *   write: ((route: string, request?: { method?: string, body?: unknown }) => Promise<any>) | null,
 *   wait: (ms: number) => Promise<unknown>,
 *   log: (line: string) => void,
 *   notify: (title: string, body: string) => void,
 *   onStop: () => void,
 *   now?: () => number,
 * }} Deps
 */

/**
 * The GitHub mirror the main checkout's release/mirrors.json names, where CI
 * runs: its repository's owner/name for the API, and where to push to it as
 * mirrorTargets says. Null when it names none.
 * @param {ReturnType<typeof gitIn>} atMain
 * @param {string} main
 */
function githubSite(atMain, main) {
  const site = mirrors(main).find(
    (/** @type {{ type: string }} */ mirror) => mirror.type === "github",
  );
  if (!site) return null;
  const pushUrls = lines(
    atMain(["remote", "get-url", "--push", "--all", "all"]).stdout,
  );
  return {
    repo: new URL(site.url).pathname.replace(/^\/|\.git$/g, ""),
    target: pushTargets([site], pushUrls)[0],
  };
}

/** Says what dev's CI last found wrong (redDev); the landing goes on. */
async function warnRedDev(/** @type {Deps} */ { read, log }, main) {
  const site = githubSite(gitIn(main), main);
  if (!site || !read) return;
  const { repo } = site;
  try {
    const red = await redDev(read, repo);
    if (!red) return;
    const { run, jobs } = red;
    const ended =
      jobs.length || run.conclusion !== "cancelled"
        ? "failed"
        : "was cancelled";
    log(
      `CI on dev ${ended} for ${run.head_sha.slice(0, 7)}${jobs.length ? ` (${jobs.map(plainJob).join("; ")})` : ""}: ${run.html_url}`,
    );
  } catch (error) {
    log(`Could not read dev's CI: ${reason(error)}`);
  }
}

/** GitHub's CI runs of landings alone, newest first. */
const landingRuns = (/** @type {any} */ found) =>
  ciRuns(found).filter(landingRun);

/** How often, and how long, a landing looks for the CI run it started. */
const ciStartPoll = 5000;
const ciStartLimit = 3 * 60_000;
const dispatchTries = 3;

/**
 * The commits of a branch whose passed CI run stands for `tip`, newest
 * first: `tip`, then each first parent while the commit after it adds
 * nothing (addsNothing), down to the branch's newest commit of its own. So a
 * branch that merges dev again after its CI passed needs no second run.
 * @param {ReturnType<typeof gitIn>} git
 * @param {string} tip
 * @param {string} dev
 */
export function ciCommits(git, tip, dev) {
  /** @type {string[]} */
  const commits = [];
  const log = git([
    "log",
    "--first-parent",
    "--max-count=50",
    "--format=%H\t%P\t%s",
    tip,
  ]).stdout;
  for (const line of lines(log)) {
    const [hash, parents = "", subject = ""] = line.split("\t");
    if (git(["merge-base", "--is-ancestor", hash, dev]).status === 0) break;
    commits.push(hash);
    if (
      !addsNothing(git, parents, subject, dev) ||
      resolved(git, hash, parents)
    )
      break;
  }
  return commits;
}

/**
 * Whether a merge holds more than Git merges by itself, such as a resolved
 * conflict, which no CI run of its parents checked.
 * @param {ReturnType<typeof gitIn>} git
 * @param {string} hash
 * @param {string} parents
 */
function resolved(git, hash, parents) {
  const merged = parents.split(" ");
  if (merged.length < 2) return false;
  // Git writes a tree even for a conflicting merge, markers and all.
  const tree = lines(git(["merge-tree", "--write-tree", ...merged]).stdout)[0];
  if (!tree) return true;
  const differs = git(["diff", "--name-only", "-z", tree, hash]);
  return (
    differs.status !== 0 ||
    differs.stdout
      .split("\0")
      .some((file) => file && !mergedByLanding.includes(file))
  );
}

/**
 * The files mergeDev merges in its own way, which a plain merge of Git's
 * would leave conflicting: the release notes, merged by kind, and the
 * generated API contracts, written again.
 */
export const mergedByLanding = [NOTES, ...generated];

/**
 * What CI on GitHub says of a branch's commits (ciCommits): "passed" when a
 * run of any of them passed; else, from the newest landing's run of the
 * first, "running" or "failed"; else "running" while a landing's run of a
 * later one is; and "none" when there is no run to follow, such as a
 * cancelled one. Any other run builds more than a landing waits for, so only
 * its pass counts.
 * @param {(route: string) => Promise<any>} read
 * @param {string} repo
 * @param {string[]} commits
 * @returns {Promise<{ state: "passed" | "running" | "failed", run: any } | { state: "none", run: null }>}
 */
async function ciStatus(read, repo, commits) {
  let newest = null;
  /** @type {any[]} */
  let headRuns = [];
  let running = null;
  for (const [index, sha] of commits.entries()) {
    const runs = ciRuns(
      await read(`repos/${repo}/actions/runs?head_sha=${sha}&per_page=50`),
    );
    const passed = runs.find(
      (run) => run.status === "completed" && run.conclusion === "success",
    );
    if (passed) return { state: "passed", run: passed };
    const landing = runs.filter(landingRun);
    if (index === 0) {
      headRuns = landing;
      newest = landing[0] ?? null;
    }
    running ??= landing.find((run) => run.status !== "completed") ?? null;
  }
  if (newest && newest.status !== "completed")
    return { state: "running", run: newest };
  if (newest && failedRun(newest) && !startAgain(headRuns))
    return { state: "failed", run: newest };
  // A run of an earlier commit, such as from before a merge of dev, stands
  // if it passes, and a new one on the same branch would cancel it.
  if (running) return { state: "running", run: running };
  return { state: "none", run: null };
}

/**
 * @typedef {{ cwd: string, options: string[], site: NonNullable<ReturnType<typeof githubSite>>, branch: string }} CIBranch
 */

/**
 * Pushes `sha` to GitHub as the landing's CI branch and starts CI on it.
 * Resolves the new run, looked for only when `find` says so, or the lines
 * saying why it did not start.
 * @param {Deps} deps
 * @param {CIBranch} where
 * @param {string} sha
 * @param {boolean} find
 * @returns {Promise<{ run: any } | { reason: string[] }>}
 */
async function startCI(deps, { cwd, options, site, branch }, sha, find) {
  const read = /** @type {NonNullable<Deps["read"]>} */ (deps.read);
  const write = /** @type {NonNullable<Deps["write"]>} */ (deps.write);
  const now = deps.now ?? Date.now;
  const pushed = await deps.run(
    cwd,
    "git",
    [
      ...options,
      "push",
      "--force",
      site.target.url,
      `${sha}:refs/heads/${ciBranch(branch)}`,
    ],
    pushTimeout,
  );
  if (pushed.status !== 0)
    return {
      reason: [
        tail(pushed.output, 5),
        `Pushing ${sha.slice(0, 7)} to ${site.target.name} for CI failed.`,
      ],
    };
  const route = `repos/${site.repo}/actions/runs?head_sha=${sha}&per_page=50`;
  const known = new Set(
    find ? landingRuns(await read(route)).map((run) => run.id) : [],
  );
  // GitHub can answer 422 for a ref pushed a moment ago, so a refused
  // dispatch is sent again a few times.
  for (let attempt = 1; ; attempt++)
    try {
      await write(
        `repos/${site.repo}/actions/workflows/${path.basename(workflow)}/dispatches`,
        { body: { ref: ciBranch(branch) } },
      );
      break;
    } catch (error) {
      if (attempt >= dispatchTries || !/ 422 /.test(reason(error))) throw error;
      await deps.wait(ciStartPoll);
    }
  if (!find) return { run: null };
  const since = now();
  for (;;) {
    const run = landingRuns(await read(route)).find(
      (item) => !known.has(item.id),
    );
    if (run) return { run };
    if (now() - since >= ciStartLimit)
      return {
        reason: [
          `CI did not start on GitHub for ${sha.slice(0, 7)} within ${ciStartLimit / 60_000} minutes.`,
        ],
      };
    await deps.wait(ciStartPoll);
  }
}

/** Deletes the landing's CI branch from GitHub, if it is there. */
async function dropCIBranch(
  /** @type {Deps} */ deps,
  /** @type {CIBranch} */ { cwd, options, site, branch },
) {
  const dropped = await deps.run(
    cwd,
    "git",
    [
      ...options,
      "push",
      site.target.url,
      "--delete",
      `refs/heads/${ciBranch(branch)}`,
    ],
    pushTimeout,
  );
  if (dropped.status !== 0 && !/remote ref does not exist/.test(dropped.output))
    deps.log(
      `Could not delete ${ciBranch(branch)} from ${site.target.name}; delete it there later:\n${tail(dropped.output, 5)}`,
    );
}

/**
 * Has the branch at `tip`, which changes the `sensitive` paths that
 * platformSensitive marks, pass the CI jobs landingJobs names on GitHub on
 * Windows and Linux before it lands. A run that passed for it, or for the
 * commit it merged dev onto, stands; else it pushes `tip` to GitHub and starts
 * one, and a first failure gets one rerun of its failed jobs. With `follow` it waits for the outcome;
 * without, since --finish never waits long, it resolves mainBusy while CI
 * runs so the caller finishes again later. The pushed branch is deleted once
 * the outcome is known, and by a waiting landing however it ends. Resolves
 * null once CI passed, else the outcome that stops the landing, naming a
 * failed check in plain words.
 * @param {Deps} deps
 * @param {CIWhere} where
 * @returns {Promise<Outcome | null>}
 */
export async function branchCI(deps, where) {
  const { git, cwd, main, branch, options = [], follow } = where;
  const site = githubSite(git, main);
  if (!follow) {
    const result = await ciOutcome(deps, where, site);
    if (site && result?.code !== mainBusy)
      await dropCIBranch(deps, { cwd, options, site, branch });
    return result;
  }
  try {
    return await ciOutcome(deps, where, site);
  } finally {
    if (site) await dropCIBranch(deps, { cwd, options, site, branch });
  }
}

/**
 * @typedef {{ git: ReturnType<typeof gitIn>, cwd: string, main: string, branch: string, tip: string, sensitive: string[], options?: string[], follow: boolean, again: string }} CIWhere
 */

/**
 * branchCI's outcome, leaving the pushed branch to it.
 * @param {Deps} deps
 * @param {CIWhere} where
 * @param {ReturnType<typeof githubSite>} site
 * @returns {Promise<Outcome | null>}
 */
async function ciOutcome(
  deps,
  { git, cwd, branch, tip, sensitive, options = [], follow, again },
  site,
) {
  const { read, write, log } = deps;
  const short = tip.slice(0, 7);
  // Trouble reaching GitHub clears by itself; --finish tries again later.
  const unreached = follow ? 1 : mainBusy;
  const retry = follow
    ? "Nothing landed; land again."
    : "Nothing changed; finish again later.";
  const paths =
    sensitive.length === 1
      ? sensitive[0]
      : `${sensitive[0]} and ${sensitive.length - 1} more`;
  log(
    `${branch} changes ${paths}, so it lands once these CI jobs pass on Windows and Linux (platformPaths in scripts/land-lock.mjs): ${landingJobs().join(", ")}. CI's other jobs run on dev once it landed.`,
  );
  if (!site)
    return outcome(
      1,
      "release/mirrors.json names no GitHub mirror to run CI on; nothing landed.",
    );
  // The user's to fix, not the branch's: --finish tries again later.
  if (!read || !write)
    return outcome(
      unreached,
      "This needs CI on GitHub, and land.mjs has no GitHub token: sign in with gh auth login or set GH_TOKEN.",
      retry,
    );
  /** @type {CIBranch} */
  const where = { cwd, options, site, branch };
  let result;
  try {
    let status = await ciStatus(
      read,
      site.repo,
      ciCommits(git, tip, "refs/heads/dev"),
    );
    if (status.state === "none") {
      const started = await startCI(deps, where, tip, follow);
      if ("reason" in started)
        return outcome(unreached, ...started.reason, retry);
      // --finish comes back for the run it started.
      if (!started.run)
        return outcome(
          mainBusy,
          `CI started on Windows and Linux for ${short}; it lands once CI passes.`,
          retry,
        );
      status = { state: "running", run: started.run };
    }
    const { run } = status;
    if (status.state === "passed") result = { ok: true, run };
    else if (follow)
      result = await withOneRerun({
        wait: (rerun) =>
          waitForCI({
            sha: tip,
            branch: ciBranch(branch),
            repository: site.repo,
            read,
            wait: deps.wait,
            now: deps.now,
            rerun: rerun ?? { id: run.id, attempt: run.run_attempt ?? 1 },
            log,
          }),
        write,
        repository: site.repo,
        log,
      });
    else if (status.state === "running" || firstFailure(run)) {
      if (status.state === "failed")
        await rerunFailed({ run, write, repository: site.repo, log });
      return outcome(
        mainBusy,
        `CI runs on Windows and Linux for ${short} before it lands: ${run.html_url}`,
        retry,
      );
    } else
      result = {
        ok: false,
        run,
        failed: await failedJobs(read, site.repo, run),
      };
  } catch (error) {
    return outcome(
      unreached,
      `Could not run CI on GitHub for ${short}: ${reason(error)}`,
      retry,
    );
  }
  const { run } = result;
  if (result.ok) {
    log(`CI passed for ${run.head_sha.slice(0, 7)}: ${run.html_url}`);
    return null;
  }
  if (run?.status !== "completed")
    return outcome(
      unreached,
      `${result.reason ?? "CI did not finish."} ${run?.html_url ?? ""}`.trim(),
      retry,
    );
  const rerun = (run.run_attempt ?? 1) > 1 ? " after one rerun" : "";
  const ended = unstarted(run)
    ? "could not start"
    : failedRun(run)
      ? "failed"
      : `ended as ${run.conclusion}`;
  const checks = (result.failed ?? []).map(plainJob);
  // A commit whose one run did not start gets a fresh one (startAgain).
  if (
    unstarted(run) &&
    startAgain(
      landingRuns(
        await read(
          `repos/${site.repo}/actions/runs?head_sha=${run.head_sha}&per_page=50`,
        ).catch(() => null),
      ),
    )
  )
    return outcome(
      unreached,
      run.html_url,
      `CI could not start for ${short}, which says nothing of the branch: ${again} for a fresh run.`,
    );
  // The plain line comes last, where a caller reading the tail sees it.
  return outcome(
    1,
    run.html_url,
    `Read the log with: gh run view ${run.id} --repo ${site.repo} --log-failed`,
    `CI ${ended}${rerun} for ${short}, so nothing landed${checks.length ? `. Failed: ${checks.join("; ")}` : ""}. Fix it, then ${again}.`,
  );
}

/** Refuses to run on Windows, saying so. */
export function onWindows(/** @type {Deps["log"]} */ log) {
  if (process.platform !== "win32") return false;
  log("Land from Linux or macOS; land.mjs does not run on Windows.");
  return true;
}

/**
 * The feature branch checked out at `cwd`, with every change committed.
 * Returns exit code 1 instead, saying why, when it is not one.
 * @param {string} cwd
 * @param {Deps["log"]} log
 * @returns {{ top: string, git: ReturnType<typeof gitIn>, branch: string } | number}
 */
function featureBranch(cwd, log) {
  const top = gitIn(cwd)(["rev-parse", "--show-toplevel"]).stdout.trim();
  const git = gitIn(top);
  const out = (/** @type {string[]} */ ...args) => git(args).stdout.trim();
  const branch = out("symbolic-ref", "--quiet", "--short", "HEAD");
  if (!branch || branch === "dev" || branch === "main") {
    log(
      `Land from a feature branch's worktree, not ${branch || "a detached HEAD"}.`,
    );
    return 1;
  }
  const dirty = out("status", "--porcelain");
  if (dirty) {
    log(`Commit or remove these changes first:\n${dirty}`);
    return 1;
  }
  return { top, git, branch };
}

/** Prints an outcome's report and where the minutes went. Returns its code. */
function reported(
  /** @type {Deps} */ { log },
  /** @type {Outcome} */ result,
  /** @type {ReturnType<typeof timer>} */ time,
) {
  for (const line of result.report) log(line);
  log(time.summary());
  return result.code;
}

/**
 * Runs `task` holding the landing lock and reports its outcome. A wait on
 * something outside it reaches the user on the desktop, and its line is
 * marked for an agent watching the output. With `limit`, a lock held longer
 * than that by another session ends it with exit code 5. Resolves the code.
 * @param {Deps} deps
 * @param {ReturnType<typeof gitIn>} git
 * @param {{ branch: string, worktree: string }} who
 * @param {ReturnType<typeof timer>} time
 * @param {(tell: (line: string) => void) => Promise<Outcome>} task
 * @param {number} [limit]
 */
async function lockedRun(deps, git, who, time, task, limit) {
  const tell = (/** @type {string} */ line) => {
    deps.log(`Notice: ${line}`);
    deps.notify(`Landing ${who.branch}`, line);
  };
  let result;
  try {
    result = await withLock(git, who, () => task(tell), {
      log: deps.log,
      notify: tell,
      onStop: deps.onStop,
      limit,
    });
  } catch (error) {
    if (!(error instanceof LockBusy)) throw error;
    result = outcome(
      mainBusy,
      `${error.message} Nothing changed; try again later.`,
    );
  }
  return reported(deps, result, time);
}

/**
 * Lands the branch checked out at `cwd`. Resolves the exit code.
 * @param {string} cwd
 * @param {Deps} deps
 * @param {string | undefined} reviewFile the review record's path
 */
export async function land(cwd, deps, reviewFile) {
  const { log } = deps;
  if (onWindows(log)) return 1;
  if (!reviewFile) {
    log(
      `Land with --review <file.json> holding the branch's evaluation, or the criteria you checked where none is due: ${reviewShape}.`,
    );
    return 1;
  }
  let review;
  try {
    review = readReview(fs.readFileSync(reviewFile, "utf8"));
  } catch (error) {
    log(`${reason(error)} Expected: ${reviewShape}.`);
    return 1;
  }
  const found = featureBranch(cwd, log);
  if (typeof found === "number") return found;
  const { top, git, branch } = found;
  const untrailed = untrailedFixes(
    git,
    "refs/heads/dev",
    "Then record the new head in the review record.",
  );
  if (untrailed) {
    log(untrailed);
    return 1;
  }
  try {
    review = { ...review, head: reviewedHead(git, review.head) };
  } catch (error) {
    log(reason(error));
    return 1;
  }
  const common = path.resolve(
    top,
    git(["rev-parse", "--git-common-dir"]).stdout.trim(),
  );
  const main = path.dirname(common);
  // The author's evaluation and E2E answer for the change that was checked,
  // so they go by the branch before formatting; CI, below, by what lands.
  const changed = changedPaths(git, "refs/heads/dev", "HEAD");
  const untested =
    unevaluated(review, changed) ??
    missingE2e(platformSensitive(changed), review);
  if (untested) {
    log(untested);
    return 1;
  }
  await warnRedDev(deps, main);
  const time = timer(deps.now);
  const unformatted = await formatBranch(git, top, deps.run, log);
  if (unformatted) {
    for (const line of unformatted.report) log(line);
    return unformatted.code;
  }
  time.lap("format");
  // CI runs before the lock, so other landings go on during its minutes;
  // what dev gains meanwhile merges in under the lock, as for any landing.
  const sensitive = platformSensitive(
    changedPaths(git, "refs/heads/dev", "HEAD"),
  );
  /** @type {string | undefined} */
  let tested;
  if (sensitive.length) {
    // CI tests the branch with today's dev, which may hold fixes it needs,
    // and only once the local checks pass, which take a minute, not ten.
    const stopped =
      (await mergeDev(git, top, deps.run, log)) ??
      (await runChecks(deps, top, branch, time)) ??
      (await branchCI(deps, {
        git,
        cwd: top,
        main,
        branch,
        tip: git(["rev-parse", "HEAD"]).stdout.trim(),
        sensitive,
        follow: true,
        again: `land ${branch} again`,
      }));
    if (stopped) return reported(deps, stopped, time);
    time.lap("CI");
    tested = git(["rev-parse", "HEAD"]).stdout.trim();
  }
  const checked = git(["rev-parse", "HEAD"]).stdout.trim();
  return lockedRun(deps, git, { branch, worktree: top }, time, (tell) =>
    underLock(
      deps,
      { top, main, branch, checked, tested },
      time,
      tell,
      (range) => recordReview(deps, common, { branch, range, review }),
    ),
  );
}

/**
 * Adds a landed range's review to the reviews log in the shared Git
 * directory `common`. dev has moved by then, so a lost record never stops the
 * pushes.
 * @param {Deps} deps
 * @param {string} common
 * @param {{ branch: string, range: string, review: ReturnType<typeof readReview> }} landed
 */
function recordReview({ log, now }, common, { branch, range, review }) {
  try {
    fs.appendFileSync(
      path.join(common, reviewLog),
      `${JSON.stringify({ landed: new Date(now?.() ?? Date.now()).toISOString(), branch, range, ...review })}\n`,
    );
  } catch (error) {
    log(`Could not record the review: ${reason(error)}`);
  }
}

/**
 * Formats the branch at `top` with format.mjs, which knows what to leave
 * alone, and commits what it changed as `style: format`, so a landing never
 * fails on formatting alone. Resolves null when the branch is formatted,
 * else exit code 1 and the report.
 * @param {ReturnType<typeof gitIn>} git
 * @param {string} top
 * @param {Deps["run"]} run
 * @param {Deps["log"]} log
 * @returns {Promise<Outcome | null>}
 */
export async function formatBranch(git, top, run, log) {
  const formatted = await run(top, process.execPath, ["scripts/format.mjs"]);
  if (formatted.status !== 0)
    return outcome(
      1,
      tail(formatted.output),
      "node scripts/format.mjs failed.",
    );
  const changed = lines(git(["diff", "--name-only"]).stdout);
  if (!changed.length) return null;
  git(["add", "--update"]);
  const commit = git([
    "commit",
    "--quiet",
    "-m",
    formatSubject,
    "-m",
    `- Format ${changed.join(", ")} as format.mjs does`,
  ]);
  if (commit.status !== 0)
    return outcome(1, tail(commit.stdout + commit.stderr));
  log(`Formatted ${changed.join(", ")}; committed as "${formatSubject}".`);
  return null;
}

/**
 * Merges dev into the branch at `top`, release notes by kind and generated
 * API contracts written again. Resolves null once merged, else the exit code
 * and report: 2 leaves a conflicting merge in progress to resolve.
 * @param {ReturnType<typeof gitIn>} git
 * @param {string} top
 * @param {Deps["run"]} run
 * @param {Deps["log"]} log
 * @param {string} [dev] the ref holding dev, such as a hand-off's origin/dev
 * @returns {Promise<Outcome | null>}
 */
export async function mergeDev(git, top, run, log, dev = "dev") {
  const out = (/** @type {string[]} */ ...args) => git(args).stdout.trim();
  // The notes merge reads what dev's CHANGELOG.md has released.
  const notes = `"${process.execPath}" "${path.join(import.meta.dirname, "changelog.mjs")}" merge %O %A %B ${out("rev-parse", "--verify", dev)}`;
  const merge = git([
    "-c",
    "merge.dazedtl-notes.name=DazedTL release notes",
    "-c",
    `merge.dazedtl-notes.driver=${notes}`,
    "merge",
    "--no-edit",
    dev,
  ]);
  if (merge.status !== 0) {
    const conflicted = lines(out("diff", "--name-only", "--diff-filter=U"));
    const abort = () => {
      if (git(["rev-parse", "-q", "--verify", "MERGE_HEAD"]).status === 0)
        git(["merge", "--abort"]);
    };
    if (!conflicted.length) {
      abort();
      return outcome(
        1,
        tail(merge.stdout + merge.stderr),
        "Merging dev failed.",
      );
    }
    const resolve = "merge dev and resolve the conflicts, then land again";
    // The merge stays in progress, release notes already merged by kind, so
    // only these files need resolving; a merge run again by hand would merge
    // the notes as text.
    if (!conflicted.every((file) => generated.includes(file)))
      return outcome(
        2,
        `Merging dev conflicts in ${conflicted.join(", ")}. The merge is left in progress with everything else merged: resolve these files, commit, and land again.`,
        // Why the notes merge refused, as changelog.mjs printed it.
        ...lines(merge.stdout + merge.stderr).filter((line) =>
          line.startsWith(NOTES),
        ),
      );
    log(
      `Merging dev conflicts only in generated ${conflicted.join(", ")}; writing them again.`,
    );
    git(["checkout", "--theirs", "--", ...conflicted]);
    const written = await run(top, process.execPath, ["scripts/contracts.mjs"]);
    if (written.status !== 0) {
      abort();
      return outcome(
        2,
        tail(written.output),
        `node scripts/contracts.mjs failed after merging dev: ${resolve}.`,
      );
    }
    git(["add", "--", ...generated]);
    const commit = git(["commit", "--no-edit"]);
    if (commit.status !== 0) {
      abort();
      return outcome(1, tail(commit.stdout + commit.stderr));
    }
  }
  return null;
}

/**
 * Runs the tests, once more when they fail, and the build on the branch at
 * `top`. Resolves null when both pass, else the exit code and report.
 * @param {Deps} deps
 * @param {string} top
 * @param {string} branch
 * @param {ReturnType<typeof timer>} time
 * @returns {Promise<Outcome | null>}
 */
async function runChecks(deps, top, branch, time) {
  const { run, log } = deps;
  log("Running node scripts/test.mjs…");
  const tests = await testsWithRetry(
    () => run(top, process.execPath, ["scripts/test.mjs"]),
    deps,
  );
  const lastRun = tests.outputs[tests.outputs.length - 1];
  if (!tests.passed)
    return outcome(
      1,
      failureReport(lastRun),
      `node scripts/test.mjs failed twice; fix it on ${branch} and land again.`,
    );
  if (tests.flaky)
    log(
      `Flaky: node scripts/test.mjs failed once and passed when run again; the first run:\n${failureReport(tests.outputs[0], 15)}`,
    );
  time.lap("test");
  const runtime = lastRun.match(/^Full test suite: .*$/m);
  if (runtime) log(runtime[0]);

  // The build is deterministic, so a failure is never run again.
  log("Running node scripts/build.mjs…");
  const build = await run(top, process.execPath, ["scripts/build.mjs"]);
  if (build.status !== 0)
    return outcome(
      1,
      tail(build.output),
      `node scripts/build.mjs failed; fix it on ${branch} and land again.`,
    );
  time.lap("build");
  return null;
}

/**
 * Where dev is pushed: the mirrors the main checkout's release/mirrors.json
 * names, at the "all" remote's push URLs. Read before dev moves, so a branch
 * never chooses where its own landing is pushed.
 * @param {ReturnType<typeof gitIn>} atMain
 * @param {string} main
 */
function mirrorTargets(atMain, main) {
  const pushUrls = lines(
    atMain(["remote", "get-url", "--push", "--all", "all"]).stdout,
  );
  return pushTargets(mirrors(main), pushUrls);
}

/**
 * Fast-forwards the main checkout's dev to `head`. Returns null once it
 * moved, else why not: "busy" while the main checkout is off dev or has
 * changes, which clears by itself; "moved" when dev moved past the landing;
 * "refused" when Git refuses the branch's files there, such as one that
 * would replace a file the main checkout ignores or has untracked.
 * @param {ReturnType<typeof gitIn>} atMain
 * @param {string} main
 * @param {string} head
 * @returns {{ cause: "busy" | "moved" | "refused", report: string[] } | null}
 */
function moveDev(atMain, main, head) {
  const checkedOut = atMain([
    "symbolic-ref",
    "--quiet",
    "--short",
    "HEAD",
  ]).stdout.trim();
  if (checkedOut !== "dev")
    return {
      cause: "busy",
      report: [
        `${main} has ${checkedOut || "a detached HEAD"} checked out instead of dev; nothing landed.`,
      ],
    };
  const changes = atMain([
    "status",
    "--porcelain",
    "--untracked-files=no",
  ]).stdout.trimEnd();
  if (changes)
    return {
      cause: "busy",
      report: [`${main} has uncommitted changes; nothing landed:\n${changes}`],
    };
  // Never replace a file the main checkout ignores, such as local settings.
  const forward = atMain(["merge", "--ff-only", "--no-overwrite-ignore", head]);
  if (forward.status === 0) return null;
  const why = tail(forward.stdout + forward.stderr);
  return atMain(["merge-base", "--is-ancestor", "dev", head]).status === 0
    ? {
        cause: "refused",
        report: [
          why,
          `dev could not move to ${head.slice(0, 7)}; nothing landed.`,
        ],
      }
    : {
        cause: "moved",
        report: [why, "dev moved without the landing lock; land again."],
      };
}

/**
 * Pushes the main checkout's dev to each target, once more after a minute
 * when a push fails, then deletes there the branches branches.mjs's prune
 * says it no longer needs. Resolves the mirrors it did not reach.
 * @param {Deps} deps
 * @param {string} main
 * @param {{ name: string, url: string }[]} targets
 * @param {string[]} [options] Git options for each push
 */
async function pushDev({ run, log, wait, now }, main, targets, options = []) {
  /** @type {string[]} */
  const unpushed = [];
  for (const target of targets) {
    const push = () =>
      run(main, "git", [...options, "push", target.url, "dev"], pushTimeout);
    let pushed = await push();
    if (pushed.status !== 0) {
      log(
        `Pushing dev to ${target.name} failed; trying again in ${pushRetry / 1000} s.`,
      );
      await wait(pushRetry);
      pushed = await push();
    }
    if (pushed.status !== 0)
      unpushed.push(
        `${target.name} (${target.url}):\n${tail(pushed.output, 5)}`,
      );
    else await prune({ run, log, now }, main, target, options);
  }
  return unpushed;
}

/**
 * Reports a landed range, its commits and any mirror dev did not reach.
 * @param {ReturnType<typeof gitIn>} git
 * @param {string} before
 * @param {string} head
 * @param {string[]} unpushed
 */
function landed(git, before, head, unpushed) {
  const subjects = lines(
    git(["log", "--no-merges", "--format=%s", `${before}..${head}`]).stdout,
  );
  return outcome(
    0,
    `Landed ${before.slice(0, 7)}..${head.slice(0, 7)} on dev`,
    ...subjects.map((subject) => `  ${subject}`),
    ...(unpushed.length
      ? [
          `dev did not reach ${unpushed.length === 1 ? "this mirror" : "these mirrors"}; push it there later:`,
          ...unpushed,
        ]
      : []),
  );
}

/**
 * The landing itself, while this session holds the lock.
 * @param {Deps} deps
 * @param {{ top: string, main: string, branch: string, checked: string, tested?: string }} where `checked` is the head the review and any branch CI covered, `tested` the one the local checks passed for before CI
 * @param {ReturnType<typeof timer>} time
 * @param {(line: string) => void} tell
 * @param {(range: string) => void} record records the review of a landed range
 * @returns {Promise<Outcome>}
 */
async function underLock(
  deps,
  { top, main, branch, checked, tested },
  time,
  tell,
  record,
) {
  const { run, log } = deps;
  const git = gitIn(top);
  const atMain = gitIn(main);
  const out = (/** @type {string[]} */ ...args) => git(args).stdout.trim();
  time.lap("lock wait");
  if (out("rev-parse", "HEAD") !== checked)
    return outcome(
      1,
      `${branch} gained commits while this landing waited; check them as the dazedtl-land skill says, record the new head and land again.`,
    );
  const before = out("rev-parse", "dev");

  const merged = await mergeDev(git, top, run, log);
  if (merged) return merged;
  const head = out("rev-parse", "HEAD");
  time.lap("merge");
  if (head === before)
    return outcome(0, `dev already has every commit of ${branch}.`);
  // Checks that passed before CI hold while dev brought nothing new.
  const failed =
    head === tested ? null : await runChecks(deps, top, branch, time);
  if (failed) return failed;

  // The fast-forward rewrites the files the user's DazedTL runs from.
  if (await waitForApp(main, deps, tell)) time.lap("app wait");
  const targets = mirrorTargets(atMain, main);
  const refused = moveDev(atMain, main, head);
  if (refused) return outcome(1, ...refused.report);
  // dev has the commits now, whether or not every mirror takes them.
  record(`${before}..${head}`);
  const unpushed = await pushDev(deps, main, targets);
  time.lap("push");
  return landed(git, before, head, unpushed);
}

/**
 * Hands off the branch checked out in a worker's clone at `cwd`: formats it,
 * merges origin's dev into it and runs the tests and build, then leaves its
 * commits since that dev in `dir` as a bundle and a record for --finish,
 * with the E2E runs the worker ran (readE2e). Writes nothing outside the
 * clone and `dir`. Resolves the exit code.
 * @param {string} cwd
 * @param {Deps} deps
 * @param {string | undefined} dir
 * @param {{ e2e?: string[], whyNoE2e?: string }} [given] the runs as --e2e and --why-no-e2e give them
 */
export async function handOff(cwd, deps, dir, given = {}) {
  const { log } = deps;
  if (onWindows(log)) return 1;
  if (!dir) {
    log("Hand off with --hand-off <dir>, the directory your prompt gives.");
    return 1;
  }
  // A hand-off that fails never leaves an earlier one behind to finish.
  try {
    fs.mkdirSync(dir, { recursive: true });
    for (const name of [handoffRecord, handoffBundle])
      fs.rmSync(path.join(dir, name), { force: true });
  } catch (error) {
    log(`Could not prepare ${dir} for the hand-off: ${reason(error)}`);
    return 1;
  }
  let ran;
  try {
    ran = readE2e(given, "A hand-off", { required: false });
  } catch (error) {
    log(
      `${reason(error)} Give each with --e2e "<run>", or --why-no-e2e "<why>".`,
    );
    return 1;
  }
  const found = featureBranch(cwd, log);
  if (typeof found === "number") return found;
  const { top, git, branch } = found;
  // The clone may never write the main repository, so it checks against
  // origin's dev, fetched into the clone.
  const fetched = git([
    "fetch",
    "--quiet",
    "--no-tags",
    "origin",
    `+refs/heads/dev:${originDev}`,
  ]);
  if (fetched.status !== 0) {
    log(tail(fetched.stdout + fetched.stderr));
    log("Fetching dev from origin failed; nothing was handed off.");
    return 1;
  }
  const untrailed = untrailedFixes(git, originDev, "Then hand off again.");
  if (untrailed) {
    log(untrailed);
    return 1;
  }
  const time = timer(deps.now);
  return reported(
    deps,
    await handOffBranch(deps, { top, git, branch, dir, ran }, time),
    time,
  );
}

/**
 * A hand-off's checks and output, once origin's dev is fetched.
 * @param {Deps} deps
 * @param {{ top: string, git: ReturnType<typeof gitIn>, branch: string, dir: string, ran: ReturnType<typeof readE2e> }} where
 * @param {ReturnType<typeof timer>} time
 * @returns {Promise<Outcome>}
 */
async function handOffBranch(deps, { top, git, branch, dir, ran }, time) {
  const { run, log } = deps;
  const out = (/** @type {string[]} */ ...args) => git(args).stdout.trim();
  // As for a landing, the runs answer for the branch before formatting.
  const untested = missingE2e(
    platformSensitive(changedPaths(git, originDev, "HEAD")),
    ran,
    true,
  );
  if (untested) return outcome(1, untested, "Nothing was handed off.");
  const unformatted = await formatBranch(git, top, run, log);
  if (unformatted) return unformatted;
  time.lap("format");
  const base = out("rev-parse", "--verify", `${originDev}^{commit}`);
  const merged = await mergeDev(git, top, run, log, originDev);
  if (merged) return merged;
  const head = out("rev-parse", "HEAD");
  time.lap("merge");
  if (head === base)
    return outcome(
      0,
      `Nothing to hand off: dev already has ${head.slice(0, 7)}`,
    );
  const failed = await runChecks(deps, top, branch, time);
  if (failed) return failed;

  const bundled = git([
    "bundle",
    "create",
    path.resolve(dir, handoffBundle),
    `refs/heads/${branch}`,
    `^${base}`,
  ]);
  if (bundled.status !== 0)
    return outcome(
      1,
      tail(bundled.stdout + bundled.stderr),
      "Writing the hand-off's bundle failed; nothing was handed off.",
    );
  const record = path.join(dir, handoffRecord);
  try {
    // --finish never reads a record half written.
    fs.writeFileSync(
      `${record}.tmp`,
      `${JSON.stringify({ format: 1, branch, head, base, ...ran }, null, 2)}\n`,
    );
    fs.renameSync(`${record}.tmp`, record);
  } catch (error) {
    return outcome(
      1,
      `Could not write the hand-off's record: ${reason(error)}`,
    );
  }
  return outcome(0, `Handed off ${base.slice(0, 7)}..${head.slice(0, 7)}`);
}

/**
 * Reads a hand-off's record, with the E2E runs its worker ran (readE2e),
 * none in one from before they were named. Throws with what is wrong.
 * @param {string} text
 * @returns {{ branch: string, head: string, base: string, e2e?: string[], whyNoE2e?: string }}
 */
export function readHandoff(text) {
  let record;
  try {
    record = JSON.parse(text);
  } catch (error) {
    throw new Error(`The hand-off's record is not JSON: ${reason(error)}`);
  }
  if (record?.format !== 1)
    throw new Error("The hand-off's record is not of format 1.");
  if (
    typeof record.branch !== "string" ||
    !/^[\w.][\w./-]*$/.test(record.branch) ||
    ["dev", "main"].includes(record.branch)
  )
    throw new Error("The hand-off's record needs its feature branch's name.");
  const hash = (/** @type {unknown} */ value) =>
    typeof value === "string" && /^([0-9a-f]{40}|[0-9a-f]{64})$/.test(value);
  if (!hash(record.head) || !hash(record.base))
    throw new Error(
      "The hand-off's record needs the full hashes of its head and base.",
    );
  return {
    branch: record.branch,
    head: record.head,
    base: record.base,
    ...readE2e(record, "The hand-off's record", {
      required: false,
      names: false,
    }),
  };
}

/** Runs Git in `cwd` with no hook or file system monitor. */
function sealedGit(/** @type {string} */ cwd) {
  const git = gitIn(cwd);
  return /** @type {ReturnType<typeof gitIn>} */ (
    (args, input) => git([...sealed, ...args], input)
  );
}

const appOpenLine = (/** @type {string} */ main) =>
  `Your DazedTL is open from ${main}; nothing landed. Finish again once it closes.`;

/**
 * Lands the hand-off in `dir` on the main checkout's dev, with the review
 * of exactly its bundle: under the landing lock it fetches the bundle, checks
 * it holds the record's head on top of the dev it was checked against,
 * fast-forwards dev, records the review and pushes the mirrors. It runs Git
 * alone, with no hook, and nothing from the bundle; `dir` stays for the
 * caller. Resolves the exit code.
 * @param {string} cwd
 * @param {Deps} deps
 * @param {string | undefined} dir
 * @param {string | undefined} reviewFile
 */
export async function finishHandOff(cwd, deps, dir, reviewFile) {
  const { log } = deps;
  if (onWindows(log)) return 1;
  if (!dir || !reviewFile) {
    log(
      `Finish with --finish <dir> --review <file.json>: the hand-off's directory and the record of its bundle's evaluation, ${reviewShape}.`,
    );
    return 1;
  }
  let handoff;
  let review;
  try {
    let text;
    try {
      text = fs.readFileSync(path.join(dir, handoffRecord), "utf8");
    } catch (error) {
      throw new Error(`${dir} holds no hand-off: ${reason(error)}.`);
    }
    handoff = readHandoff(text);
    review = readReview(fs.readFileSync(reviewFile, "utf8"), { intake: true });
  } catch (error) {
    log(`${reason(error)} Nothing landed.`);
    return 1;
  }
  // The reviewer reviewed exactly the bundle, so nothing lands after it.
  if (review.head.toLowerCase() !== handoff.head) {
    log(
      `The review record's head ${review.head} is not the hand-off's head ${handoff.head}; nothing landed.`,
    );
    return 1;
  }
  // The worker ran the E2E, so the hand-off names it.
  const { e2e, whyNoE2e } = handoff;
  review = {
    ...review,
    head: handoff.head,
    ...(e2e ? { e2e } : {}),
    ...(whyNoE2e ? { whyNoE2e } : {}),
  };
  const here = sealedGit(cwd);
  const top = here(["rev-parse", "--show-toplevel"]).stdout.trim();
  if (!top) {
    log(`Finish from the main checkout; ${cwd} is not in a Git repository.`);
    return 1;
  }
  const common = path.resolve(
    top,
    here(["rev-parse", "--git-common-dir"]).stdout.trim(),
  );
  const main = path.dirname(common);
  const git = sealedGit(main);
  if (git(["check-ref-format", `refs/heads/${handoff.branch}`]).status !== 0) {
    log(`The hand-off's branch ${handoff.branch} is not a valid branch name.`);
    return 1;
  }
  // A landing waiting for the user's DazedTL holds the lock, so this answers
  // before waiting for it.
  if (appRunning(main, deps.processes())) {
    log(appOpenLine(main));
    return appOpen;
  }
  await warnRedDev(deps, main);
  const time = timer(deps.now);
  return lockedRun(
    deps,
    git,
    { branch: handoff.branch, worktree: path.resolve(dir) },
    time,
    () =>
      finishUnderLock(
        deps,
        {
          main,
          common,
          bundle: path.resolve(dir, handoffBundle),
          handoff,
          review,
        },
        time,
      ),
    lockLimit,
  );
}

/**
 * --finish while this session holds the lock.
 * @param {Deps} deps
 * @param {{ main: string, common: string, bundle: string, handoff: ReturnType<typeof readHandoff>, review: ReturnType<typeof readReview> }} where
 * @param {ReturnType<typeof timer>} time
 * @returns {Promise<Outcome>}
 */
async function finishUnderLock(
  deps,
  { main, common, bundle, handoff, review },
  time,
) {
  const { branch, head, base } = handoff;
  const git = sealedGit(main);
  const out = (/** @type {string[]} */ ...args) => git(args).stdout.trim();
  time.lap("lock wait");
  const verified = git(["bundle", "verify", "--quiet", bundle]);
  if (verified.status !== 0)
    return outcome(
      1,
      tail(verified.stdout + verified.stderr),
      "The hand-off's bundle does not verify against this repository; nothing landed.",
    );
  try {
    const fetched = git([
      "-c",
      "fetch.fsckObjects=true",
      "fetch",
      "--quiet",
      "--no-tags",
      "--no-write-fetch-head",
      bundle,
      `+refs/heads/${branch}:${handoffRef}`,
    ]);
    if (fetched.status !== 0)
      return outcome(
        1,
        tail(fetched.stdout + fetched.stderr),
        `Fetching ${branch} from the hand-off's bundle failed; nothing landed.`,
      );
    const fetchedHead = out("rev-parse", "--verify", `${handoffRef}^{commit}`);
    if (fetchedHead !== head)
      return outcome(
        1,
        `The hand-off's bundle holds ${fetchedHead.slice(0, 7)} for ${branch}, not the head ${head.slice(0, 7)} its record names; nothing landed.`,
      );
    if (
      head === base ||
      git(["merge-base", "--is-ancestor", base, head]).status !== 0
    )
      return outcome(
        1,
        `The hand-off's head ${head.slice(0, 7)} does not build on its base ${base.slice(0, 7)}; nothing landed.`,
      );
    time.lap("verify");
    // CI comes before the check that dev has not moved: dev moving while it
    // runs needs no new run, since its pass stands once the worker merges dev.
    const changed = changedPaths(git, base, head);
    const sensitive = platformSensitive(changed);
    // The hand-off names its E2E as a landing's record does, before CI runs.
    const untested =
      unevaluated(review, changed) ?? missingE2e(sensitive, review, true);
    if (untested) return outcome(1, untested, "Nothing landed.");
    if (sensitive.length) {
      const stopped = await branchCI(deps, {
        git,
        cwd: main,
        main,
        branch,
        tip: head,
        sensitive,
        options: sealed,
        follow: false,
        again: `hand ${branch} off again`,
      });
      if (stopped) return stopped;
      time.lap("CI");
    }
    const dev = out("rev-parse", "--verify", "refs/heads/dev");
    if (dev !== base)
      return outcome(
        devMoved,
        `dev moved since the hand-off's checks (from ${base.slice(0, 7)} to ${dev.slice(0, 7)}); merge dev into ${branch} and hand off again.`,
      );
    if (appRunning(main, deps.processes()))
      return outcome(appOpen, appOpenLine(main));
    const targets = mirrorTargets(git, main);
    const refused = moveDev(git, main, head);
    // Only a busy main checkout clears by itself; a retry would hit
    // anything else again.
    if (refused?.cause === "busy")
      return outcome(
        mainBusy,
        ...refused.report,
        "The main checkout can't take it now; nothing changed; finish again later.",
      );
    if (refused?.cause === "moved")
      return outcome(
        devMoved,
        ...refused.report.slice(0, -1),
        `dev moved since the hand-off's checks; merge dev into ${branch} and hand off again.`,
      );
    if (refused) return outcome(1, ...refused.report);
    recordReview(deps, common, { branch, range: `${base}..${head}`, review });
    const unpushed = await pushDev(deps, main, targets, sealed);
    time.lap("push");
    return landed(git, base, head, unpushed);
  } finally {
    git(["update-ref", "-d", handoffRef]);
  }
}

/** @returns {Deps} */
function realDeps() {
  /** @type {import("node:child_process").ChildProcess | null} */
  let child = null;
  const token = ghToken();
  return {
    run: (cwd, command, args, timeout) =>
      new Promise((resolve) => {
        /** @type {Buffer[]} */
        const output = [];
        const started = spawn(command, args, {
          cwd,
          // A push that asks for a password fails instead of waiting.
          env: { ...process.env, GIT_TERMINAL_PROMPT: "0" },
          stdio: ["ignore", "pipe", "pipe"],
          timeout,
        });
        child = started;
        started.stdout.on("data", (chunk) => output.push(chunk));
        started.stderr.on("data", (chunk) => output.push(chunk));
        started.on("error", (error) => output.push(Buffer.from(error.message)));
        started.on("close", (status) => {
          child = null;
          resolve({
            status: status ?? 1,
            output: Buffer.concat(output).toString("utf8"),
          });
        });
      }),
    processes: () =>
      spawnSync("ps", ["-eo", "args"], { encoding: "utf8" }).stdout ?? "",
    read: token ? githubReader({ token, log: console.log }) : null,
    write: token ? githubWriter({ token }) : null,
    wait: sleep,
    log: (line) => console.log(line),
    notify: notifyDesktop,
    onStop: () => child?.kill("SIGTERM"),
  };
}

if (import.meta.main) {
  const usage = [
    "Usage: node scripts/land.mjs --review <file.json>",
    '       node scripts/land.mjs --hand-off <dir> [--e2e "<run>"]... [--why-no-e2e "<why>"]',
    "       node scripts/land.mjs --finish <dir> --review <file.json>",
  ].join("\n");
  /** @type {{ review?: string, "hand-off"?: string, finish?: string, e2e?: string[], "why-no-e2e"?: string }} */
  let values = {};
  try {
    ({ values } = parseArgs({
      options: {
        review: { type: "string" },
        "hand-off": { type: "string" },
        finish: { type: "string" },
        e2e: { type: "string", multiple: true },
        "why-no-e2e": { type: "string" },
      },
    }));
  } catch {
    console.error(usage);
    process.exit(1);
  }
  const {
    review,
    "hand-off": handOffDir,
    finish,
    e2e,
    "why-no-e2e": whyNoE2e,
  } = values;
  // Only a worker names its E2E runs on the command line.
  if (handOffDir === undefined && (e2e || whyNoE2e !== undefined)) {
    console.error(
      `--e2e and --why-no-e2e go with --hand-off; a review record names its runs.\n${usage}`,
    );
    process.exit(1);
  }
  if (finish !== undefined && handOffDir === undefined)
    process.exitCode = await finishHandOff(
      process.cwd(),
      realDeps(),
      finish,
      review,
    );
  else if (handOffDir !== undefined && finish === undefined) {
    // The intake reviews what a worker hands off.
    if (review !== undefined) {
      console.error(
        `--hand-off takes no --review: the intake reviews the hand-off.\n${usage}`,
      );
      process.exit(1);
    }
    process.exitCode = await handOff(process.cwd(), realDeps(), handOffDir, {
      e2e,
      whyNoE2e,
    });
  } else if (handOffDir === undefined && finish === undefined)
    process.exitCode = await land(process.cwd(), realDeps(), review);
  else {
    console.error(usage);
    process.exit(1);
  }
}
