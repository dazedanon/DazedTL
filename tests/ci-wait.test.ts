import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import {
  githubReader,
  landingJobs,
  landingRun,
  redDev,
  waitForCI,
} from "../scripts/ci-wait.mjs";

const run = (
  id: number,
  status: string,
  conclusion: string | null,
  at: number,
) => ({
  id,
  status,
  conclusion,
  path: ".github/workflows/ci.yml",
  head_sha: `${id}`.padStart(40, "a"),
  head_branch: "work",
  html_url: `https://github.test/${id}`,
  created_at: new Date(at).toISOString(),
});

test("a 304 answer reuses the cached body and sends the ETag", async () => {
  const seen: Array<string | undefined> = [];
  const fetchImpl = async (
    _url: string,
    init: { headers: Record<string, string> },
  ) => {
    seen.push(init.headers["If-None-Match"]);
    const headers = new Headers({ "x-ratelimit-remaining": "4000" });
    if (!init.headers["If-None-Match"]) {
      headers.set("etag", '"v1"');
      return new Response('{"a":1}', { status: 200, headers });
    }
    return new Response(null, { status: 304, headers });
  };
  const read = githubReader({ token: "t", fetchImpl: fetchImpl as never });
  assert.deepEqual(await read("x"), { a: 1 });
  assert.deepEqual(await read("x"), { a: 1 });
  assert.deepEqual(seen, [undefined, '"v1"']);
});

test("a commit GitHub lacks reads as missing, so a release pushes it first", async () => {
  // GitHub answers 422, not 404, for a commit it doesn't have.
  const fetchImpl = async () =>
    new Response('{"message":"No commit found for SHA: abc"}', {
      status: 422,
      headers: { "x-ratelimit-remaining": "4000" },
    });
  const read = githubReader({ token: "t", fetchImpl: fetchImpl as never });
  assert.equal(await read("repos/o/r/commits/abc"), null);
});

test("a run cancelled by a later push hands over to the newer run", async () => {
  const old = run(1, "completed", "cancelled", 1000);
  const next = run(2, "completed", "success", 2000);
  const read = async (route: string) =>
    route.includes("head_sha")
      ? { workflow_runs: [old] }
      : route.includes("branch=work")
        ? { workflow_runs: [next, old] }
        : null;
  const result = await waitForCI({
    sha: "a".repeat(40),
    read,
    wait: async () => {},
  });
  assert.equal(result.ok, true);
  assert.equal(result.run.id, 2);
});

test("after a rerun, that run is followed by id until its new attempt ends", async () => {
  const answers = [
    { ...run(1, "completed", "failure", 1000), run_attempt: 1 },
    { ...run(1, "completed", "success", 1000), run_attempt: 2 },
  ];
  const read = async (route: string) => {
    assert.match(route, /actions\/runs\/1$/);
    return answers.shift();
  };
  const result = await waitForCI({
    sha: "a".repeat(40),
    read,
    rerun: { id: 1, attempt: 2 },
    wait: async () => {},
  });
  assert.equal(result.ok, true);
});

test("a landing waits for every CI job but the scenarios, which only a landing's branch leaves out", () => {
  assert.deepEqual(landingJobs(), [
    "Checks",
    "Previous-release QA check",
    "Live test",
    "Upgrade test",
  ]);
  const text = fs
    .readFileSync(
      new URL("../.github/workflows/ci.yml", import.meta.url),
      "utf8",
    )
    .replaceAll("\r\n", "\n");
  // No other job can be left out of a run: a push to dev, a pull request,
  // the weekly run and one started by hand build them all.
  assert.deepEqual(text.match(/^ {4}if: .*$/gm), [
    "    if: ${{ !startsWith(github.ref, 'refs/heads/land/') }}",
  ]);
  // Without its condition, the scenarios are a job a landing waits for.
  assert.equal(
    landingJobs(text.replace(/^ {4}if: .*\n/m, "")).at(-1),
    "Scenarios",
  );
});

test("a landing's short run never stands for its commit's CI", async () => {
  const short = {
    ...run(1, "completed", "success", 2000),
    head_branch: "land/work",
  };
  const full = run(2, "completed", "failure", 1000);
  assert.ok(landingRun(short) && !landingRun(full));
  const wait = (runs: unknown[]) => {
    let now = 0;
    return waitForCI({
      sha: "a".repeat(40),
      read: async (route: string) =>
        route.includes("head_sha") ? { workflow_runs: runs } : { jobs: [] },
      wait: async () => void (now += 60_000),
      now: () => now,
    });
  };
  // The full run is read, whichever came last, and waited for while missing.
  assert.equal((await wait([short, full])).run.id, 2);
  const missing: any = await wait([short]);
  assert.equal(missing.ok, false);
  assert.match(missing.reason, /CI did not start .* only a landing's run/);
});

test("dev's CI is red while a job failed in its newest run, even one still running or cancelled by a later push, until a run passes", async () => {
  const red = async (
    runs: Array<[string, string | null]>,
    failing: Record<number, string[]> = {},
  ) => {
    const listed = runs.map(([status, conclusion], index) =>
      run(index + 1, status, conclusion, 1000 - index),
    );
    const found = await redDev(async (route: string) => {
      const id = Number(/runs\/(\d+)\/jobs/.exec(route)?.[1]);
      if (!id) return { workflow_runs: listed };
      return {
        jobs: [
          { name: "Checks (ubuntu-24.04)", conclusion: "success" },
          { name: "Live test (windows-2025)", conclusion: null },
          { name: "Upgrade test (windows-2025)", conclusion: "cancelled" },
          ...(failing[id] ?? []).map((name) => ({
            name,
            conclusion: "failure",
          })),
        ],
      };
    }, "o/r");
    return found && [found.run.id, found.jobs];
  };
  const scenario = ["Scenarios moved (windows-2025)"];
  const running: [string, null] = ["in_progress", null];
  const done = (conclusion: string): [string, string] => [
    "completed",
    conclusion,
  ];
  assert.equal(await red([done("success"), done("failure")]), null);
  assert.deepEqual(
    await red([done("failure"), done("success")], { 1: scenario }),
    [1, scenario],
  );
  assert.deepEqual(await red([running], { 1: scenario }), [1, scenario]);
  assert.equal(await red([running, done("success")]), null);
  // A later push cancelled the run that failed, or the failed run is older.
  assert.deepEqual(
    await red([running, done("cancelled"), done("success")], { 2: scenario }),
    [2, scenario],
  );
  assert.deepEqual(await red([running, done("failure")], { 2: scenario }), [
    2,
    scenario,
  ]);
  assert.equal(await red([running, done("cancelled"), done("success")]), null);
  // Nothing superseded it, as when a job ran out of time.
  assert.deepEqual(await red([done("cancelled")]), [1, []]);
  assert.deepEqual(await red([done("startup_failure")]), [1, []]);
});
