import assert from "node:assert/strict";
import test from "node:test";
import type {
  GuidedState,
  Job,
  TranslationJob,
  TranslationState,
  WorkspaceSnapshot,
} from "../app/src/api/contracts.ts";
import {
  assistantStrip,
  guidedStrip,
  projectStrip,
  runRows,
  runsListShows,
  stripNeeded,
} from "../app/src/features/runs/runsView.ts";

const run = (fields: Partial<Job>) =>
  ({
    id: "run",
    mode: "translate",
    status: "complete",
    log: [],
    message: "",
    created: "2026-12-01T10:00:00Z",
    files: ["Map001.json"],
    ...fields,
  }) as Job;

const labels = (actions: { label: string }[] = []) =>
  actions.map((action) => action.label);

const apiRun = (fields: Partial<TranslationJob>) =>
  ({
    id: "api",
    kind: "translation",
    mode: "live",
    status: "ready",
    approved: false,
    superseded: false,
    message: "",
    created: "2026-12-01T09:00:00Z",
    units: 4,
    usage: {},
    batches: [],
    issues: [],
    quote: { cost: 0.5, model: "model" },
    ...fields,
  }) as unknown as TranslationJob;

const idle = { active: false, providerEnabled: true };

const guidedProject = { id: "p", method: "guided" };

/** The snapshot of project "p" with these runs. */
const snapshot = (
  guided: GuidedState | null,
  translation: TranslationState | null = null,
  running = false,
) =>
  ({
    application: { running },
    guided: guided && { ...guided, projectId: "p" },
    translation: translation && { ...translation, projectId: "p" },
  }) as unknown as WorkspaceSnapshot;

const atProvider = {
  provider: "openrouter",
  status: "in_progress",
  total: 2,
  counts: {},
};

test("a Guided strip leads with what waits for the user and offers each Batch's cancel", () => {
  for (const hidden of [
    run({ mode: "estimate", status: "ready" }),
    run({ temporary: true, status: "failed" }),
    run({ status: "complete" }),
  ])
    assert.equal(guidedStrip(hidden), null);
  const failed = guidedStrip(run({ status: "failed", message: "Timed out" }))!;
  assert.deepEqual(
    [failed.status, failed.title, failed.detail, labels(failed.actions)],
    ["failed", "Run failed", "Timed out", ["Review resume"]],
  );
  // A run whose connection was removed can only fail to resume, so it says
  // what to do instead and Lines stops listing it as waiting for the user.
  const stranded = guidedStrip(
    run({
      status: "failed",
      message: "The connection this run used was removed. Timed out.",
      resumeUnavailable: true,
    }),
  );
  assert.deepEqual(
    [stranded?.title, stranded?.detail, labels(stranded?.actions)],
    ["Run failed", "The connection this run used was removed. Timed out.", []],
  );
  assert.equal(stripNeeded(stranded), false);
  // The backend refuses a resume while the app is busy with other work.
  assert.equal(
    guidedStrip(run({ status: "failed" }), true)!.actions[0].disabled,
    "Wait for the current work to finish.",
  );
  const live = guidedStrip(run({ status: "running" }))!;
  assert.deepEqual(labels(live.actions), ["Stop translation"]);
  assert.equal(live.status, "active");
  const batch = run({
    mode: "batch",
    status: "running",
    phase: "poll_status",
    process: {
      errors: [],
      remaining: 3,
      queueStopped: true,
      queueCanContinue: false,
      batches: [
        { ...atProvider, id: "first" },
        { ...atProvider, id: "retry", clarification: true },
      ],
    },
  } as Partial<Job>);
  const several = guidedStrip(batch)!;
  assert.deepEqual(labels(several.actions), [
    "Cancel Batch 1…",
    "Cancel the clarification retry Batch…",
    "Continue queued work",
  ]);
  assert.equal(
    several.actions[2].disabled,
    "This queue can no longer continue.",
  );
  // A cost review waits for the user, so it comes first.
  const review = guidedStrip({
    ...batch,
    status: "waiting",
    approval: { token: "t", kind: "batch", detail: {} },
  } as Job)!;
  assert.deepEqual(
    [review.status, review.actions[0].label, review.actions[0].needsYou],
    ["review", "Review cost", true],
  );
  // Paid work the provider never confirmed warns of what may be billed.
  const unsure = guidedStrip(
    run({
      mode: "batch",
      status: "failed",
      process: { errors: [], retryBlocked: true, uncertain: 2, batches: [] },
    } as Partial<Job>),
  )!;
  assert.equal(unsure.title, "Not sure the Batch was sent");
  assert.match(unsure.detail, /2 requests may have been billed/);
  // The Runs list says the same of it.
  const [row] = runRows(
    guidedProject,
    snapshot({
      runs: [
        run({
          mode: "batch",
          status: "failed",
          process: {
            errors: [],
            retryBlocked: true,
            uncertain: 2,
            batches: [],
          },
        } as Partial<Job>),
      ],
    } as unknown as GuidedState),
  );
  assert.deepEqual(
    [row.status, row.outcome, row.detail],
    [unsure.status, unsure.title, unsure.detail],
  );
});

test("Lines shows the run that waits for the user before a newer one that only runs", () => {
  const guided = {
    runs: [
      run({ id: "newer", status: "running", created: "2026-12-02T00:00:00Z" }),
      run({ id: "older", status: "stopped" }),
      run({ id: "done", status: "complete", created: "2026-12-03T00:00:00Z" }),
    ],
  } as unknown as GuidedState;
  assert.equal(projectStrip(guidedProject, snapshot(guided))?.run, "older");
  // Another project's runs are not this one's.
  assert.equal(
    projectStrip({ ...guidedProject, id: "other" }, snapshot(guided)),
    null,
  );
  guided.runs = guided.runs.filter((item) => item.id !== "older");
  assert.equal(projectStrip(guidedProject, snapshot(guided))?.run, "newer");
});

test("an Assistant-led estimate is approved at once only where its cost shows", () => {
  const quote = apiRun({});
  const away = assistantStrip(quote, idle)!;
  assert.deepEqual(labels(away.actions), ["Approve…", "Discard estimate"]);
  assert.match(away.detail, /^\$0\.50 estimated · Nothing is sent/);
  const shown = assistantStrip(quote, idle, true)!;
  assert.equal(shown.actions[0].label, "Approve and start Live");
  assert.doesNotMatch(shown.detail, /\$/);
  // Another run working, an outdated estimate and a superseded one can't
  // be approved.
  assert.equal(
    assistantStrip(quote, { ...idle, active: true })!.actions[0].disabled,
    "Wait for the current work to finish.",
  );
  const outdated = assistantStrip(
    apiRun({ settings_changed: true }),
    idle,
    true,
  )!;
  assert.deepEqual(
    [outdated.status, labels(outdated.actions)],
    ["outdated", ["Discard estimate"]],
  );
  assert.deepEqual(
    labels(assistantStrip(apiRun({ superseded: true }), idle)!.actions),
    ["Discard estimate"],
  );
  const running = assistantStrip(
    apiRun({ approved: true, status: "running", held_back: true }),
    idle,
  )!;
  assert.deepEqual(labels(running.actions), [
    "Pause at the next safe point",
    "Cancel unsent requests",
  ]);
  const unsure = assistantStrip(
    apiRun({
      approved: true,
      status: "uncertain",
      issues: [{ index: 2, id: "scene", state: "uncertain" }],
    } as Partial<TranslationJob>),
    idle,
  )!;
  assert.deepEqual(
    [unsure.title, unsure.actions[0].kind, unsure.actions[0].needsYou],
    ["Not sure a request was sent", "allow-quote", true],
  );
});

test("the Runs list holds every paid run newest first, with actions only for the method in use", () => {
  const guided = {
    runs: [
      run({ id: "estimate", mode: "estimate", status: "ready" }),
      run({ id: "stopped", status: "stopped" }),
      run({
        id: "review",
        mode: "batch",
        status: "waiting",
        created: "2026-12-01T12:00:00Z",
        approval: { token: "t", kind: "batch", detail: {} },
      } as Partial<Job>),
      run({
        id: "kept",
        created: "2026-12-03T00:00:00Z",
        outputs: { "Map001.json": "retained" },
        outputsAvailable: true,
      } as Partial<Job>),
      run({ id: "prepared", mode: "batch", temporary: true, status: "failed" }),
    ],
  } as unknown as GuidedState;
  // A failed flow links to the Runs list only when the list holds its run;
  // a failed estimate has none.
  assert.deepEqual(
    [undefined, "estimate", "prepared", "gone", "stopped"].map((id) =>
      runsListShows(guided.runs, id),
    ),
    [false, false, false, false, true],
  );
  const translation = {
    jobs: [
      apiRun({ id: "quote", created: "2026-12-02T00:00:00Z" }),
      apiRun({ id: "unapproved", status: "canceled" }),
      apiRun({
        id: "earlier",
        own: false,
        approved: true,
        status: "stopped",
        usage_cost: 0.25,
        created: "2026-11-30T00:00:00Z",
      }),
    ],
    lifecycle: {},
    active: false,
    providerEnabled: true,
  } as unknown as TranslationState;
  const guidedRows = runRows(guidedProject, snapshot(guided, translation));
  assert.deepEqual(
    guidedRows.map((row) => row.run),
    ["kept", "quote", "review", "stopped", "earlier"],
  );
  const byId = Object.fromEntries(guidedRows.map((row) => [row.run, row]));
  assert.deepEqual(labels(byId.kept.actions), ["Reapply output"]);
  assert.deepEqual(
    [byId.review.outcome, labels(byId.review.actions)],
    ["Waiting for approval", ["Review cost"]],
  );
  assert.deepEqual(labels(byId.stopped.actions), ["Review resume"]);
  assert.deepEqual(byId.quote.actions, []);
  assert.equal(byId.earlier.cost, "$0.25");
  const len = Object.fromEntries(
    runRows(
      { ...guidedProject, method: "len" },
      snapshot(guided, translation),
    ).map((row) => [row.run, row]),
  );
  assert.deepEqual(len.stopped.actions, []);
  assert.deepEqual(labels(len.quote.actions), ["Approve…", "Discard estimate"]);
  // A run from before the last start over stays listed, without actions.
  assert.deepEqual(len.earlier.actions, []);
  // The list's read of every run holds those past the poll's newest, and
  // the poll's copy of a run it carries replaces the read's.
  const read = runRows(
    { ...guidedProject, method: "len" },
    snapshot(guided, translation),
    [
      apiRun({ id: "earlier", own: false, approved: true, status: "complete" }),
      apiRun({
        id: "older",
        approved: true,
        status: "complete",
        usage_cost: 1.5,
        created: "2026-11-01T00:00:00Z",
      }),
    ],
  );
  assert.deepEqual(
    read.slice(-2).map((row) => [row.run, row.cost]),
    [
      ["earlier", "$0.25"],
      ["older", "$1.50"],
    ],
  );
  // A run that may have been billed reads as its strip does, not Failed.
  const unsure = runRows(
    { ...guidedProject, method: "len" },
    snapshot(null, {
      ...translation,
      jobs: [
        apiRun({
          id: "batch",
          mode: "batch",
          approved: true,
          status: "failed",
          batches: [{ state: "unmatched" }],
        } as Partial<TranslationJob>),
        apiRun({
          id: "live",
          approved: true,
          status: "failed",
          issues: [{ index: 0, id: "scene", state: "uncertain" }],
        } as Partial<TranslationJob>),
      ],
    } as unknown as TranslationState),
  );
  assert.deepEqual(
    unsure.map((row) => [row.run, row.status, row.outcome]),
    [
      ["batch", "warning", "Not sure a Batch was sent"],
      ["live", "warning", "Not sure a request was sent"],
    ],
  );
  assert.match(unsure[0].detail, /may be billed/);
  // While the app is busy, an older run's resume waits for it.
  const busy = runRows(guidedProject, snapshot(guided, translation, true));
  assert.equal(
    busy.find((row) => row.run === "stopped")!.actions[0].disabled,
    "Wait for the current work to finish.",
  );
});
