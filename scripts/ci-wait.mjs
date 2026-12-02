// Waits for the CI run of a commit on GitHub without spending the API limit
// that every parallel session shares: conditional requests (a 304 is free),
// one status check every 30 s, and a sleep until the reset when few calls
// are left. Usage: node scripts/ci-wait.mjs <sha> [--branch <b>] [--repo <o/r>]
// Exits 0 when the run succeeds and 1 when it fails, is cancelled for good
// or never appears. The Discord intake reads dev's CI through this module
// too (src/ci.js there), so the names it imports stay.
import path from "node:path";
import { execFileSync } from "node:child_process";
import { setTimeout as sleep } from "node:timers/promises";
import { pathToFileURL } from "node:url";

export const defaultRepository = "dazedanon/DazedTL";
export const workflow = ".github/workflows/ci.yml";
const lowCalls = 50;

/**
 * A GitHub API reader that sends If-None-Match and pauses near the limit.
 * What GitHub doesn't have reads as null: a 404, or the 422 it answers for a
 * commit it lacks.
 */
export function githubReader({
  token,
  fetchImpl = fetch,
  wait = sleep,
  now = Date.now,
  log = () => {},
}) {
  const cache = new Map();
  return async function read(route) {
    const url = `https://api.github.com/${route}`;
    const known = cache.get(route);
    for (;;) {
      const response = await fetchImpl(url, {
        headers: {
          Accept: "application/vnd.github+json",
          "User-Agent": "DazedTL ci-wait",
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
          ...(known ? { "If-None-Match": known.etag } : {}),
        },
        signal: AbortSignal.timeout(30_000),
      });
      const left = response.headers.get("x-ratelimit-remaining");
      const resetAt = Number(response.headers.get("x-ratelimit-reset")) * 1000;
      const limited =
        (response.status === 403 || response.status === 429) && left === "0";
      // A 304 costs nothing, so only a counted answer can run the limit down.
      if (
        limited ||
        (response.status !== 304 && left !== null && Number(left) < lowCalls)
      ) {
        const pause = Math.max(0, resetAt - now()) + 2000;
        log(
          `GitHub API calls are nearly spent; sleeping ${Math.ceil(pause / 60000)} min until the reset.`,
        );
        await wait(pause);
        if (limited) continue;
      }
      if (response.status === 304 && known) return known.body;
      if (response.status === 404 || response.status === 422) return null;
      if (!response.ok)
        throw new Error(`GitHub answered ${response.status} for ${route}.`);
      const body = await response.json();
      const etag = response.headers.get("etag");
      if (etag) cache.set(route, { etag, body });
      return body;
    }
  };
}

/**
 * Asks GitHub to do something, such as rerun a run's failed jobs or publish
 * a release: POSTs `body` as JSON unless `method` says otherwise, and
 * resolves GitHub's answer, or null when it sends none.
 */
export function githubWriter({ token, fetchImpl = fetch }) {
  return async function post(
    /** @type {string} */ route,
    /** @type {{ method?: string, body?: unknown }} */ { method, body } = {},
  ) {
    const response = await fetchImpl(`https://api.github.com/${route}`, {
      method: method ?? "POST",
      headers: {
        Accept: "application/vnd.github+json",
        "User-Agent": "DazedTL ci-wait",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      signal: AbortSignal.timeout(30_000),
    });
    if (!response.ok)
      throw new Error(`GitHub answered ${response.status} for ${route}.`);
    const text = await response.text();
    return text ? JSON.parse(text) : null;
  };
}

/** Whether a finished run failed, rather than passed or was cancelled. */
export const failedRun = (run) =>
  ["failure", "timed_out", "startup_failure"].includes(run?.conclusion);

/**
 * Whether GitHub could not start a run at all, as for a broken workflow
 * file. Such a run has no jobs to rerun, so it stands as red.
 */
const unstarted = (run) => run?.conclusion === "startup_failure";

/**
 * Whether a run failed on its first attempt. It gets one rerun of its failed
 * jobs, since most first failures are Windows flakes; a second is real. A
 * run that did not start has no jobs to rerun.
 */
export const firstFailure = (run) =>
  failedRun(run) && !unstarted(run) && (run.run_attempt ?? 1) === 1;

/** The names of a run's jobs whose conclusion `which` picks. */
async function jobsWith(read, repository, run, which) {
  const jobs = await read(
    `repos/${repository}/actions/runs/${run.id}/jobs?per_page=100`,
  );
  return (jobs?.jobs || [])
    .filter((job) => which(job.conclusion))
    .map((job) => job.name);
}

/** The names of a finished run's jobs that did not pass. */
export const failedJobs = (read, repository, run) =>
  jobsWith(
    read,
    repository,
    run,
    (conclusion) => !["success", "skipped"].includes(conclusion),
  );

/** The names of the jobs a run left out. */
export const skippedJobs = (read, repository, run) =>
  jobsWith(read, repository, run, (conclusion) => conclusion === "skipped");

/**
 * What dev's CI last found wrong, or null: its newest run that failed, or
 * that a job failed in though it still runs or a later push cancelled it,
 * unless a run after it passed. A run cancelled with no later push, such as
 * one that timed out, is red too. `jobs` names the failed ones.
 * @param {(route: string) => Promise<any>} read
 * @param {string} repository
 * @returns {Promise<{ run: any, jobs: string[] } | null>}
 */
export async function redDev(read, repository) {
  const runs = await listRuns(read, repository, { branch: "dev" });
  for (const [index, run] of runs.slice(0, 10).entries()) {
    if (run.conclusion === "success") return null;
    const jobs = await jobsWith(read, repository, run, (conclusion) =>
      ["failure", "timed_out"].includes(conclusion),
    );
    if (
      jobs.length ||
      failedRun(run) ||
      (index === 0 && run.conclusion === "cancelled")
    )
      return { run, jobs };
  }
  return null;
}

/**
 * A CI job's name in plain words: its runner image becomes the system it
 * runs on, so "Live test (windows-2025)" reads "Live test on Windows".
 * @param {string} name
 */
export const plainJob = (name) =>
  name.replace(
    /\s*\((windows|ubuntu|macos)-[^)]*\)$/i,
    (_, system) =>
      ` on ${{ windows: "Windows", ubuntu: "Linux", macos: "macOS" }[system.toLowerCase()]}`,
  );

/**
 * The CI workflow's newest runs that match `filters`, newest first: those of
 * `sha`, on `branch` and started by `event` (such as "workflow_dispatch", a
 * run started by hand), each when given. It reads the workflow's list of its
 * newest runs whole and picks them here: GitHub answers a list filtered by
 * commit, branch or event from an index that still lacked runs ten minutes
 * and an hour old on 2026-12-02, while the whole list held them at once.
 * @param {(route: string) => Promise<any>} read
 * @param {string} repository
 * @param {{ sha?: string, branch?: string, event?: string }} [filters]
 * @returns {Promise<any[]>}
 */
export async function listRuns(read, repository, { sha, branch, event } = {}) {
  const found = await read(
    `repos/${repository}/actions/workflows/${path.basename(workflow)}/runs?per_page=100`,
  );
  return (found?.workflow_runs || [])
    .filter(
      (/** @type {any} */ run) =>
        run.path === workflow &&
        (!sha || run.head_sha === sha) &&
        (!branch || run.head_branch === branch) &&
        (!event || run.event === event),
    )
    .sort(
      (/** @type {any} */ a, /** @type {any} */ b) =>
        Date.parse(b.created_at) - Date.parse(a.created_at),
    );
}

/**
 * Waits for a CI run with `wait`, and when its first attempt failed, reruns
 * its failed jobs once (firstFailure) and waits for that attempt. `wait`
 * takes the run and attempt to follow, null at first. Resolves the last
 * attempt's result, as waitForCI gives it.
 * @param {{ wait: (rerun: { id: number, attempt: number } | null) => Promise<any>, write: (route: string) => Promise<unknown>, repository: string, log?: (line: string) => void }} options
 */
export async function withOneRerun({
  wait,
  write,
  repository,
  log = () => {},
}) {
  const result = await wait(null);
  if (!firstFailure(result.run)) return result;
  return wait(
    await rerunFailed({
      run: result.run,
      failed: result.failed,
      write,
      repository,
      log,
    }),
  );
}

/**
 * Reruns the failed jobs of a run that failed on its first attempt, as
 * firstFailure allows once. Resolves the run and attempt to follow next.
 * @param {{ run: any, failed?: string[], write: (route: string) => Promise<unknown>, repository: string, log?: (line: string) => void }} options
 */
async function rerunFailed({
  run,
  failed = [],
  write,
  repository,
  log = () => {},
}) {
  const { id, head_sha: sha, run_attempt: attempt = 1 } = run;
  const jobs = failed.length ? ` (${failed.map(plainJob).join(", ")})` : "";
  log(
    `CI failed for ${sha.slice(0, 7)}${jobs}; rerunning the failed jobs once: ${run.html_url}`,
  );
  await write(`repos/${repository}/actions/runs/${id}/rerun-failed-jobs`);
  return { id, attempt: attempt + 1 };
}

/**
 * Waits for the CI run of `sha`, following a newer run on the same branch
 * when a later push supersedes it. With `branch` or `event`, only a run on
 * that branch or started by that event counts, the run it follows too.
 * Resolves `{ ok, run, failed }`. After a rerun, `rerun` names the run and
 * the attempt to wait for: that run is read by its id, never looked up
 * again, and its earlier attempt's result, which GitHub can still give for a
 * moment, is not taken as the answer.
 * @param {{ sha: string, branch?: string, event?: string, repository?: string, read: (route: string) => Promise<any>, wait?: (ms: number) => Promise<unknown>, now?: () => number, interval?: number, startTimeout?: number, timeout?: number, rerun?: { id: number, attempt: number } | null, log?: (line: string) => void }} options
 */
export async function waitForCI({
  sha,
  branch,
  event,
  repository = defaultRepository,
  read,
  wait = sleep,
  now = Date.now,
  interval = 30_000,
  startTimeout = 5 * 60_000,
  timeout = 90 * 60_000,
  rerun = null,
  log = () => {},
}) {
  const started = now();
  /** @type {(item: any) => boolean} */
  const done = (item) =>
    item?.status === "completed" &&
    (item.id !== rerun?.id || (item.run_attempt ?? 1) >= rerun.attempt);
  /** @type {any} */
  let run = rerun ? { id: rerun.id, status: "queued" } : null;
  let shown = "";
  for (;;) {
    if (!done(run))
      run = run
        ? (await read(`repos/${repository}/actions/runs/${run.id}`)) || run
        : (await listRuns(read, repository, { sha, branch, event }))[0] || null;
    if (done(run)) {
      if (run.conclusion === "cancelled") {
        const where = branch || run.head_branch;
        const runs = await listRuns(read, repository, { branch: where, event });
        const newer = runs.find(
          (item) => Date.parse(item.created_at) > Date.parse(run.created_at),
        );
        if (newer) {
          log(
            `Run ${run.id} was superseded; following ${newer.id} (${newer.head_sha.slice(0, 7)}).`,
          );
          run = newer;
          continue;
        }
      }
      if (run.conclusion === "success") return { ok: true, run, failed: [] };
      return {
        ok: false,
        run,
        failed: await failedJobs(read, repository, run),
      };
    }
    const elapsed = now() - started;
    if (!run && elapsed > startTimeout)
      return {
        ok: false,
        run: null,
        failed: [],
        reason: `CI did not start for ${sha.slice(0, 7)}.`,
      };
    if (elapsed > timeout)
      return {
        ok: false,
        run,
        failed: [],
        reason: `CI did not finish within ${timeout / 60000} minutes.`,
      };
    const status = run
      ? `${run.status.replace("_", " ")}${run.html_url ? `: ${run.html_url}` : ""}`
      : "waiting to start";
    if (status !== shown) log(`CI for ${sha.slice(0, 7)} is ${status}`);
    shown = status;
    await wait(interval);
  }
}

export function ghToken() {
  if (process.env.GH_TOKEN || process.env.GITHUB_TOKEN)
    return process.env.GH_TOKEN || process.env.GITHUB_TOKEN;
  try {
    return execFileSync("gh", ["auth", "token"], { encoding: "utf8" }).trim();
  } catch {
    return "";
  }
}

async function main() {
  const args = process.argv.slice(2);
  const option = (name) => {
    const at = args.indexOf(name);
    return at < 0 ? undefined : args.splice(at, 2)[1];
  };
  const branch = option("--branch");
  const repository = option("--repo") || defaultRepository;
  const sha = args[0];
  if (!sha || !/^[0-9a-f]{7,40}$/.test(sha)) {
    console.error(
      "Usage: node scripts/ci-wait.mjs <sha> [--branch <b>] [--repo <owner/repo>]",
    );
    process.exit(2);
  }
  const log = (message) => console.log(message);
  const read = githubReader({ token: ghToken(), log });
  const full =
    sha.length === 40
      ? sha
      : (await read(`repos/${repository}/commits/${sha}`))?.sha;
  if (!full) {
    console.error(`GitHub does not have commit ${sha}; push it first.`);
    process.exit(1);
  }
  const result = await waitForCI({ sha: full, branch, repository, read, log });
  if (result.ok) {
    console.log(`CI passed for ${full.slice(0, 7)}: ${result.run.html_url}`);
    return;
  }
  if (!result.run) {
    console.error(result.reason);
  } else {
    console.error(
      `CI ${result.run.conclusion || "did not finish"} for ${result.run.head_sha.slice(0, 7)}: ${result.run.html_url}`,
    );
    if (result.failed.length)
      console.error(`Failed jobs: ${result.failed.join(", ")}`);
    if (result.reason) console.error(result.reason);
    console.error(
      `Read the log: gh run view ${result.run.id} --repo ${repository} --log-failed`,
    );
  }
  process.exit(1);
}

if (import.meta.url === pathToFileURL(process.argv[1] || "").href) await main();
