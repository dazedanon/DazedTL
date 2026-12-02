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

test("a release waits for CI's full run of its exact commit on dev, starting it only when there is none, and never takes another run for it", async () => {
  const sha = "a".repeat(40);
  const other = "b".repeat(40);
  // A run started by hand on dev, as the release starts its full run.
  const run = (id: number, conclusion: string | null, more = {}) => ({
    id,
    path: ".github/workflows/ci.yml",
    head_sha: sha,
    head_branch: "dev",
    event: "workflow_dispatch",
    status: conclusion ? "completed" : "in_progress",
    conclusion,
    run_attempt: 1,
    html_url: `https://github.test/${id}`,
    created_at: new Date(id * 1000).toISOString(),
    ...more,
  });
  // The checks a push to dev runs, and a landing's run from before.
  const pushed = (id: number) => run(id, "success", { event: "push" });
  const landing = (id: number) => run(id, "success", { head_branch: "land/x" });
  type Run = ReturnType<typeof run>;
  const release = async (
    runs: Run[],
    {
      push = true,
      // Where GitHub's dev is.
      dev = sha,
      scenarios = "success",
      // What GitHub's runs become as each wait passes or a run is started.
      later = [] as Array<() => void>,
      onStart = () => {},
      refusals = [] as string[],
    } = {},
  ) => {
    let now = 0;
    const did: string[] = [];
    const error = await requireCI(sha, push, {
      read: async (route) => {
        if (route.endsWith("/git/ref/heads/dev"))
          return { object: { sha: dev } };
        if (route.includes("/jobs"))
          return {
            jobs: [
              { name: "Checks (windows-2025)", conclusion: "success" },
              { name: "Scenarios moved (windows-2025)", conclusion: scenarios },
            ],
          };
        const query = /\/runs\?(.*)$/.exec(route)?.[1];
        if (query) {
          const filters = new URLSearchParams(query);
          const [commit, branch, event] = ["head_sha", "branch", "event"].map(
            (name) => filters.get(name),
          );
          return {
            workflow_runs: runs.filter(
              (r) =>
                (!commit || r.head_sha === commit) &&
                (!branch || r.head_branch === branch) &&
                (!event || r.event === event),
            ),
          };
        }
        const id = Number(/runs\/(\d+)$/.exec(route)?.[1]);
        return { ...runs.find((r) => r.id === id) };
      },
      write: async (route, request) => {
        did.push(route.split("/").at(-1) ?? "");
        const refused = refusals.shift();
        if (refused)
          throw new Error(`GitHub answered ${refused} for ${route}.`);
        if (route.endsWith("/dispatches")) {
          assert.deepEqual(request?.body, { ref: "dev" });
          onStart();
        }
      },
      pushDev: () => void did.push("push"),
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
  const stops = async (
    expected: RegExp,
    ...given: Parameters<typeof release>
  ) => assert.match((await release(...given)).error ?? "released", expected);

  // A full run of the commit stands, from an earlier try or started by hand:
  // a commit's full run runs once.
  assert.deepEqual(await release([run(1, "success"), pushed(2)]), {
    error: null,
    did: [],
  });
  // A push's checks and a landing's run never stand for it, green or not:
  // the release starts the full run on dev and waits for it.
  const runs = [pushed(1), landing(2)];
  assert.deepEqual(
    await release(runs, { onStart: () => runs.push(run(3, "success")) }),
    { error: null, did: ["dispatches"] },
  );
  // GitHub's dev is elsewhere, so dev is pushed first; with --local it is not.
  const behind: Run[] = [];
  assert.deepEqual(
    await release(behind, {
      dev: other,
      onStart: () => behind.push(run(1, "success")),
    }),
    { error: null, did: ["push", "dispatches"] },
  );
  assert.deepEqual(await release([], { dev: other, push: false }), {
    error: "Push dev to GitHub so CI can test aaaaaaa first.",
    did: [],
  });
  // GitHub may refuse a start just after a push: it is sent again, but
  // another refusal stops the release, as does a run that never starts.
  const refused: Run[] = [];
  assert.deepEqual(
    await release(refused, {
      refusals: ["422"],
      onStart: () => refused.push(run(1, "success")),
    }),
    { error: null, did: ["dispatches", "dispatches"] },
  );
  await stops(/GitHub answered 500/, [], { refusals: ["500"] });
  await stops(/^CI did not start for aaaaaaa\.$/, []);
  // A first failure gets its one rerun, and the second stands.
  const again = run(1, "failure");
  const rerun = await release([again], {
    scenarios: "failure",
    later: [() => Object.assign(again, { run_attempt: 2 })],
  });
  assert.match(rerun.error ?? "", /^CI failed for aaaaaaa: Scenarios moved/);
  assert.deepEqual(rerun.did, ["rerun-failed-jobs"]);
  // A run still going is waited for, up to a limit.
  const going = run(1, null);
  await stops(/CI failed/, [going, pushed(2)], {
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
  await stops(/did not finish within 90 minutes/, [run(1, null)], {
    scenarios: "in_progress",
  });
  // A run that left a job out, was cancelled, or that a full run of a later
  // commit took over ships nothing; a push's run never takes one over.
  await stops(/left out Scenarios moved on Windows/, [run(1, "success")], {
    scenarios: "skipped",
  });
  await stops(/^CI ended as cancelled[^]*Start a fresh full run with: gh/, [
    run(1, "cancelled"),
    run(2, "success", { event: "push", head_sha: other }),
  ]);
  // The fresh full run that message asks for is the one the next try takes.
  assert.deepEqual(await release([run(1, "cancelled"), run(2, "success")]), {
    error: null,
    did: [],
  });
  await stops(/passed only for bbbbbbb/, [
    run(1, "cancelled"),
    run(2, "success", { head_sha: other }),
  ]);
});
