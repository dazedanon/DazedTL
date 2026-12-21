import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import {
  acquireLock,
  changedPaths,
  evaluationCommand,
  evaluationDue,
  gitIn,
  LockBusy,
  lockRef,
  platformSensitive,
  releaseLock,
  riskPaths,
  sharingCheckouts,
} from "../scripts/land-lock.mjs";
import { spawnSync } from "node:child_process";
import {
  finishHandOff,
  formatBranch,
  handOff,
  land,
  mergeDev,
  readReview,
  reviewedHead,
  timer,
  unevaluated,
  untrailedFixes,
  waitForApp,
  onWindows,
} from "../scripts/land.mjs";
import { addRelease, notesTemplate } from "../scripts/changelog.mjs";
import { startRun } from "../scripts/testkit/receipts.mjs";

test("a landing waits for a live lock, takes over a dead or unrenewed one and tells the user of a long wait once", async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-land-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const git = gitIn(dir);
  git(["init", "-q"]);
  let clock = 0;
  const context = {
    now: () => clock,
    namespace: "pid:[1]",
    alive: (pid: number) => pid === 10,
  };
  const who = (pid: number) => ({ pid, branch: `work-${pid}`, worktree: dir });
  await acquireLock(git, who(9), context);
  // Pid 9 is gone, so the next lander takes over at once.
  const ten = await acquireLock(git, who(10), {
    ...context,
    wait: async () => assert.fail("waited for a dead holder"),
    notify: () => assert.fail("told the user of no wait"),
  });
  // Pid 10 lives; after 21 minutes without renewing, it loses the lock anyway.
  let waits = 0;
  const notices: string[] = [];
  const eleven = await acquireLock(git, who(11), {
    ...context,
    wait: async () => {
      waits++;
      clock += 7 * 60_000;
    },
    notify: (line: string) => notices.push(line),
  });
  assert.equal(waits, 3);
  // Once past 5 minutes and once at the end, not on every poll.
  assert.equal(notices.length, 2);
  assert.match(notices[1], /^Took over/);
  assert.equal(eleven.holder.started, new Date(21 * 60_000).toISOString());
  // A waiter with a limit gives up on a live holder rather than wait on.
  await assert.rejects(
    acquireLock(git, who(12), {
      ...context,
      alive: () => true,
      limit: 10 * 60_000,
      wait: async () => {
        clock += 7 * 60_000;
      },
    }),
    LockBusy,
  );
  // The holder it replaced cannot release the new one.
  assert.equal(releaseLock(git, ten), false);
  assert.equal(releaseLock(git, eleven), true);
  assert.equal(git(["rev-parse", "-q", "--verify", lockRef]).stdout, "");
});

test("a landing waits for a DazedTL that runs from the checkout itself, telling the user once when it starts and once when it ends", async () => {
  const backend = path.join("/main", "backend", "dazedtl", "api", "server.py");
  let polls = 3;
  let waits = 0;
  const told: string[] = [];
  const waited = await waitForApp(
    "/main",
    {
      processes: () =>
        polls-- > 0 ? `/main/.venv/bin/python -I -u ${backend}` : "",
      wait: async () => waits++,
    },
    (line) => told.push(line),
  );
  assert.equal(waited, true);
  assert.equal(waits, 3);
  assert.equal(told.length, 2);
  // A closed DazedTL, or one running from the checkout's copy, holds nothing
  // up and tells nothing, though its Electron is the checkout's.
  const copy = path.join("/main", ".runtime", "run");
  for (const processes of [
    "",
    [
      `/main/app/node_modules/electron/dist/electron ${copy}/app`,
      `${copy}/.venv/bin/python -I -u ${copy}/backend/dazedtl/api/server.py`,
    ].join("\n"),
  ])
    assert.equal(
      await waitForApp(
        "/main",
        { processes: () => processes, wait: async () => assert.fail() },
        () => assert.fail(),
      ),
      false,
    );
});

test("a landing's timing line gives the total and each stage reached", () => {
  let clock = 0;
  const time = timer(() => clock);
  clock = 4_000;
  time.lap("lock wait");
  clock = 5_000;
  time.lap("merge");
  clock = 95_400;
  time.lap("test");
  assert.equal(
    time.summary(),
    "Took 95 s: lock wait 4 s, merge 1 s, test 90 s.",
  );
});

test("a conflicting merge of dev stays in progress with the release notes merged by kind", async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-land-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const git = gitIn(dir);
  const write = (file: string, text: string) => {
    fs.mkdirSync(path.dirname(path.join(dir, file)), { recursive: true });
    fs.writeFileSync(path.join(dir, file), text);
  };
  const notes = (...fixed: string[]) =>
    `${notesTemplate}\n### Fixed\n\n${fixed.map((line) => `- ${line}`).join("\n")}\n`;
  const commit = (message: string) => {
    git(["add", "-A"]);
    git(["commit", "-qm", message]);
  };
  git(["init", "-q", "-b", "dev"]);
  git(["config", "user.name", "Test"]);
  git(["config", "user.email", "test@example.com"]);
  write("release/.gitattributes", "/notes.md merge=dazedtl-notes\n");
  write("release/notes.md", notes("Base."));
  write("code.py", "value = 0\n");
  commit("base");
  git(["switch", "-qc", "work"]);
  write("release/notes.md", notes("Base.", "Work."));
  write("code.py", "value = 1\n");
  commit("work");
  git(["switch", "-q", "dev"]);
  write("release/notes.md", notes("Base.", "Dev."));
  write("code.py", "value = 2\n");
  commit("dev");
  git(["switch", "-q", "work"]);

  const result = await mergeDev(
    git,
    dir,
    async () => assert.fail(),
    () => {},
  );
  assert.equal(result?.code, 2);
  assert.match(result?.report.join("\n") ?? "", /conflicts in code\.py\./);
  // Only the real conflict is left to resolve; a merge run again by hand
  // would conflict on the notes too.
  assert.equal(
    git(["diff", "--name-only", "--diff-filter=U"]).stdout,
    "code.py\n",
  );
  assert.equal(
    fs.readFileSync(path.join(dir, "release/notes.md"), "utf8"),
    notes("Base.", "Dev.", "Work."),
  );
});

test("merging dev stops on notes that reword a line dev has released, and says which", async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-land-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const git = gitIn(dir);
  const write = (file: string, text: string) => {
    fs.mkdirSync(path.dirname(path.join(dir, file)), { recursive: true });
    fs.writeFileSync(path.join(dir, file), text);
  };
  const changed = (line: string) =>
    `${notesTemplate}\n### Changed\n\n- ${line}\n`;
  const commit = (message: string) => {
    git(["add", "-A"]);
    git(["commit", "-qm", message]);
  };
  git(["init", "-q", "-b", "dev"]);
  git(["config", "user.name", "Test"]);
  git(["config", "user.email", "test@example.com"]);
  write("release/.gitattributes", "/notes.md merge=dazedtl-notes\n");
  write("release/notes.md", changed("Runs stop."));
  commit("base");
  git(["switch", "-qc", "work"]);
  write("release/notes.md", changed("Runs stop, and costs count."));
  commit("work");
  git(["switch", "-q", "dev"]);
  write("release/notes.md", notesTemplate);
  write(
    "CHANGELOG.md",
    addRelease("", {
      version: "1.0.0",
      date: "2026-01-01",
      sections: [{ kind: "Changed", items: ["Runs stop."] }],
      link: "L",
    }),
  );
  commit("release");
  git(["switch", "-q", "work"]);

  const result = await mergeDev(
    git,
    dir,
    async () => assert.fail(),
    () => {},
  );
  assert.equal(result?.code, 2);
  assert.match(
    result?.report.join("\n") ?? "",
    /conflicts in release\/notes\.md\.[^]*rewords a line 1\.0\.0 released: "Runs stop\."[^]*- Runs stop, and costs count\./,
  );
  // The branch's wording waits in the file to be resolved, not merged away.
  assert.equal(
    fs.readFileSync(path.join(dir, "release/notes.md"), "utf8"),
    changed("Runs stop, and costs count."),
  );
});

test("a landing commits what the formatter changed, and only that", async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-land-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const git = gitIn(dir);
  git(["init", "-q", "-b", "work"]);
  git(["config", "user.name", "Test"]);
  git(["config", "user.email", "test@example.com"]);
  fs.writeFileSync(path.join(dir, "code.mjs"), "let a=1\n");
  git(["add", "-A"]);
  git(["commit", "-qm", "work"]);
  // The stand-in formatter rewrites the file the way Prettier would.
  const format = async () => {
    fs.writeFileSync(path.join(dir, "code.mjs"), "let a = 1;\n");
    return { status: 0, output: "" };
  };
  assert.equal(await formatBranch(git, dir, format, () => {}), null);
  assert.equal(git(["log", "-1", "--format=%s"]).stdout, "style: format\n");
  assert.equal(git(["status", "--porcelain"]).stdout, "");
  // A formatted branch gets no commit.
  assert.equal(await formatBranch(git, dir, format, () => {}), null);
  assert.equal(git(["rev-list", "--count", "HEAD"]).stdout, "2\n");
});

test("a landing's review record holds its evaluation, or the criteria its author checked where none is due", () => {
  const record = (value: unknown) => readReview(JSON.stringify(value));
  assert.deepEqual(
    record({
      reviewer: "independent",
      reviews: 2,
      head: "abc1234",
      e2e: ["translated  --game choice-help+playable", "live"],
      findings: [
        {
          summary: "Off by one",
          severity: "blocking",
          outcome: "fixed",
          reason: "",
          review: 1,
        },
        { summary: "Typo", severity: "minor", outcome: "fixed", review: 2 },
        {
          summary: "Slow loop",
          severity: "minor",
          outcome: "overruled",
          reason: "The user keeps it",
          review: 2,
        },
      ],
    }),
    {
      reviewer: "independent",
      reviews: 2,
      head: "abc1234",
      e2e: ["translated --game choice-help+playable", "live"],
      findings: [
        {
          summary: "Off by one",
          severity: "blocking",
          outcome: "fixed",
          review: 1,
        },
        { summary: "Typo", severity: "minor", outcome: "fixed", review: 2 },
        {
          summary: "Slow loop",
          severity: "minor",
          outcome: "overruled",
          reason: "The user keeps it",
          review: 2,
        },
      ],
    },
  );
  // The author's own review no longer lands a branch.
  const evaluated = { reviewer: "independent", head: "abc1234", e2e: [] };
  for (const unreviewed of [
    { level: "high", head: "abc1234", findings: [] },
    { level: "high", reviewer: "author", head: "abc1234", findings: [] },
    { skipped: "Docs only" },
    null,
  ])
    assert.throws(() => record(unreviewed), /"reviewer": "independent"/);
  // A name such as HEAD would follow the branch past what was checked.
  for (const head of [undefined, "HEAD", "work"])
    assert.throws(
      () => record({ ...evaluated, head, findings: [] }),
      /hash of the head commit/,
    );
  // Every finding is fixed unless the user overrules it, with their reason.
  for (const outcome of ["dismissed", "overruled"])
    assert.throws(
      () =>
        record({
          ...evaluated,
          findings: [{ summary: "Slow loop", severity: "minor", outcome }],
        }),
      outcome === "dismissed"
        ? /Finding 1 .* needs an outcome of fixed, or overruled/
        : /Finding 1 .* overruled without a reason/,
    );
  // Each finding names the evaluation that reported it; more than three ran
  // only when the user let a landing go on after its third FAIL, as the
  // Discord intake's record of a landing saved mid-loop before evaluations
  // also shows, with the kinds of the time.
  for (const reviews of [0, 1.5, null])
    assert.throws(
      () => record({ ...evaluated, reviews, findings: [] }),
      /needs "reviews", how many evaluations ran, a whole number from 1/,
    );
  assert.equal(
    readReview(
      JSON.stringify({
        reviewer: "independent",
        reviews: 4,
        head: "abc1234",
        findings: [
          { summary: "A", kind: "risk", outcome: "fixed", review: 1 },
          { summary: "B", severity: "minor", outcome: "fixed", review: 4 },
        ],
      }),
      { intake: true },
    ).reviews,
    4,
  );
  for (const review of [0, 1.5, "2", null, 3, undefined])
    assert.throws(
      () =>
        record({
          ...evaluated,
          reviews: 2,
          findings: [
            {
              summary: "Off by one",
              severity: "minor",
              outcome: "fixed",
              review,
            },
          ],
        }),
      /Finding 1 .* needs a review number from 1 to 2/,
    );
  for (const finding of [
    { summary: "Off by one", outcome: "fixed" },
    { summary: "Off by one", severity: "nit", outcome: "fixed" },
    { summary: "Off by one", kind: "nit", outcome: "fixed" },
  ])
    assert.throws(
      () => record({ ...evaluated, findings: [finding] }),
      /Finding 1 .* needs a severity of blocking or minor/,
    );
  // A FAIL's fixes land only once a fresh evaluator re-checked them; after
  // the third, only the user's overrule lands it.
  const blocking = (review: number, outcome = "fixed") => ({
    summary: "Breaks Undo",
    severity: "blocking",
    outcome,
    reason: "The user keeps it",
    review,
  });
  assert.throws(
    () => record({ ...evaluated, findings: [blocking(1)] }),
    /Evaluation 1 failed: a fresh evaluator re-checks its blocking findings/,
  );
  assert.throws(
    () => record({ ...evaluated, reviews: 3, findings: [blocking(3)] }),
    /Evaluation 3 failed, and a landing runs 3 before it stops: report to the user/,
  );
  for (const findings of [
    [blocking(1)],
    [blocking(1), { ...blocking(2), severity: "minor" }],
    [blocking(1), blocking(2, "overruled")],
  ])
    assert.equal(
      record({ ...evaluated, reviews: 2, findings }).findings.length,
      findings.length,
    );
  assert.equal(
    record({ ...evaluated, reviews: 3, findings: [blocking(3, "overruled")] })
      .reviews,
    3,
  );
  // The intake's records are held to the same rule, and carry no E2E runs,
  // which its worker names in the hand-off.
  const intakeRecord = {
    reviewer: "independent",
    head: "abc1234",
    findings: [{ summary: "Typo", severity: "minor", outcome: "fixed" }],
  };
  assert.deepEqual(readReview(JSON.stringify(intakeRecord), { intake: true }), {
    ...intakeRecord,
    reviews: 1,
    findings: [
      { summary: "Typo", severity: "minor", outcome: "fixed", review: 1 },
    ],
  });
  assert.throws(
    () =>
      readReview(JSON.stringify({ ...intakeRecord, findings: [blocking(1)] }), {
        intake: true,
      }),
    /Evaluation 1 failed/,
  );
  assert.throws(
    () => record(intakeRecord),
    /names the scenarios and live test its author ran as "e2e"/,
  );
  // Where no evaluation is due, the record holds the criteria its author
  // checked, and no findings.
  const unevaluatedRecord = {
    reviewer: "none",
    head: "abc1234",
    criteria: [" Docs say the new rule "],
    whyNoE2e: "Docs only",
  };
  assert.deepEqual(record(unevaluatedRecord), {
    reviewer: "none",
    reviews: 0,
    head: "abc1234",
    criteria: ["Docs say the new rule"],
    e2e: [],
    whyNoE2e: "Docs only",
    findings: [],
  });
  for (const criteria of [undefined, [], [" "], "Docs"])
    assert.throws(
      () => record({ ...unevaluatedRecord, criteria }),
      /needs "criteria", each acceptance criterion its author checked/,
    );
  assert.throws(
    () => record({ ...unevaluatedRecord, findings: [blocking(1)] }),
    /no evaluation has no findings/,
  );
  // Older records still read: a code-review level, kinds with dismissals,
  // marks and lenses, and up to three reviews.
  assert.deepEqual(
    record({
      ...evaluated,
      level: "high",
      reviews: 3,
      lenses: ["places-and-chains", "live-check"],
      findings: [
        {
          summary: "Off by one",
          kind: "bug",
          outcome: "fixed",
          userFacing: true,
          review: 1,
        },
        {
          summary: "Typo",
          kind: "quality",
          outcome: "dismissed",
          reason: "Fine",
          behavior: false,
          review: 3,
        },
      ],
    }),
    {
      ...evaluated,
      reviews: 3,
      findings: [
        { summary: "Off by one", kind: "bug", outcome: "fixed", review: 1 },
        {
          summary: "Typo",
          kind: "quality",
          outcome: "dismissed",
          reason: "Fine",
          review: 3,
        },
      ],
    },
  );
  // E2E runs are scenario.mjs's own arguments, with names it knows, or a
  // reason none ran.
  assert.deepEqual(
    record({ ...evaluated, e2e: undefined, whyNoE2e: " Docs ", findings: [] })
      .whyNoE2e,
    "Docs",
  );
  for (const [e2e, problem] of [
    [["no-such-scenario"], /no-such-scenario is no scenario/],
    [["translated --game choice-help+nope"], /nope is no game variant/],
    [["translated --game choice-help+"], /an empty name is no game variant/],
    [["translated --app"], /names --app; leave it out/],
    [["live --work logs"], /names --work; leave it out/],
    [
      ["translated --nope x"],
      /takes --game and --from and --slow-git-init once each, not --nope/,
    ],
    [["translated --game mz --game mv"], /once each, not --game/],
    [["live --upgrade-from"], /gives --upgrade-from no value/],
    [["live --game mz"], /takes --upgrade-from once each/],
    [[""], /a run is no text/],
    ["live", /names the scenarios/],
  ] as const)
    assert.throws(() => record({ ...evaluated, e2e, findings: [] }), problem);
  assert.throws(
    () =>
      record({ ...evaluated, e2e: ["live"], whyNoE2e: "Docs", findings: [] }),
    /keep one/,
  );
  assert.throws(
    () => record({ ...evaluated, whyNoE2e: " ", findings: [] }),
    /"whyNoE2e" is empty/,
  );
  assert.throws(() => record(evaluated), /findings list/);
  assert.throws(() => readReview("level: high"), /not JSON/);
  // A record saying none was due holds only where the rule marks nothing.
  const none = record(unevaluatedRecord);
  assert.equal(unevaluated(none, ["docs/development.md"]), null);
  assert.equal(
    unevaluated(record({ ...evaluated, findings: [] }), [
      "scripts/branches.mjs",
    ]),
    null,
  );
  assert.match(
    unevaluated(none, ["docs/development.md", "scripts/branches.mjs"]) ?? "",
    /marks this branch \(saved data: scripts\/branches\.mjs\)/,
  );
  // Screens and the landing scripts show their bugs or fail the next run, so
  // they call for no evaluation by themselves.
  assert.equal(
    unevaluated(none, ["app/src/ui/Row.tsx", "scripts/land.mjs"]),
    null,
  );
});

test("a landing's review covers every commit of the branch but merges of dev and the formatter's", async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-land-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const git = gitIn(dir);
  git(["init", "-q", "-b", "dev"]);
  git(["config", "user.name", "Test"]);
  git(["config", "user.email", "test@example.com"]);
  const commit = (file: string, text: string, message: string) => {
    fs.writeFileSync(path.join(dir, file), text);
    git(["add", "-A"]);
    git(["commit", "-qm", message]);
    return git(["rev-parse", "HEAD"]).stdout.trim();
  };
  commit("base.txt", "base\n", "base");
  git(["checkout", "-qb", "work"]);
  const reviewed = commit("code.mjs", "let a=1\n", "feat: work");
  // A landing merges dev in and commits what the formatter changed.
  git(["checkout", "-q", "dev"]);
  commit("other.txt", "other\n", "fix: other");
  git(["checkout", "-q", "work"]);
  git(["merge", "-q", "--no-edit", "dev"]);
  const format = async () => {
    fs.writeFileSync(path.join(dir, "code.mjs"), "let a = 1;\n");
    return { status: 0, output: "" };
  };
  assert.equal(await formatBranch(git, dir, format, () => {}), null);
  assert.equal(reviewedHead(git, reviewed.slice(0, 8)), reviewed);
  // A merge of another branch, or a fix made after the review such as for a
  // failed landing, is not reviewed.
  git(["checkout", "-qb", "side", `${reviewed}~1`]);
  commit("side.txt", "side\n", "feat: side");
  git(["checkout", "-q", "work"]);
  git(["merge", "-q", "--no-edit", "side"]);
  commit("code.mjs", "let a = 2;\n", "fix: later");
  assert.throws(
    () => reviewedHead(git, reviewed),
    /head;[^]*\n\w+ fix: later\n\w+ Merge branch 'side' into work$/,
  );
  git(["checkout", "-q", "dev"]);
  const elsewhere = commit("dev.txt", "dev\n", "fix: on dev");
  git(["checkout", "-q", "work"]);
  for (const head of [elsewhere, "no-such-commit"])
    assert.throws(() => reviewedHead(git, head), /not a commit on this branch/);
});

test("a landing refuses a fix of its own without the trailers saying where its bug came from and who found it", async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-land-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const git = gitIn(dir);
  git(["init", "-q", "-b", "dev"]);
  git(["config", "user.name", "Test"]);
  git(["config", "user.email", "test@example.com"]);
  // Each fix changes a test, so only these two trailers are in question.
  const commit = (message: string) => {
    fs.writeFileSync(path.join(dir, "tests", "code.txt"), message);
    git(["commit", "-qam", message]);
    return git(["rev-parse", "HEAD"]).stdout.trim();
  };
  fs.mkdirSync(path.join(dir, "tests"));
  fs.writeFileSync(path.join(dir, "tests", "code.txt"), "");
  git(["add", "-A"]);
  git(["commit", "-qm", "base"]);
  git(["checkout", "-qb", "work"]);
  const work = commit("feat: work");
  // dev's fixes landed under their own checks, so a merge of dev brings
  // in none the branch must answer for.
  git(["checkout", "-q", "dev"]);
  const elsewhere = commit("fix: on dev");
  git(["checkout", "-q", "work"]);
  git(["merge", "-q", "--no-edit", "-X", "theirs", "dev"]);
  assert.equal(untrailedFixes(git, "dev"), null);
  commit("fix(ui): bare");
  const reviewFile = path.join(dir, "..", `${path.basename(dir)}.json`);
  t.after(() => fs.rmSync(reviewFile, { force: true }));
  fs.writeFileSync(
    reviewFile,
    JSON.stringify({
      level: "high",
      reviewer: "independent",
      head: work,
      e2e: [],
      findings: [],
    }),
  );
  const logged: string[] = [];
  const deps = { log: (line: string) => logged.push(line) } as any;
  if (!onWindows(() => {})) {
    assert.equal(await land(dir, deps, reviewFile), 1);
    assert.match(
      logged.join("\n"),
      /lack the trailers[^]*\n\w{7} fix\(ui\): bare: no Introduced-by trailer; no Found-by trailer\n[^]*review, ci, scenario, playtest, discord, user, author[^]*new head in the review record/,
    );
  }
  const reword = (...trailers: string[]) =>
    git([
      "commit",
      "-q",
      "--amend",
      "-m",
      "fix(ui): bare",
      "-m",
      trailers.join("\n"),
    ]);
  // A note may follow a value, and a commit of the branch's own may be named.
  reword("Introduced-by: unknown, before the history", "Found-by: Discord");
  assert.equal(untrailedFixes(git, "dev"), null);
  // A record saying no evaluation was due lands no branch the evaluation
  // rule marks.
  if (!onWindows(() => {})) {
    fs.mkdirSync(path.join(dir, "scripts"));
    fs.writeFileSync(path.join(dir, "scripts", "branches.mjs"), "x\n");
    git(["add", "-A"]);
    git(["commit", "-qm", "feat: tooling"]);
    fs.writeFileSync(
      reviewFile,
      JSON.stringify({
        reviewer: "none",
        head: git(["rev-parse", "HEAD"]).stdout.trim(),
        criteria: ["The tooling works"],
        e2e: [],
      }),
    );
    logged.length = 0;
    assert.equal(await land(dir, deps, reviewFile), 1);
    assert.match(
      logged.join("\n"),
      /evaluation rule marks this branch \(saved data: scripts\/branches\.mjs\), so it lands only once an evaluator checked it/,
    );
    git(["reset", "-q", "--hard", "HEAD~1"]);
  }
  reword(`Introduced-by: ${work.slice(0, 8)}`, "Found-by: review");
  assert.equal(untrailedFixes(git, "dev"), null);
  // A commit named beside none says two things at once.
  reword("Introduced-by: none", `Introduced-by: ${work}`, "Found-by: review");
  assert.match(
    untrailedFixes(git, "dev") ?? "",
    /bare: Introduced-by none beside other values/,
  );
  reword(
    "Introduced-by: v2.61.0",
    `Introduced-by: ${elsewhere}`,
    "Found-by: somebody",
  );
  const refused = untrailedFixes(git, "refs/heads/dev") ?? "";
  assert.match(
    refused,
    /Introduced-by "v2\.61\.0" is no commit hash, unknown or none/,
  );
  assert.match(refused, /Found-by "somebody" is none of review,/);
  // dev's commit is merged in, so it is before the fix.
  assert.doesNotMatch(refused, new RegExp(`Introduced-by ${elsewhere}`));
  reword("Introduced-by: deadbeef1", "Found-by: user", "Found-by: ci");
  assert.match(
    untrailedFixes(git, "dev") ?? "",
    /2 Found-by trailers, not the one that found it; Introduced-by deadbeef1 names no commit Git can find/,
  );
});

test("a landing refuses a fix that changes no test unless an Untested trailer says why", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-land-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const git = gitIn(dir);
  git(["init", "-q", "-b", "dev"]);
  git(["config", "user.name", "Test"]);
  git(["config", "user.email", "test@example.com"]);
  const commit = (file: string, ...message: string[]) => {
    fs.mkdirSync(path.dirname(path.join(dir, file)), { recursive: true });
    fs.writeFileSync(path.join(dir, file), message.join("\n"));
    git(["add", "-A"]);
    git(["commit", "-q", ...message.flatMap((part) => ["-m", part])]);
  };
  commit("base.txt", "base");
  git(["checkout", "-qb", "work"]);
  const trailers =
    "Introduced-by: unknown\nFound-by: user\nSame-rule: none, by a grep";
  commit("backend/totals.py", "fix: count the last line", trailers);
  assert.match(
    untrailedFixes(git, "dev") ?? "",
    /count the last line: no test changed and no Untested trailer \(tests: tests\/, scripts\/testkit\/\)\n[^]*"Untested: <why>"/,
  );
  // A reason, a unit test or a scenario step each answer it.
  for (const [file, extra] of [
    ["app/view.css", "\nUntested: incidental CSS"],
    ["tests/test_totals.py", ""],
    ["scripts/testkit/scenarios.mjs", ""],
  ]) {
    git(["reset", "-q", "--hard", "dev"]);
    commit(file, "fix: count the last line", trailers + extra);
    assert.equal(untrailedFixes(git, "dev"), null, file);
  }
});

test("a landing refuses an app or backend fix that names no other path of its rule", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-land-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const git = gitIn(dir);
  git(["init", "-q", "-b", "dev"]);
  git(["config", "user.name", "Test"]);
  git(["config", "user.email", "test@example.com"]);
  git(["commit", "-q", "--allow-empty", "-m", "base"]);
  git(["checkout", "-qb", "work"]);
  const refusal = (file: string, ...sameRule: string[]) => {
    git(["reset", "-q", "--hard", "dev"]);
    for (const name of [file, "tests/test_patch.py"]) {
      fs.mkdirSync(path.dirname(path.join(dir, name)), { recursive: true });
      fs.writeFileSync(path.join(dir, name), "x");
    }
    git(["add", "-A"]);
    const trailers = ["Introduced-by: unknown", "Found-by: user", ...sameRule];
    git(["commit", "-qm", "fix: patch", "-m", trailers.join("\n")]);
    return untrailedFixes(git, "dev");
  };
  for (const file of ["backend/release.py", "app/src/Release.tsx"])
    assert.match(
      refusal(file) ?? "",
      /fix: patch: no Same-rule trailer\n[^]*"Same-rule: none, <the search that shows it>"/,
    );
  assert.match(
    refusal("backend/release.py", "Same-rule: none.") ?? "",
    /fix: patch: Same-rule none without the search/,
  );
  for (const sameRule of [
    ["Same-rule: none, git grep write_scope finds one caller"],
    ["Same-rule: setup.py, fixed here", "Same-rule: audit.py, test added"],
  ])
    assert.equal(refusal("backend/release.py", ...sameRule), null);
  assert.equal(refusal("scripts/land.mjs"), null);
});

test("a sandboxed worker hands off a checked branch without writing the main checkout, and --finish lands it", async (t) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-land-"));
  const main = path.join(root, "main");
  const clone = path.join(root, "clone");
  const mirror = path.join(root, "mirror.git");
  const github = path.join(root, "github.git");
  const dir = path.join(root, "handoff");
  // Undoes the worker's read-only view of the main checkout.
  const writable = () => spawnSync("chmod", ["-R", "u+w", main]);
  t.after(() => {
    writable();
    fs.rmSync(root, { recursive: true, force: true });
  });
  const atMain = gitIn(main);
  const atClone = gitIn(clone);
  const rev = (git: ReturnType<typeof gitIn>, ref: string) =>
    git(["rev-parse", ref]).stdout.trim();
  const commit = (top: string, file: string, text: string) => {
    const git = gitIn(top);
    fs.mkdirSync(path.dirname(path.join(top, file)), { recursive: true });
    fs.writeFileSync(path.join(top, file), text);
    git(["add", "-A"]);
    git(["commit", "-qm", `change ${file}`]);
    return rev(git, "HEAD");
  };
  fs.mkdirSync(main);
  atMain(["init", "-q", "-b", "dev"]);
  atMain(["config", "user.name", "Test"]);
  atMain(["config", "user.email", "test@example.com"]);
  gitIn(root)(["init", "-q", "--bare", mirror]);
  gitIn(root)(["init", "-q", "--bare", github]);
  commit(
    main,
    "release/mirrors.json",
    JSON.stringify([
      { name: "Mirror", type: "forgejo", url: mirror },
      { name: "GitHub", type: "github", url: `file://${github}` },
    ]),
  );
  gitIn(root)(["clone", "-q", "--no-hardlinks", main, clone]);
  atClone(["config", "user.name", "Test"]);
  atClone(["config", "user.email", "test@example.com"]);
  atClone(["switch", "-qc", "work"]);
  const reviewFile = path.join(root, "review.json");
  const review = (head: string) =>
    fs.writeFileSync(
      reviewFile,
      JSON.stringify({
        level: "high",
        reviewer: "independent",
        head,
        findings: [],
      }),
    );
  // The branches GitHub holds.
  const onGitHub = () =>
    gitIn(github)(["for-each-ref", "--format=%(refname)"]).stdout;
  // Git runs for real; the format, test, build and contract scripts pass.
  let appOpen = false;
  const logged: string[] = [];
  const deps = {
    run: async (cwd: string, command: string, args: string[]) => {
      if (command !== "git") return { status: 0, output: "" };
      const ran = spawnSync("git", args, { cwd, encoding: "utf8" });
      return { status: ran.status ?? 1, output: ran.stdout + ran.stderr };
    },
    processes: () =>
      appOpen
        ? `python ${path.join(main, "backend", "dazedtl", "api", "server.py")}`
        : "",
    read: null,
    wait: async () => {},
    log: (line: string) => logged.push(line),
    notify: () => {},
    onStop: () => {},
  };
  const handoffFile = path.join(dir, "handoff.json");
  const record = () => JSON.parse(fs.readFileSync(handoffFile, "utf8"));
  const refs = () => atMain(["for-each-ref"]).stdout;
  const finish = () => finishHandOff(main, deps, dir, reviewFile);

  // land.mjs refuses to run on Windows: there, both steps must refuse and change nothing.
  if (onWindows(() => {})) {
    const untouched = refs();
    assert.equal(await handOff(clone, deps, dir), 1);
    assert.equal(await finish(), 1);
    assert.equal(refs(), untouched);
    return;
  }

  // dev moved after the worker branched, so the hand-off merges it in.
  const work = commit(clone, "work.txt", "work\n");
  commit(clone, "scripts/setup.mjs", "setup\n");
  commit(clone, "scripts/branches.mjs", "branches\n");
  const base = commit(main, "dev.txt", "dev\n");
  const before = refs();
  spawnSync("chmod", ["-R", "a-w", main]);
  // The worker names the E2E it ran, and the reviews log keeps it.
  const ran = { e2e: ["translated --game playable --from HEAD~1", "live"] };
  assert.equal(await handOff(clone, deps, dir, ran), 0, logged.join("\n"));
  writable();
  const head = rev(atClone, "HEAD");
  assert.ok(
    logged.includes(`Handed off ${base.slice(0, 7)}..${head.slice(0, 7)}`),
  );
  const handoff = record();
  assert.deepEqual(handoff, { format: 1, branch: "work", head, base, ...ran });
  assert.equal(refs(), before);
  assert.equal(
    fs.existsSync(path.join(main, ".git", "dazedtl-reviews.jsonl")),
    false,
  );

  // The caller retries later while the user's DazedTL is open.
  review(head);
  appOpen = true;
  assert.equal(await finish(), 4);
  appOpen = false;
  // The review covers exactly the bundle, with nothing after it.
  review(work);
  logged.length = 0;
  assert.equal(await finish(), 1);
  assert.match(logged.join("\n"), /not the hand-off's head/);
  // A bundle holding another head than its record names lands nothing.
  fs.writeFileSync(handoffFile, JSON.stringify({ ...handoff, head: work }));
  logged.length = 0;
  assert.equal(await finish(), 1);
  assert.match(logged.join("\n"), /not the head/);
  // --finish keeps the names the worker's land.mjs checked against its own
  // branch, which may add a scenario dev lacks.
  const named = { ...handoff, e2e: [...ran.e2e, "added-by-the-branch"] };
  fs.writeFileSync(handoffFile, JSON.stringify(named));
  // A record saying no evaluation was due lands no hand-off the evaluation
  // rule marks.
  fs.writeFileSync(
    reviewFile,
    JSON.stringify({ reviewer: "none", head, criteria: ["Works"] }),
  );
  logged.length = 0;
  assert.equal(await finish(), 1);
  assert.match(
    logged.join("\n"),
    /evaluation rule marks this branch \(saved data: scripts\/branches\.mjs\)/,
  );
  review(head);
  // A main checkout with changes of its own takes it later.
  fs.writeFileSync(path.join(main, "dev.txt"), "local\n");
  assert.equal(await finish(), 5);
  atMain(["checkout", "--", "dev.txt"]);
  // A file of the main checkout's own in the branch's way never clears by
  // itself, so it is the hand-off's to fix, not a retry's.
  fs.writeFileSync(path.join(main, "work.txt"), "mine\n");
  assert.equal(await finish(), 1);
  fs.rmSync(path.join(main, "work.txt"));
  assert.equal(refs(), before);

  // A branch a session left on a mirror goes once dev has its commits. The
  // hand-off changes a platform-sensitive path and lands with no CI of its
  // own: GitHub gets dev alone.
  atMain(["push", "-q", mirror, `${base}:refs/heads/claude/stray`]);
  logged.length = 0;
  assert.equal(await finish(), 0, logged.join("\n"));
  assert.ok(
    logged.includes(`Landed ${base.slice(0, 7)}..${head.slice(0, 7)} on dev`),
  );
  assert.equal(fs.readFileSync(path.join(main, "work.txt"), "utf8"), "work\n");
  assert.equal(rev(gitIn(mirror), "dev"), head);
  assert.equal(
    gitIn(mirror)(["for-each-ref", "--format=%(refname)"]).stdout,
    "refs/heads/dev\n",
  );
  assert.equal(onGitHub(), "refs/heads/dev\n");
  assert.ok(
    logged.includes(
      "Deleted from Mirror the branches dev has or a Windows run left: claude/stray.",
    ),
    logged.join("\n"),
  );
  const entries = fs
    .readFileSync(path.join(main, ".git", "dazedtl-reviews.jsonl"), "utf8")
    .trim()
    .split("\n");
  assert.equal(entries.length, 1);
  assert.equal(JSON.parse(entries[0]).range, `${base}..${head}`);
  assert.deepEqual(JSON.parse(entries[0]).e2e, named.e2e);
  // Only dev moved: the fetched ref and the lock are gone.
  assert.equal(refs(), before.replace(base, head));

  logged.length = 0;
  assert.equal(await handOff(clone, deps, dir), 0);
  assert.ok(
    logged.includes(`Nothing to hand off: dev already has ${head.slice(0, 7)}`),
  );
  assert.equal(fs.existsSync(handoffFile), false);

  // dev moving after the checks sends the worker back to merge it.
  commit(clone, "scripts/setup.mjs", "more\n");
  // A platform-sensitive hand-off names the E2E its worker ran, or says why
  // none fits, before anything runs.
  logged.length = 0;
  assert.equal(await handOff(clone, deps, dir), 1);
  assert.match(
    logged.join("\n"),
    /platform-sensitive paths \(scripts\/setup\.mjs\)[^]*--why-no-e2e/,
  );
  assert.equal(fs.existsSync(handoffFile), false);
  const why = "The intake runs the worker's runs itself.";
  assert.equal(
    await handOff(clone, deps, dir, { whyNoE2e: why }),
    0,
    logged.join("\n"),
  );
  assert.deepEqual(record().e2e, []);
  assert.equal(record().whyNoE2e, why);
  assert.equal(record().base, head);
  review(record().head);
  // --finish refuses a record naming neither, as one written before they
  // were named.
  const reasoned = record();
  const { e2e: _e2e, whyNoE2e: _why, ...unnamed } = reasoned;
  fs.writeFileSync(handoffFile, JSON.stringify(unnamed));
  logged.length = 0;
  assert.equal(await finish(), 1);
  assert.match(logged.join("\n"), /its hand-off names each scenario/);
  fs.writeFileSync(handoffFile, JSON.stringify(reasoned));
  // This one changes no path the evaluation rule marks, a platform path
  // alone, so a record of the criteria its worker checked lands it.
  fs.writeFileSync(
    reviewFile,
    JSON.stringify({
      reviewer: "none",
      head: reasoned.head,
      criteria: ["Setup still runs"],
    }),
  );
  commit(main, "later.txt", "later\n");
  logged.length = 0;
  assert.equal(await finish(), 3);
  assert.match(logged.join("\n"), /^dev moved since the hand-off's checks/m);
  // A run with a name scenario.mjs doesn't know is refused, and leaves no
  // earlier hand-off behind to finish.
  logged.length = 0;
  assert.equal(await handOff(clone, deps, dir, { e2e: ["live --nope"] }), 1);
  assert.match(logged.join("\n"), /not --nope/);
  assert.equal(fs.existsSync(handoffFile), false);

  // A fix without its trailers is refused before anything else runs.
  commit(clone, "fix.txt", "fix\n");
  atClone(["commit", "-q", "--amend", "-m", "fix: unexplained"]);
  logged.length = 0;
  assert.equal(await handOff(clone, deps, dir), 1);
  assert.match(
    logged.join("\n"),
    /fix: unexplained: no Introduced-by[^]*Then hand off again\.$/,
  );
  assert.equal(fs.existsSync(handoffFile), false);
});

test("the platform rule marks every file a fix for Windows alone changed since 2026-09-15, and no other change", () => {
  // Each with the fix that changed it.
  const changed = [
    "START.sh", // 65720c07
    "scripts/bootstrap.ps1", // 65720c07
    "scripts/setup.mjs", // 65720c07
    "app/electron/main.cjs",
    "backend/dazedtl/system.py", // 3bb96dea
    "backend/dazedtl/stdio.py", // e0c1be6d
    "backend/dazedtl/translation/helper_command.py", // 3bb96dea
    "backend/dazedtl/translation/jobs.py", // 0f0c513f
    "backend/dazedtl/translation/ownership.py", // 0c98dc8a
    "backend/dazedtl/translation/files.py", // 70e017c5
    "backend/dazedtl/translation/release.py", // 0d9685fb
    "backend/dazedtl/translation/context_setup.py", // bed881be
    "backend/dazedtl/translation/start_over.py", // 3b11b377
    "backend/dazedtl/images/service.py", // fa247ab1
    "backend/dazedtl/compatibility/images.py", // bed881be
    "backend/dazedtl/compatibility/checkpoints.py", // b24adcff
    "backend/dazedtl/compatibility/checkpoint_commits.py", // b8b64a0d
    "backend/dazedtl/compatibility/game_write.py", // b8b64a0d
    "backend/dazedtl/compatibility/workflow_worker.py", // 849c37ab
    "backend/dazedtl/compatibility/manual_worker.py", // e0c1be6d
    "backend/dazedtl/engine/desktop/backend/manual.py", // cf3626b7
    "backend/dazedtl/engine/util/paths.py", // cdeb9094
    "backend/dazedtl/engine/util/subprocess_runner.py", // bbef7573
    "backend/dazedtl/engine/util/translation_task.py", // e0c1be6d
    "backend/dazedtl/engine/util/ace/rv2json.py", // 1da2d874
    "backend/dazedtl/engine/util/ace/game_ini.py", // 0fe0ae22
    "backend/dazedtl/engine/gameupdate/gameupdate/patch.ps1", // 1082c082
    "backend/dazedtl/engine/data/skills/game-translation/tools/Game Archives/KiriKiri XP3/pack_xp3.py", // bd5b26ca
    "scripts/project.py", // a895322f
    "scripts/backups.py",
    "scripts/testkit/group.mjs", // aae8644d
    "scripts/testkit/scenarios.mjs",
    ".github/workflows/ci.yml",
    // Platform code from its first day: the launch check starts a game and
    // reads its window through each desktop's own calls.
    "backend/dazedtl/game_launch/_windows.py",
    "backend/dazedtl/translation/launch_check.py",
    "backend/dazedtl/translation/launch_gate.py",
  ];
  const elsewhere = [
    "scripts/land.mjs",
    "app/src/features/guided/progress.ts",
    "backend/dazedtl/engine/modules/rpgmakermvmz.py",
    "backend/dazedtl/engine/data/skills/game-translation/SKILL.md",
    "docs/development.md",
    "tests/test_images.py",
  ];
  assert.deepEqual(platformSensitive([...elsewhere, ...changed]), changed);
});

test("a branch gets an evaluation for each risk its paths or its author mark, which the evaluation command lists", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-evaluation-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const git = gitIn(dir);
  git(["init", "-q", "-b", "dev"]);
  git(["config", "user.email", "test@example.com"]);
  git(["config", "user.name", "Test"]);
  git(["commit", "-q", "--allow-empty", "-m", "feat: base"]);
  git(["switch", "-q", "-c", "work"]);
  const write = (file: string) => {
    fs.mkdirSync(path.dirname(path.join(dir, file)), { recursive: true });
    fs.writeFileSync(path.join(dir, file), "x\n");
    git(["add", file]);
    git(["commit", "-q", "-m", `feat: ${file}`]);
  };
  write("backend/dazedtl/engine/modules/rpgmakermvmz.py");
  write("tests/app.test.ts");
  // A backend API change writes the generated contracts again.
  write("app/src/api/contracts.ts");
  write("docs/architecture.md");
  write("app/tsconfig.json");
  const none =
    "This branch changes no path the evaluation rule marks: unless you mark it a multi-area rework, a new screen or flow, or over about an hour of building, its checks and your checked criteria land it.";
  assert.deepEqual(evaluationCommand(git, ["evaluation", "dev", "work"]), {
    code: 0,
    lines: [
      none,
      "It changes no screen or user flow, so the Live check is not due.",
    ],
  });
  // What no path shows, its author marks.
  assert.deepEqual(
    evaluationDue(changedPaths(git, "dev", "work"), {
      marked: ["multi-area rework"],
    }),
    [{ risk: "multi-area rework", files: [] }],
  );
  // A screen and the landing scripts alone call for none; an evaluation
  // their author marks still runs the Live check.
  write("app/src/ui/Row.tsx");
  write("scripts/land.mjs");
  assert.deepEqual(evaluationCommand(git, ["evaluation", "dev", "work"]), {
    code: 0,
    lines: [
      none,
      "It changes a screen or user flow, so an evaluation you mark runs the Live check.",
    ],
  });
  write("backend/dazedtl/projects/store.py");
  write("backend/dazedtl/compatibility/batch_control.py");
  write("backend/dazedtl/translation/ownership.py");
  write("backend/dazedtl/settings/store.py");
  write("scripts/branches.mjs");
  assert.deepEqual(evaluationCommand(git, ["evaluation", "dev", "work"]), {
    code: 0,
    lines: [
      "This branch gets an evaluation before it lands, for these risks:",
      "  saved data:",
      "    backend/dazedtl/projects/store.py",
      "    scripts/branches.mjs",
      "  paid work:",
      "    backend/dazedtl/compatibility/batch_control.py",
      "  run ownership:",
      "    backend/dazedtl/translation/ownership.py",
      "  credentials:",
      "    backend/dazedtl/settings/store.py",
      "It changes a screen or user flow, so its evaluation runs the Live check.",
    ],
  });
  // A ref Git can't find never reads as a branch with nothing to evaluate.
  assert.equal(evaluationCommand(git, ["evaluation", "dev", "nope"]).code, 2);
  assert.equal(evaluationCommand(git, ["evaluation", "dev"]).code, 2);
  assert.equal(evaluationCommand(git, ["screens", "dev", "work"]).code, 2);
  // Nor do refs Git can't compare, such as an orphan branch's.
  git(["switch", "-q", "--orphan", "orphan"]);
  write("app/src/ui/Orphan.tsx");
  assert.equal(evaluationCommand(git, ["evaluation", "dev", "orphan"]).code, 2);
  assert.throws(
    () => changedPaths(git, "dev", "orphan"),
    /Git can't list what orphan changes since dev/,
  );
  // Each risk's paths name files the repository has, so a rename never
  // leaves a risk quietly unwatched.
  const tracked = gitIn(path.join(import.meta.dirname, ".."))(["ls-files"])
    .stdout.split("\n")
    .filter(Boolean);
  for (const { risk, paths } of riskPaths)
    for (const pattern of paths)
      assert.ok(
        tracked.some((file) => pattern.test(file)),
        `${risk}: ${pattern} matches no tracked file`,
      );
});

test("a platform-sensitive branch lands on its local checks once its record names its end-to-end tests, and says when dev's CI is red", async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-land-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const main = path.join(dir, "main");
  const work = path.join(dir, "work");
  const github = path.join(dir, "github.git");
  fs.mkdirSync(main);
  const atMain = gitIn(main);
  gitIn(dir)(["init", "-q", "--bare", github]);
  atMain(["init", "-q", "-b", "dev"]);
  atMain(["config", "user.name", "Test"]);
  atMain(["config", "user.email", "test@example.com"]);
  const commit = (top: string, file: string, text: string) => {
    fs.mkdirSync(path.dirname(path.join(top, file)), { recursive: true });
    fs.writeFileSync(path.join(top, file), text);
    gitIn(top)(["add", "-A"]);
    gitIn(top)(["commit", "-qm", `change ${file}`]);
    return gitIn(top)(["rev-parse", "HEAD"]).stdout.trim();
  };
  commit(
    main,
    "release/mirrors.json",
    JSON.stringify([
      { name: "GitHub", type: "github", url: `file://${github}` },
    ]),
  );
  atMain(["worktree", "add", "-q", "-b", "work", work]);
  // dev's CI runs on GitHub, newest first, whose checks failed on Windows.
  const devRuns: unknown[] = [];
  const read = async (route: string) =>
    route.includes("/jobs?")
      ? { jobs: [{ name: "Checks (windows-2025)", conclusion: "failure" }] }
      : { workflow_runs: devRuns };
  const logged: string[] = [];
  // The scripts a landing ran, in order.
  const ran: string[] = [];
  const deps = {
    // Git runs for real; the format, test and build scripts pass.
    run: async (cwd: string, command: string, args: string[]) => {
      if (command !== "git") {
        ran.push(path.basename(args[0]));
        return { status: 0, output: "" };
      }
      const done = spawnSync("git", args, { cwd, encoding: "utf8" });
      return { status: done.status ?? 1, output: done.stdout + done.stderr };
    },
    processes: () => "",
    read,
    wait: async () => {},
    log: (line: string) => logged.push(line),
    notify: () => {},
    onStop: () => {},
  };
  const reviewFile = path.join(dir, "review.json");
  const landReviewed = (head: string, e2e: string[]) => {
    fs.writeFileSync(
      reviewFile,
      JSON.stringify({ reviewer: "independent", head, e2e, findings: [] }),
    );
    logged.length = 0;
    return land(work, deps, reviewFile);
  };
  const dev = () => atMain(["rev-parse", "dev"]).stdout.trim();
  // land.mjs refuses to run on Windows, before it reads anything.
  if (onWindows(() => {})) {
    assert.equal(await landReviewed(dev(), ["live"]), 1);
    assert.deepEqual(ran, []);
    return;
  }

  const change = commit(work, "scripts/setup.mjs", "one\n");
  // Its record names the E2E its author ran, or says why none fits, before
  // anything runs.
  assert.equal(await landReviewed(change, []), 1);
  assert.match(
    logged.join("\n"),
    /platform-sensitive paths \(scripts\/setup\.mjs\)[^]*"whyNoE2e"/,
  );
  assert.deepEqual(ran, []);
  // A run it names counts once it finished on the files of the record's head.
  assert.equal(await landReviewed(change, ["live"]), 1);
  assert.match(
    logged.join("\n"),
    /no receipt for the files of its head [0-9a-f]{7}: live\./,
  );
  assert.deepEqual(ran, []);
  startRun(work, "live", {}).passed();
  // The last landing's checks failed on Windows: this one says so, with the
  // run, and lands on its own checks, with no CI of its own.
  const before = dev();
  devRuns.push({
    id: 900,
    head_sha: before,
    head_branch: "dev",
    path: ".github/workflows/ci.yml",
    status: "completed",
    conclusion: "failure",
    html_url: "https://github.test/dev",
    created_at: new Date(0).toISOString(),
  });
  assert.equal(await landReviewed(change, ["live"]), 0, logged.join("\n"));
  assert.equal(dev(), change);
  assert.equal(
    logged[0],
    `CI on dev failed for ${before.slice(0, 7)} (Checks on Windows): https://github.test/dev`,
  );
  assert.deepEqual(ran, ["format.mjs", "test.mjs", "build.mjs"]);
  assert.equal(
    gitIn(github)(["for-each-ref", "--format=%(refname)"]).stdout,
    "refs/heads/dev\n",
  );
});

test("a worktree or a shared clone finds the checkout whose Git it shares, a clone of its own none", (t) => {
  // The suite's first run in a new checkout starts from that checkout's
  // times (scripts/test.mjs): the Discord intake's copy for checks, a
  // --shared clone, ran every module whole and past the deadline.
  // The folders by their real paths, as the checkouts found are named: the
  // temp folder Windows' CI gives has the short name RUNNER~1 in it, which
  // only the native call resolves, and Git names the folder in full.
  const dir = fs.realpathSync.native(
    fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-sharing-")),
  );
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const main = path.join(dir, "main");
  fs.mkdirSync(main);
  const git = gitIn(main);
  git(["init", "-q", "-b", "dev"]);
  git(["config", "user.email", "test@example.com"]);
  git(["config", "user.name", "Test"]);
  git(["commit", "-q", "--allow-empty", "-m", "feat: base"]);
  const worktree = path.join(dir, "worktree");
  git(["worktree", "add", "-q", "-b", "work", worktree]);
  const clone = (name: string, from: string, ...options: string[]) => {
    const target = path.join(dir, name);
    git(["clone", "-q", ...options, from, target]);
    return target;
  };
  const shared = clone("shared", main, "--shared");
  const own = clone("own", main, "--no-local");
  // Another spelling of the same folders, through a link as through a
  // Windows short name: a clone made by it records that spelling.
  const alias = path.join(dir, "alias");
  fs.symlinkSync(dir, alias, "junction");
  const respelled = clone("respelled", path.join(alias, "main"), "--shared");
  const sharing = (top: string) => sharingCheckouts(gitIn(top), top);
  assert.deepEqual(sharing(main), []);
  assert.deepEqual(sharing(worktree), [main]);
  assert.deepEqual(sharing(shared), [main]);
  assert.deepEqual(sharing(own), []);
  assert.deepEqual(sharing(respelled), [main]);
  // The checkouts themselves reached by the other spelling.
  assert.deepEqual(sharing(path.join(alias, "main")), []);
  assert.deepEqual(sharing(path.join(alias, "worktree")), [main]);
  assert.deepEqual(sharing(path.join(alias, "shared")), [main]);
  // A checkout borrowed from that is gone is none to go by.
  fs.rmSync(main, { recursive: true, force: true });
  assert.deepEqual(sharing(shared), []);
});
