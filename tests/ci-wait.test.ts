import assert from "node:assert/strict";
import test from "node:test";
import { githubReader, redDev, waitForCI } from "../scripts/ci-wait.mjs";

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
  head_branch: "dev",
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

test("a commit GitHub lacks reads as missing, not as an error", async () => {
  // GitHub answers 422, not 404, for a commit it doesn't have.
  const fetchImpl = async () =>
    new Response('{"message":"No commit found for SHA: abc"}', {
      status: 422,
      headers: { "x-ratelimit-remaining": "4000" },
    });
  const read = githubReader({ token: "t", fetchImpl: fetchImpl as never });
  assert.equal(await read("repos/o/r/commits/abc"), null);
});

test("a run cancelled by a later push hands over to the newer run on its branch, read from GitHub's whole list of runs", async () => {
  const sha = "a".repeat(40);
  const old = { ...run(1, "completed", "cancelled", 1000), head_sha: sha };
  const next = run(2, "completed", "success", 2000);
  const elsewhere = {
    ...run(3, "completed", "success", 3000),
    head_branch: "other",
  };
  // GitHub answered lists filtered by commit, branch or event from an index
  // that lacked runs an hour old (2026-12-02); its whole list had them.
  const read = async (route: string) =>
    /[?&](head_sha|branch|event)=/.test(route)
      ? { workflow_runs: [] }
      : { workflow_runs: [elsewhere, next, old] };
  let now = 0;
  const result = await waitForCI({
    sha,
    read,
    wait: async () => void (now += 60_000),
    now: () => now,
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
