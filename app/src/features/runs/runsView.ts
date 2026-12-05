/**
 * The run strip's one definition: which run a screen's strip shows, its one
 * status, and the actions it offers, each with its own condition
 * (docs/architecture.md, Run strip and Runs list). The Runs list in
 * Checkpoints reads the same actions.
 */
import type {
  Job,
  Project,
  TranslationJob,
  TranslationState,
  WorkspaceSnapshot,
} from "../../api/contracts.ts";
import type { StatusKind } from "../../ui/StatusIcon.tsx";
import { plural } from "../../ui/displayText.ts";
import { batchControls, canReapplyRun } from "../guided/batchView.ts";
import {
  historyMode,
  historyOutcome,
  historyPhase,
} from "../guided/historyView.ts";
import { runCost } from "../guided/progress.ts";
import {
  activeRun,
  canResumeRun,
  needsSubmissionReview,
  translationStopLabel,
  unconfirmedSubmission,
} from "../guided/translationView.ts";
import {
  attemptJobs,
  awaitingQuote,
  estimateOutdated,
  latestApiRun,
  outdatedNote,
  priceRange,
  unconfirmedBatch,
} from "../translation/apiRun.ts";

/** What a strip or Runs list action does, with what it needs to do it. */
export type RunAction =
  // Guided: the workspace's own reviews, and the run's controls.
  | { kind: "review-cost" }
  | { kind: "review-resume" }
  | { kind: "stop" }
  | { kind: "cancel-batch"; batch: string }
  | { kind: "queue"; stopped: boolean }
  | { kind: "collect" }
  // Guided, in the Runs list: a complete run's saved output, applied again.
  | { kind: "reapply" }
  // Assistant-led and Manual.
  | { kind: "approve" }
  | { kind: "resume" }
  | { kind: "pause" }
  | { kind: "discard" }
  | { kind: "cancel" }
  | { kind: "attach"; batch: number }
  | { kind: "allow-quote"; request: number };

export type StripAction = RunAction & {
  label: string;
  /** Why the action is unavailable now. */
  disabled?: string;
  /** Asks for the user's decision, so it is the strip's one primary. */
  needsYou?: boolean;
};

export type Strip = {
  run: string;
  method: "guided" | "assistant";
  status: StatusKind;
  title: string;
  /** The rest of the status, read in full on hover and by screen readers. */
  detail: string;
  actions: StripAction[];
};

const money = (value: number) => "$" + value.toFixed(2);

/** A run's message as a sentence that another can follow. */
const sentence = (text = "") =>
  !text.trim()
    ? ""
    : /[.!?。]$/.test(text.trim())
      ? text.trim() + " "
      : text.trim() + ". ";

/**
 * A Guided run's strip, or null when it has nothing to show or offer. While
 * the app is `busy` with other work, the backend refuses a resume.
 */
export function guidedStrip(
  job: Job | null | undefined,
  busy = false,
): Strip | null {
  if (!job || job.temporary || ["estimate", "offline"].includes(job.mode || ""))
    return null;
  const outcome = historyOutcome(job);
  const controls = job.mode === "batch" ? batchControls(job) : null;
  const actions: StripAction[] = [];
  if (job.approval)
    actions.push({ kind: "review-cost", label: "Review cost", needsYou: true });
  if (controls?.collect)
    actions.push({ kind: "collect", label: controls.collect, needsYou: true });
  if (canResumeRun(job))
    actions.push({
      kind: "review-resume",
      label: "Review resume",
      needsYou: true,
      disabled: busy ? "Wait for the current work to finish." : undefined,
    });
  const stop = translationStopLabel(job);
  if (stop) actions.push({ kind: "stop", label: stop });
  const several = (controls?.cancellable.length || 0) > 1;
  controls?.cancellable.forEach((batch, index) =>
    actions.push({
      kind: "cancel-batch",
      batch: batch.id,
      label: several
        ? `Cancel ${batch.clarification ? "the clarification retry Batch" : `Batch ${index + 1}`}…`
        : "Cancel Batch…",
    }),
  );
  if (controls?.queue)
    actions.push({
      kind: "queue",
      stopped: controls.queue.stopped,
      label: controls.queue.stopped
        ? "Continue queued work"
        : "Stop queued work",
      disabled:
        controls.queue.stopped && !controls.queue.canContinue
          ? "This queue can no longer continue."
          : undefined,
    });
  const strip = (status: StatusKind, title: string, detail = job.message) => ({
    run: job.id,
    method: "guided" as const,
    status,
    title,
    detail: detail || "",
    actions,
  });
  if (job.approval)
    return strip("review", "Awaiting your cost approval", outcome.detail);
  if (controls?.collect)
    return strip(
      "failed",
      controls.collect === "Retry collection"
        ? "Results not collected"
        : "Results not saved",
      job.process?.resultsUnavailable ||
        job.process?.monitoring?.message ||
        job.message,
    );
  if (unconfirmedSubmission(job))
    return strip(
      "warning",
      job.mode === "batch"
        ? "Not sure the Batch was sent"
        : "Not sure a request was sent",
      `It may still be at the provider, and ${plural(job.process?.uncertain || 0, "request")} may have been billed. ${sentence(job.message)}Check the provider before translating these files again.`,
    );
  if (activeRun(job) || controls?.cancellable.length || controls?.queue)
    return strip(
      outcome.label === "Waiting for capacity" ? "waiting" : "active",
      outcome.kind === "active"
        ? outcome.label
        : job.mode === "batch"
          ? "At provider"
          : "In progress",
    );
  if (needsSubmissionReview(job))
    return strip("review", "Check submission", outcome.detail);
  if (job.status === "failed") return strip("failed", "Run failed");
  if (["stopped", "interrupted"].includes(job.status))
    return strip("warning", outcome.label);
  return actions.length ? strip("idle", outcome.label) : null;
}

/** Whether a strip has something running or something for the user to do,
 * which is when Lines shows it. */
export const stripNeeded = (strip: Strip | null): strip is Strip =>
  !!strip &&
  (["active", "waiting"].includes(strip.status) || strip.actions.length > 0);

/**
 * An Assistant-led or Manual run's actions, one definition for its strip and
 * its row in the Runs list.
 */
function apiRunControls(run: TranslationJob) {
  const own = run.mode !== "agent" && !run.superseded;
  const attach = run.batches.flatMap((batch, index) =>
    unconfirmedBatch(batch) ? [index] : [],
  );
  const uncertain =
    run.mode === "live"
      ? run.issues.filter((issue) => issue.state === "uncertain")
      : [];
  return {
    /** Approve its waiting estimate and start it. */
    approve:
      own &&
      !run.approved &&
      run.status === "ready" &&
      !run.preparing &&
      !estimateOutdated(run),
    /** Start its approved, unfinished work again. */
    resume:
      own &&
      run.approved &&
      !["complete", "uncertain", "canceled", "running", "waiting"].includes(
        run.status,
      ),
    pause: ["running", "waiting"].includes(run.status),
    discard: !!run.quote && !run.approved && run.status === "ready",
    cancel: run.held_back
      ? "Cancel unsent requests"
      : run.approved &&
          run.mode === "batch" &&
          run.can_cancel_provider !== false &&
          run.status !== "complete"
        ? "Cancel provider batch"
        : null,
    /** Its submissions the provider never confirmed, by their index. */
    attach,
    /** Its Live requests that may have been billed. */
    uncertain,
    /** Whether it may have been billed for work it holds no result of. */
    unsure: !!uncertain.length || run.status === "uncertain" || !!attach.length,
  };
}

/**
 * An Assistant-led or Manual run's strip. With `costInView`, its estimate's
 * cost shows beside the strip, so Approve starts the run at once; elsewhere
 * Approve opens the same cost first.
 */
export function assistantStrip(
  run: TranslationJob | undefined,
  {
    active,
    providerEnabled,
  }: Pick<TranslationState, "active" | "providerEnabled">,
  costInView = false,
): Strip | null {
  if (!run || run.kind !== "translation" || run.mode === "agent") return null;
  const controls = apiRunControls(run);
  const busy = active
    ? "Wait for the current work to finish."
    : !providerEnabled
      ? "Provider execution is off for this launch."
      : undefined;
  const batch = run.mode === "batch";
  const actions: StripAction[] = [];
  controls.uncertain.forEach((issue) =>
    actions.push({
      kind: "allow-quote",
      request: issue.index,
      label:
        controls.uncertain.length > 1
          ? `Allow a new quote for ${issue.id}…`
          : "Allow a new quote…",
      needsYou: true,
      disabled: active ? "Wait for the current work to finish." : undefined,
    }),
  );
  controls.attach.forEach((index) =>
    actions.push({
      kind: "attach",
      batch: index,
      label:
        controls.attach.length > 1
          ? `Attach provider job for Batch ${index + 1}…`
          : "Attach provider job…",
      needsYou: true,
      disabled: active ? "Wait for the current work to finish." : undefined,
    }),
  );
  if (controls.approve)
    actions.push({
      kind: "approve",
      label: !costInView
        ? "Approve…"
        : batch
          ? "Approve and submit Batch"
          : "Approve and start Live",
      needsYou: true,
      disabled: busy,
    });
  if (controls.resume)
    actions.push({
      kind: "resume",
      label: "Resume saved run",
      needsYou: true,
      disabled: busy,
    });
  if (controls.pause)
    actions.push({
      kind: "pause",
      label: run.stop_requested ? "Pausing" : "Pause at the next safe point",
      disabled: run.stop_requested
        ? "A pause is already requested."
        : undefined,
    });
  if (controls.cancel)
    actions.push({
      kind: "cancel",
      label: run.cancel_requested ? "Cancellation requested" : controls.cancel,
      disabled: run.cancel_requested
        ? "Cancellation is already requested."
        : undefined,
    });
  if (controls.discard)
    actions.push({ kind: "discard", label: "Discard estimate" });
  const quote = awaitingQuote(run);
  const strip = (status: StatusKind, title: string, detail = run.message) => ({
    run: run.id,
    method: "assistant" as const,
    status,
    title,
    detail: detail || "",
    actions,
  });
  if (controls.uncertain.length || run.status === "uncertain")
    return strip(
      "warning",
      "Not sure a request was sent",
      controls.uncertain.length
        ? `${plural(controls.uncertain.length, "request")} may have been billed. Check the provider before allowing a new quote.`
        : run.message,
    );
  if (controls.attach.length)
    return strip(
      "warning",
      "Not sure a Batch was sent",
      `${controls.attach.length === 1 ? "A submission" : `${controls.attach.length} submissions`} may have reached the provider and may be billed. Attach its provider job so its results are collected.`,
    );
  if (estimateOutdated(run))
    return strip("outdated", "Estimate outdated", outdatedNote(run));
  if (quote && run.preparing)
    return strip(
      "waiting",
      "Estimate may change",
      "Your assistant is still preparing the text, so this estimate may change.",
    );
  if (quote)
    return strip(
      "review",
      "Awaiting your approval",
      `${costInView ? "" : `${priceRange(money, quote.cost, batch ? quote.batch_cost_reused : undefined)} estimated · `}Nothing is sent until you approve this estimate.`,
    );
  if (["running", "waiting"].includes(run.status))
    return strip(
      run.status === "running" ? "active" : "waiting",
      run.status === "running"
        ? batch
          ? "Batch running"
          : "Translating"
        : "Waiting",
    );
  if (run.status === "failed") return strip("failed", "Run failed");
  if (["stopped", "interrupted"].includes(run.status))
    return strip(
      "warning",
      run.status === "stopped" ? "Paused" : "Interrupted",
    );
  return actions.length ? strip("idle", run.label || "API run") : null;
}

type RunsProject = Pick<Project, "id" | "method">;

/** The snapshot's runs of the project, and whether the app is busy. */
const projectRuns = (
  project: RunsProject,
  snapshot: WorkspaceSnapshot | null | undefined,
) => ({
  guided: snapshot?.guided?.projectId === project.id ? snapshot.guided : null,
  translation:
    snapshot?.translation?.projectId === project.id
      ? snapshot.translation
      : null,
  busy: !!snapshot?.application.running,
});

/**
 * The strip Lines shows for the project: the Guided run that most needs
 * one, newest first, or the method's latest API run.
 */
export function projectStrip(
  project: RunsProject,
  snapshot: WorkspaceSnapshot | null | undefined,
): Strip | null {
  const { guided, translation, busy } = projectRuns(project, snapshot);
  if (project.method === "guided") {
    const runs = [...(guided?.runs || [])].sort((a, b) =>
      (b.created || "").localeCompare(a.created || ""),
    );
    const strips = runs
      .map((run) => guidedStrip(run, busy))
      .filter(stripNeeded);
    // A run waiting for the user comes before one that only runs.
    return (
      strips.find((strip) =>
        strip.actions.some((a) => a.needsYou && !a.disabled),
      ) ||
      strips[0] ||
      null
    );
  }
  if (!translation) return null;
  const strip = assistantStrip(
    latestApiRun(attemptJobs(translation)),
    translation,
  );
  return stripNeeded(strip) ? strip : null;
}

/** A paid run as the Runs list in Checkpoints shows it. */
export type RunRow = {
  run: string;
  created: string;
  what: string;
  scope: string;
  model: string;
  cost: string;
  status: StatusKind;
  outcome: string;
  /** The run's own account of how it went, read on hover. */
  detail: string;
  actions: StripAction[];
};

const outcomeMarks: Record<string, StatusKind> = {
  active: "active",
  approval: "review",
  review: "warning",
  failed: "failed",
  stopped: "warning",
  canceled: "skipped",
  saved: "done",
  partial: "partial",
  missing: "warning",
  empty: "done",
  finished: "done",
  undone: "skipped",
};

const files = (names: readonly string[] = []) =>
  names.length > 1
    ? `${names[0]} and ${names.length - 1} more`
    : names[0] || "No files";

/** A Guided run's row, with its strip's actions and Reapply output. */
function guidedRow(run: Job, current: boolean, busy: boolean): RunRow {
  const outcome = historyOutcome(run);
  const strip = guidedStrip(run, busy);
  const cost = runCost(run);
  // A run that may have been billed says so as its strip does.
  const unsure = strip && unconfirmedSubmission(run) ? strip : null;
  return {
    run: run.id,
    created: run.created || "",
    what: `${historyPhase(run)} · ${historyMode(run)}`,
    scope: files(run.files),
    model: run.model || "",
    cost: cost > 0 ? money(cost) : "",
    status: unsure?.status || outcomeMarks[outcome.kind] || "idle",
    // The row's own action reads "Review cost"; its outcome says why.
    outcome:
      unsure?.title ||
      (outcome.kind === "approval" ? "Waiting for approval" : outcome.label),
    detail: unsure?.detail || run.message || "",
    actions: !current
      ? []
      : [
          ...(strip?.actions || []),
          ...(canReapplyRun(run)
            ? [{ kind: "reapply" as const, label: "Reapply output" }]
            : []),
        ],
  };
}

const apiOutcomes: Record<string, [StatusKind, string]> = {
  running: ["active", "Running"],
  waiting: ["waiting", "Waiting"],
  complete: ["done", "Complete"],
  stopped: ["warning", "Paused"],
  interrupted: ["warning", "Interrupted"],
  failed: ["failed", "Failed"],
  canceled: ["skipped", "Canceled"],
  uncertain: ["warning", "Not sure it was sent"],
};

/** An Assistant-led or Manual run's row; its estimate's price until it is
 * approved, then what it was charged. */
function apiRow(
  run: TranslationJob,
  state: TranslationState,
  current: boolean,
): RunRow {
  const batch = run.mode === "batch";
  const quote = awaitingQuote(run);
  const charged = run.usage.openrouter_cost ?? run.usage_cost;
  const strip = assistantStrip(run, state);
  // A run that may have been billed says so as its strip does.
  const unsure = strip && apiRunControls(run).unsure ? strip : null;
  const [status, outcome] = unsure
    ? [unsure.status, unsure.title]
    : quote
      ? (["review", "Waiting for approval"] as const)
      : apiOutcomes[run.status] || (["idle", run.status] as const);
  return {
    run: run.id,
    created: run.created,
    what: `${run.finishes ? "Declined lines" : "API run"} · ${batch ? "Batch" : "Live"}${quote ? " estimate" : ""}`,
    scope: plural(run.units, "line"),
    model: run.quote?.model || "",
    cost: quote
      ? priceRange(
          money,
          quote.cost,
          batch ? quote.batch_cost_reused : undefined,
        )
      : charged != null && charged > 0
        ? money(charged)
        : "",
    status,
    outcome,
    detail: unsure?.detail || (quote ? "" : run.message || ""),
    actions: (current && strip?.actions) || [],
  };
}

/**
 * Every paid run of the project, newest first: Guided runs, and API runs
 * once approved or while their estimate waits. Only the current method's
 * runs, and for Assistant-led its current attempt's, offer actions.
 */
export function runRows(
  project: RunsProject,
  snapshot: WorkspaceSnapshot | null | undefined,
  /** Every API run the list read (`project_runs`), as `runsRead` says when. */
  history: readonly TranslationJob[] = [],
): RunRow[] {
  const { guided, busy, ...runs } = projectRuns(project, snapshot);
  // The poll carries the newest runs and every older one that can still
  // change, whose copies are fresher than the list's read of the rest.
  const polled = new Set(runs.translation?.jobs.map((job) => job.id));
  const translation = runs.translation && {
    ...runs.translation,
    jobs: [
      ...runs.translation.jobs,
      ...history.filter((job) => !polled.has(job.id)),
    ],
  };
  const { method } = project;
  const attempt = new Set(
    translation ? attemptJobs(translation).map((job) => job.id) : [],
  );
  return [
    ...(guided?.runs || [])
      .filter(listedGuided)
      .map((run) => guidedRow(run, method === "guided", busy)),
    ...(translation?.jobs || [])
      .filter(
        (job) =>
          job.kind === "translation" &&
          job.mode !== "agent" &&
          (job.approved || !!awaitingQuote(job)),
      )
      .map((job) =>
        apiRow(job, translation!, method !== "guided" && attempt.has(job.id)),
      ),
  ].sort((a, b) => b.created.localeCompare(a.created));
}

/**
 * When the Runs list reads every API run of the project again: once a run
 * the poll carries changes how it stands, such as an older run resumed or
 * settled from the list; null while the poll holds another project's.
 */
export function runsRead(
  project: RunsProject,
  snapshot: WorkspaceSnapshot | null | undefined,
) {
  const { translation } = projectRuns(project, snapshot);
  return translation
    ? `${project.id}\n${translation.jobs.map((job) => `${job.id}:${job.status}:${job.approved}`).join(",")}`
    : null;
}

/** The Guided runs the Runs list holds: paid runs, never an estimate, an
 * offline pass or a Batch preparation nothing approved yet. */
function listedGuided(run: Job) {
  return !run.temporary && !["estimate", "offline"].includes(run.mode || "");
}

/**
 * Whether the Runs list holds the Guided run `id` names, so a link to it
 * shows that run; a failed estimate has no run there.
 */
export function runsListShows(runs: readonly Job[], id: string | undefined) {
  const run = id ? runs.find((item) => item.id === id) : undefined;
  return !!run && listedGuided(run);
}
