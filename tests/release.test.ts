import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { gitIn, lockRef } from "../scripts/land-lock.mjs";
import {
  DevMoved,
  lockedRelease,
  publishRelease,
  requireCI,
} from "../scripts/release.mjs";

const changelog = `# Changelog

## [2.1.0] - 2026-10-31

### Added

- **Progress:** a new view.

### Fixed

- **Set up:** an old symptom.

## [2.0.0] - 2026-10-01

### Fixed

- **Settings:** an older fix.

[2.1.0]: https://github.test/compare/v2.0.0...v2.1.0
[2.0.0]: https://github.test/releases/tag/v2.0.0
`;

/** GitHub with tag v2.1.0, and with its Release when `existing` is given. */
function github(existing?: { id: number }) {
  const writes: Array<{ route: string; method?: string; body?: any }> = [];
  return {
    writes,
    read: async (route: string) =>
      route === "repos/o/r/git/ref/tags/v2.1.0"
        ? { ref: "refs/tags/v2.1.0" }
        : route === "repos/o/r/releases/tags/v2.1.0"
          ? (existing ?? null)
          : null,
    write: async (
      route: string,
      request: { method?: string; body?: unknown },
    ) => {
      writes.push({ route, ...request });
      return { html_url: "https://github.test/releases/tag/v2.1.0" };
    },
  };
}

test("a release's GitHub Release carries its version's notes and is marked latest, and a rerun updates it", async () => {
  const fresh = github();
  assert.equal(
    await publishRelease({
      version: "2.1.0",
      changelog,
      repository: "o/r",
      ...fresh,
    }),
    "https://github.test/releases/tag/v2.1.0",
  );
  assert.equal(fresh.writes.length, 1);
  const [created] = fresh.writes;
  assert.equal(created.route, "repos/o/r/releases");
  assert.equal(created.method, undefined);
  assert.equal(created.body.tag_name, "v2.1.0");
  assert.equal(created.body.make_latest, "true");
  assert.equal(
    created.body.body,
    "### Added\n\n- **Progress:** a new view.\n\n### Fixed\n\n- **Set up:** an old symptom.",
  );

  const rerun = github({ id: 7 });
  await publishRelease({
    version: "2.1.0",
    changelog,
    repository: "o/r",
    ...rerun,
  });
  assert.deepEqual(
    rerun.writes.map(({ route, method }) => [route, method]),
    [["repos/o/r/releases/7", "PATCH"]],
  );
  assert.equal(rerun.writes[0].body.body, created.body.body);
});

test("a GitHub Release is not created for a tag GitHub lacks", async () => {
  const missing = github();
  await assert.rejects(
    publishRelease({
      version: "2.0.0",
      changelog,
      repository: "o/r",
      ...missing,
    }),
    /push it first/,
  );
  assert.equal(missing.writes.length, 0);
});

test("a release given --head refuses once locked if a landing moved dev past it, and releases the lock", async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-release-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const git = gitIn(dir);
  const run = (...args: string[]) => {
    const result = git(args);
    assert.equal(result.status, 0, result.stderr);
    return result.stdout.trim();
  };
  run("init", "-q", "-b", "dev");
  const commit = (message: string) => {
    run(
      ...["-c", "user.name=t", "-c", "user.email=t@t"],
      ...["-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"],
      ...["commit", "-q", "--allow-empty", "-m", message],
    );
    return run("rev-parse", "HEAD");
  };
  const approved = commit("approved");
  run("switch", "-q", "-c", "side");
  const side = commit("side");
  run("switch", "-q", "dev");
  // A landing took the lock first and moved dev.
  const landed = commit("landed");
  const shipped: Array<string | undefined> = [];
  const ship = async (head?: string) => void shipped.push(head);
  await assert.rejects(lockedRelease(git, dir, approved, ship), DevMoved);
  assert.notEqual(git(["rev-parse", "--verify", "--quiet", lockRef]).status, 0);
  // Neither a name, which always matches dev, nor a commit dev never held is
  // a race to ask again about.
  for (const head of ["dev", landed.slice(0, 12), side]) {
    const refused = await lockedRelease(git, dir, head, ship).catch((e) => e);
    assert.ok(refused instanceof Error && !(refused instanceof DevMoved), head);
  }
  assert.deepEqual(shipped, []);
  await lockedRelease(git, dir, landed.toUpperCase(), ship);
  await lockedRelease(git, dir, undefined, ship);
  assert.deepEqual(shipped, [landed, undefined]);
});

test("a release needs a green run of its exact commit that built every job, so a landing's run never passes it", async () => {
  const sha = "a".repeat(40);
  const run = (id: number, conclusion: string | null, more = {}) => ({
    id,
    path: ".github/workflows/ci.yml",
    head_sha: sha,
    head_branch: "dev",
    status: conclusion ? "completed" : "in_progress",
    conclusion,
    run_attempt: 1,
    html_url: `https://github.test/${id}`,
    created_at: new Date(id * 1000).toISOString(),
    ...more,
  });
  const landing = (id: number, conclusion = "success") =>
    run(id, conclusion, { head_branch: "land/work" });
  type Run = ReturnType<typeof run>;
  const release = async (
    runs: Run[],
    {
      known = true,
      push = true,
      scenarios = "success",
      // What GitHub's runs become as each wait passes or dev is pushed.
      later = [] as Array<() => void>,
      onPush = () => {},
    } = {},
  ) => {
    let now = 0;
    const did: string[] = [];
    const error = await requireCI(sha, push, {
      read: async (route) => {
        if (route.includes("/commits/")) return known ? { sha } : null;
        if (route.includes("head_sha="))
          return { workflow_runs: runs.filter((r) => r.head_sha === sha) };
        const branch = /branch=([^&]+)/.exec(route)?.[1];
        if (branch)
          return {
            workflow_runs: runs.filter((r) => r.head_branch === branch),
          };
        if (route.includes("/jobs"))
          return {
            jobs: [
              { name: "Checks (windows-2025)", conclusion: "success" },
              { name: "Scenarios moved (windows-2025)", conclusion: scenarios },
            ],
          };
        const id = Number(/runs\/(\d+)$/.exec(route)?.[1]);
        return { ...runs.find((r) => r.id === id) };
      },
      write: async (route) => void did.push(route.split("/").at(-1) ?? ""),
      pushDev: () => {
        did.push("push");
        onPush();
      },
      wait: async () => {
        now += 60_000;
        later.shift()?.();
      },
      now: () => now,
      log: () => {},
    }).then(
      () => null,
      (reason: Error) => reason.message,
    );
    return { error, did };
  };
  const passes = async (...given: Parameters<typeof release>) =>
    assert.equal((await release(...given)).error, null);
  const stops = async (
    expected: RegExp,
    ...given: Parameters<typeof release>
  ) => assert.match((await release(...given)).error ?? "released", expected);

  await passes([run(1, "success"), landing(2)]);
  // Its scenario jobs failed, though the landing's newer run is green.
  await stops(
    /CI failed for aaaaaaa: Scenarios moved/,
    [run(1, "failure", { run_attempt: 2 }), landing(2)],
    { scenarios: "failure" },
  );
  // A first failure gets its one rerun, and the second stands.
  const again = run(1, "failure");
  const rerun = await release([again], {
    scenarios: "failure",
    later: [() => Object.assign(again, { run_attempt: 2 })],
  });
  assert.match(rerun.error ?? "", /CI failed/);
  assert.deepEqual(rerun.did, ["rerun-failed-jobs"]);
  // They are still running: it waits for them, whatever the landing's says.
  const going = run(1, null);
  await stops(/CI failed/, [going, landing(2)], {
    scenarios: "failure",
    later: [
      () =>
        Object.assign(going, {
          status: "completed",
          conclusion: "failure",
          run_attempt: 2,
        }),
    ],
  });
  await stops(/did not finish within 90 minutes/, [run(1, null), landing(2)], {
    scenarios: "in_progress",
  });
  // They did not run: left out, cancelled, or run for a later commit alone.
  await stops(/left out Scenarios moved on Windows/, [run(1, "success")], {
    scenarios: "skipped",
  });
  await stops(/CI ended as cancelled/, [run(1, "cancelled"), landing(2)]);
  await stops(/passed only for bbbbbbb/, [
    run(1, "cancelled"),
    run(2, "success", { head_sha: "b".repeat(40) }),
  ]);
  // Only the landing's run exists, its push of dev having failed: dev is
  // pushed and its run waited for.
  await stops(/CI did not start/, [landing(1)]);
  await stops(/Push dev to GitHub/, [landing(1)], { push: false });
  const runs = [landing(1)];
  const pushed = await release(runs, {
    onPush: () => runs.push(run(2, "success")),
  });
  assert.deepEqual(pushed, { error: null, did: ["push"] });
  const unknown: Run[] = [];
  const first = await release(unknown, {
    known: false,
    onPush: () => unknown.push(run(1, "success")),
  });
  assert.deepEqual(first, { error: null, did: ["push"] });
});
