import assert from "node:assert/strict";
import test from "node:test";
import type {
  AssistantTaskRecord,
  Job,
  TranslationJob,
  WorkspaceSnapshot,
} from "../app/src/api/contracts.ts";
import { WorkAlerts } from "../app/src/app/workAlerts.ts";

const project = (method: "guided" | "len") => ({
  id: "game",
  name: "ホロウワルド",
  source: "/games/hollow",
  engine: "MVMZ",
  method,
  phase: "",
  available: true,
});

function guided(runs: Partial<Job>[], operations: Partial<Job>[] = []) {
  return {
    application: { project: project("guided") },
    assistantTasks: [],
    translation: { projectId: "game", jobs: [], lifecycle: {} },
    guided: {
      projectId: "game",
      runs,
      operations,
      estimates: {},
      phaseRuns: {},
      readiness: { qa: { current: false, applied: false, questions: [] } },
    },
  } as unknown as WorkspaceSnapshot;
}

test("Guided work the user may have left alerts once when it ends or waits, unless it was short", () => {
  const alerts = new WorkAlerts();
  const run = (status: string, extra: Partial<Job> = {}) => ({
    id: "maps",
    status,
    mode: "translate",
    logicalPhase: "dialogue" as const,
    log: [],
    message: "",
    ...extra,
  });
  const at = (
    seconds: number,
    runs: Partial<Job>[],
    steps: Partial<Job>[] = [],
  ) => alerts.observe(guided(runs, steps), seconds * 1000);
  // Opening a game only notes where its work stands.
  assert.equal(at(0, [run("complete")]), null);
  at(1, [run("running")]);
  at(6, [run("running")]);
  const saved = [
    run("complete", {
      availableOutputs: ["Map001.json"],
      changedOutputs: ["Map001.json"],
    }),
  ];
  // Another step may still follow the run.
  assert.equal(at(20, saved), null);
  assert.deepEqual(at(24.5, saved), {
    title: "ホロウワルド",
    lines: ["Maps & events · Live · Output saved"],
  });
  // Set up's steps run one after another, each shorter than the wait, and
  // call the user back once, after the last.
  const step = (id: string, status: string) => ({
    id,
    label: id,
    status,
    log: [],
    message: "",
  });
  for (const [seconds, steps] of [
    [30, [step("Back up original game", "running")]],
    [33.5, [step("Back up original game", "complete")]],
    [34.5, [step("Prepare game files", "running")]],
    [
      38,
      [
        step("Prepare game files", "complete"),
        step("Save game version", "running"),
      ],
    ],
    [41, [step("Save game version", "running")]],
    [42, [step("Save game version", "complete")]],
  ] as const)
    assert.equal(at(seconds, [], [...steps]), null);
  assert.deepEqual(at(46, [], [step("Save game version", "complete")])?.lines, [
    "Save game version · Finished",
  ]);
  // A step that ends within seconds ended in front of the user.
  at(60, [], [step("Apply", "running")]);
  at(63, [], [step("Apply", "complete")]);
  assert.equal(at(68, [], [step("Apply", "complete")]), null);
  // A Batch that prepared for a while waits for its cost review.
  const batch = (status: string) => ({
    ...run(status),
    id: "batch",
    mode: "batch",
    logicalPhase: "database" as const,
    approval: status === "waiting" ? { token: "t", kind: "batch" } : null,
  });
  at(70, [batch("running")]);
  assert.deepEqual(at(90, [batch("waiting")])?.lines, [
    "Database · Batch · Review cost",
  ]);
  // Approving it in the window starts its clock again.
  at(91, [batch("running")]);
  at(93, [batch("failed")]);
  assert.equal(at(98, [batch("failed")]), null);
});

test("A look at the game is no work to call the user back for, however it ends", () => {
  const alerts = new WorkAlerts();
  const look = (status: string) =>
    ({
      id: "look",
      kind: "operation",
      action: "launch_check",
      label: "Look at the game",
      status,
      created: "",
    }) as unknown as TranslationJob;
  const apply = (status: string) => ({
    id: "apply",
    label: "Apply",
    status,
    log: [],
    message: "",
  });
  const at = (
    seconds: number,
    jobs: TranslationJob[],
    steps: Partial<Job>[] = [],
  ) => {
    const snapshot = guided([], steps);
    snapshot.translation!.jobs = jobs;
    return alerts.observe(snapshot, seconds * 1000);
  };
  at(0, []);
  // The user's Apply goes ahead while a look gives way to it.
  at(1, [look("running")], [apply("running")]);
  at(15, [look("stopped")], [apply("running")]);
  at(18, [look("stopped")], [apply("complete")]);
  assert.deepEqual(at(23, [look("stopped")], [apply("complete")])?.lines, [
    "Apply · Finished",
  ]);
  // A look alone, as the assistant starts one in Guided, is its own however
  // it ends.
  for (const end of ["stopped", "complete", "failed"]) {
    const quiet = new WorkAlerts();
    const seen = (seconds: number, jobs: TranslationJob[]) => {
      const snapshot = guided([], []);
      snapshot.translation!.jobs = jobs;
      return quiet.observe(snapshot, seconds * 1000);
    };
    seen(0, []);
    seen(1, [look("running")]);
    seen(15, [look(end)]);
    assert.equal(seen(30, [look(end)]), null, end);
  }
});

test("Assistant-led alerts come from the assistant, never its helper steps", () => {
  const record = (
    resultAt: string | null,
    dismissed = false,
  ): AssistantTaskRecord => ({
    kind: "walkthrough",
    requestId: "",
    copiedAt: "2026-10-12T10:00:00.000Z",
    resultAt,
    dismissed,
    unfinished: !resultAt,
  });
  const len = (
    jobs: Partial<TranslationJob>[],
    blocker = "",
    records = [record(null)],
  ) =>
    ({
      application: { project: project("len") },
      assistantTasks: records,
      guided: null,
      translation: {
        projectId: "game",
        jobs,
        lifecycle: {},
        progress: {
          updated_at: "2026-10-12T10:00:00.000Z",
          phases: { translation: "active" },
          blocker,
          next_action: "",
        },
      },
    }) as unknown as WorkspaceSnapshot;
  const step = (status: string) => ({
    id: "extract",
    kind: "operation" as const,
    action: "extract",
    label: "Extract text",
    status,
  });
  const alerts = new WorkAlerts();
  alerts.observe(len([step("running")]), 0);
  assert.equal(alerts.observe(len([step("complete")]), 60_000), null);
  assert.deepEqual(
    alerts.observe(len([], "Which honorifics should stay?"), 61_000)?.lines,
    ["Your assistant needs you: Which honorifics should stay?"],
  );
  const quote = {
    id: "api",
    kind: "translation" as const,
    mode: "live" as const,
    label: "API run",
    status: "ready",
    approved: false,
    quote: { cost: 1 } as TranslationJob["quote"],
    created: "2026-10-12T11:00:00.000Z",
  };
  // Its assistant may still change the text, so the call comes once it can
  // be approved.
  assert.equal(
    alerts.observe(len([{ ...quote, preparing: true }]), 61_500),
    null,
  );
  assert.deepEqual(alerts.observe(len([quote]), 62_000)?.lines, [
    "An API estimate waits for your approval",
  ]);
  assert.deepEqual(
    alerts.observe(
      len([quote], "", [record("2026-10-12T10:30:00.000Z")]),
      63_000,
    )?.lines,
    ["Your assistant finished Player walkthrough"],
  );
  // Dismissing a task in the window is not the assistant handing it back.
  alerts.observe(len([quote], "", [record(null)]), 64_000);
  assert.equal(
    alerts.observe(len([quote], "", [record(null, true)]), 65_000),
    null,
  );
  // A worker that stopped calls the user back with its reason, once.
  const stopped = len([quote], "", [record(null, true)]);
  Object.assign(stopped.translation!, {
    assistantStopped: { phase: "translation", reason: "It refused Map012" },
  });
  assert.deepEqual(alerts.observe(stopped, 66_000)?.lines, [
    "Your assistant stopped: It refused Map012.",
  ]);
  assert.equal(alerts.observe(stopped, 67_000), null);
});
