import type {
  TranslationBatch,
  TranslationJob,
  TranslationState,
} from "../../api/contracts";

/**
 * The current attempt's jobs its method's pages show (`own`); the Runs list
 * also shows every other, such as another method's and those from before the
 * last start over.
 */
export function attemptJobs(state: TranslationState) {
  const since = state.lifecycle.started_over?.at;
  return state.jobs.filter(
    (job) =>
      job.own !== false &&
      (!since || Date.parse(job.created) > Date.parse(since)),
  );
}

/** Release's builds as saved operations name them (assistant_release ACTIONS). */
const BUILDS = { game: "release", patch: "package" };

/**
 * The build of Release's ZIP of *kind* that reports beside its button, among
 * an attempt's jobs: the newest, whichever visit to the tab started it, so
 * its progress and a failure stay there after leaving the tab and coming
 * back. The assistant's own patch (release_patch) is none of them.
 */
export const releaseBuild = <
  Job extends Pick<TranslationJob, "kind" | "action">,
>(
  jobs: Job[],
  kind: keyof typeof BUILDS,
) =>
  jobs.find((job) => job.kind === "operation" && job.action === BUILDS[kind]);

/**
 * Whether pages show a run: an estimate nobody approved only while it can
 * still be approved, not once it was discarded or a newer one replaced it.
 */
const listedRun = (job: TranslationJob) =>
  !job.quote || job.approved || job.status === "ready";

/** The latest API run the app holds for the assistant. */
export const latestApiRun = (jobs: TranslationJob[]) =>
  jobs.find(
    (job) =>
      job.kind === "translation" && job.mode !== "agent" && listedRun(job),
  );

/** A prepared run's estimate while it waits for the user's spending decision. */
export const awaitingQuote = (run: TranslationJob | undefined) =>
  run?.status === "ready" && !run.approved ? run.quote : null;

/**
 * An estimate the user can approve now: not while the assistant is still
 * preparing the text it was organized from, which may change it.
 */
export const approvableQuote = (run: TranslationJob | undefined) =>
  run?.preparing ? null : awaitingQuote(run);

/**
 * A price that may be a range, such as a Claude Batch that may reuse its
 * cached instructions or none of them.
 */
export const priceRange = (
  money: (value: number) => string,
  high: number,
  low?: number,
) =>
  low !== undefined && low < high
    ? `${money(low)}–${money(high)}`
    : money(high);

/**
 * An estimate priced with settings or a mode that have changed since, or
 * under price rules a pricing fix changed in a way its counts can't follow,
 * or counted by an output rule a later release changed.
 */
export const estimateOutdated = (run: TranslationJob | undefined) =>
  !!awaitingQuote(run) && !!(run?.settings_changed || run?.pricing_changed);

/** What changed after an outdated estimate and what that means for it. */
export const outdatedNote = (run: TranslationJob) =>
  `${run.settings_changed ? "API settings or the translation mode changed" : "DazedTL corrected its prices"} after this estimate${run.finishes ? ", so it can no longer be approved" : " in a way that needs a new one"}.`;

/**
 * The preparation estimating an outdated run again with the current
 * settings, started after it, while it works or once it failed; a finished
 * one has made a newer run.
 */
export const redoneEstimate = (jobs: TranslationJob[], run: TranslationJob) =>
  jobs.find(
    (job) =>
      job.kind === "operation" &&
      ["organize", "compile"].includes(job.action ?? "") &&
      !job.finishes &&
      Date.parse(job.created) > Date.parse(run.created),
  );

/**
 * Whether the user approved the run in the app after the assistant last used
 * DazedTL, so the assistant may still be waiting for an answer.
 */
export const approvalUntold = (
  run: TranslationJob | undefined,
  assistantSeenAt: string | null,
) =>
  !!run?.app_approved_at &&
  !(
    assistantSeenAt &&
    Date.parse(assistantSeenAt) >= Date.parse(run.app_approved_at)
  );

/** The latest Assistant only run while it has lines the assistant declined. */
export const declinedRun = (jobs: TranslationJob[]) => {
  const run = jobs.find(
    (job) => job.kind === "translation" && job.mode === "agent",
  );
  return run?.declined_units ? run : undefined;
};

/**
 * The API run translating a run's declined lines while its estimate waits
 * for approval or it still works; an outdated or ended one can be redone.
 */
export const finishingRun = (
  jobs: TranslationJob[],
  declined: TranslationJob,
) =>
  jobs.find(
    (job) =>
      job.kind === "translation" &&
      job.finishes === declined.id &&
      !estimateOutdated(job) &&
      ["ready", "running", "waiting", "interrupted", "stopped"].includes(
        job.status,
      ),
  );

/** The latest operation estimating a run's declined lines, which compiles
    and prices their requests before the API run exists. */
export const declinedEstimate = (
  jobs: TranslationJob[],
  declined: TranslationJob,
) =>
  jobs.find((job) => job.kind === "operation" && job.finishes === declined.id);

/** A submission that may have reached the provider; its job can be attached. */
export const unconfirmedBatch = (batch: TranslationBatch) =>
  batch.state === "submitting" || batch.state === "unmatched";
