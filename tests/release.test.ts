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
  pushMirrors,
  requireCI,
  shipping,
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

test("a release opens by naming the commits since the last stable release it contains and the notes it ships", (t) => {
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
  const first = commit("first");
  assert.equal(
    shipping(git, "2.0.0", first, []),
    `Releasing 2.0.0 from dev at ${first.slice(0, 8)}, 1 commit, the first release, with no notes.`,
  );
  run("tag", "v2.0.0");
  commit("fix");
  run("tag", "v2.0.1-beta.1");
  // A newer release dev never held is not where dev's commits start.
  run("switch", "-q", "-c", "side");
  commit("side");
  run("tag", "v2.0.5");
  run("switch", "-q", "dev");
  const head = commit("feature");
  const notes = [
    { kind: "Added", items: ["**Progress:** a new view."] },
    { kind: "Fixed", items: ["**Set up:** a fix.", "**Batch:** another."] },
  ];
  const at = head.slice(0, 8);
  assert.equal(
    shipping(git, "2.1.0", head, notes),
    [
      `Releasing 2.1.0 from dev at ${at}, 2 commits since v2.0.0 (v2.0.0..${at}), with these notes:`,
      "### Added",
      "",
      "- **Progress:** a new view.",
      "",
      "### Fixed",
      "",
      "- **Set up:** a fix.",
      "- **Batch:** another.",
    ].join("\n"),
  );
});

test("a release pushes main, dev and its tag to every mirror and reads each back, naming a mirror that refused or could not be reached", async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-release-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const run = (cwd: string, ...args: string[]) => {
    const result = gitIn(cwd)(args);
    assert.equal(result.status, 0, result.stderr);
    return result.stdout.trim();
  };
  const checkout = path.join(dir, "checkout");
  const bare = (name: string) => path.join(dir, name, "DazedTL.git");
  for (const name of ["one", "two"]) {
    run(dir, "init", "-q", "--bare", bare(name));
    // Its own hooks, whatever hooks the machine's Git uses.
    run(bare(name), "config", "core.hooksPath", path.join(bare(name), "hooks"));
  }
  run(dir, "init", "-q", "-b", "dev", checkout);
  for (const [name, value] of [
    ["user.name", "t"],
    ["user.email", "t@t"],
    ["commit.gpgsign", "false"],
    ["tag.gpgsign", "false"],
    ["core.hooksPath", "/dev/null"],
  ])
    run(checkout, "config", name, value);
  fs.mkdirSync(path.join(checkout, "release"));
  fs.writeFileSync(
    path.join(checkout, "release", "mirrors.json"),
    JSON.stringify(
      ["one", "two"].map((name) => ({
        name,
        type: "git",
        url: `file://${path.join(dir, name, "DazedTL")}`,
      })),
    ),
  );
  run(checkout, "remote", "add", "all", `file://${bare("one")}`);
  for (const name of ["one", "two"])
    run(
      checkout,
      "remote",
      "set-url",
      "--add",
      "--push",
      "all",
      `file://${bare(name)}`,
    );
  const release = (version: string) => {
    run(checkout, "commit", "-q", "--allow-empty", "-m", version);
    run(checkout, "branch", "-f", "main");
    run(checkout, "tag", "-a", `v${version}`, "-m", version);
    return ["refs/heads/main", "refs/heads/dev", `refs/tags/v${version}`];
  };
  const held = (name: string, refs: string[]) =>
    refs.map((ref) =>
      gitIn(bare(name))([
        "rev-parse",
        "--verify",
        "--quiet",
        ref,
      ]).stdout.trim(),
    );
  const ours = (refs: string[]) =>
    refs.map((ref) => run(checkout, "rev-parse", ref));

  const first = release("1.0.0");
  assert.deepEqual(pushMirrors(gitIn(checkout), checkout, first), []);
  for (const name of ["one", "two"])
    assert.deepEqual(held(name, first), ours(first));
  const [main, dev] = ours(first);

  // A mirror that refuses the push, at length: the others still get
  // everything.
  const hook = path.join(bare("two"), "hooks", "pre-receive");
  fs.writeFileSync(
    hook,
    "#!/bin/sh\necho refused by two >&2\nseq 20 >&2\nexit 1\n",
    { mode: 0o755 },
  );
  const second = release("1.0.1");
  const refused = pushMirrors(gitIn(checkout), checkout, second);
  assert.match(
    refused[0],
    /^ {2}two \(file:\/\/.+\) lacks main, dev and v1\.0\.1 as this checkout has them$/,
  );
  // Git's words on why: the server's first, each ref it turned down, and only
  // a few of the server's lines.
  const turnedDown = (ref: string) =>
    new RegExp(`! \\[remote rejected\\] +${ref} -> ${ref}`);
  for (const words of [
    /^ {4}remote: refused by two$/,
    ...["main", "dev", "v1\\.0\\.1"].map(turnedDown),
  ])
    assert.ok(
      refused.some((line) => line.match(words)),
      `${words} in:\n${refused.join("\n")}`,
    );
  assert.ok(refused.filter((line) => /^ {4}remote:/.test(line)).length <= 8);
  assert.deepEqual(held("one", second), ours(second));
  assert.deepEqual(held("two", second), [main, dev, ""]);

  // Run again once it takes pushes, the release is finished there.
  fs.rmSync(hook);
  assert.deepEqual(pushMirrors(gitIn(checkout), checkout, second), []);
  assert.deepEqual(held("two", second), ours(second));

  // A mirror out of reach is named too.
  fs.renameSync(path.join(dir, "two"), path.join(dir, "gone"));
  const third = release("1.0.2");
  const [unreachable, ...why] = pushMirrors(gitIn(checkout), checkout, third);
  assert.match(unreachable, /^ {2}two \(file:\/\/.+\) could not be read$/);
  // Its cause, which Git says first, ahead of its advice on access rights.
  assert.match(why[0], /^ {4}fatal: .*does not appear to be a git repository/);
  assert.deepEqual(held("one", third), ours(third));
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
      upgrade = "success",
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
              { name: "Upgrade test (windows-2025)", conclusion: upgrade },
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
    upgrade: "failure",
    later: [() => Object.assign(again, { run_attempt: 2 })],
  });
  assert.match(rerun.error ?? "", /^CI failed for aaaaaaa: Upgrade test/);
  assert.deepEqual(rerun.did, ["rerun-failed-jobs"]);
  // A run still going is waited for, up to a limit.
  const going = run(1, null);
  await stops(/CI failed/, [going, pushed(2)], {
    upgrade: "failure",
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
    upgrade: "in_progress",
  });
  // A run that left a job out, was cancelled, or that a full run of a later
  // commit took over ships nothing; a push's run never takes one over.
  await stops(/left out Upgrade test on Windows/, [run(1, "success")], {
    upgrade: "skipped",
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
