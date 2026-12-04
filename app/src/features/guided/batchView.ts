import type { Job } from "../../api/contracts.ts";
import { providerBatchActive } from "./translationView.ts";

export function canRetrySaving(job: Job) {
  return (
    job.mode === "batch" &&
    !!job.process?.resultsCollected &&
    (job.process.received ?? 0) > 0 &&
    job.process?.monitoring?.state === "save_error" &&
    !job.process.remaining &&
    ["failed", "stopped", "interrupted", "canceled"].includes(job.status)
  );
}
/**
 * A Batch run's controls, one definition for its run strip and its row in the
 * Runs list: the provider Batches it can cancel, whether one cannot be, its
 * OpenRouter queue of unsent requests, and the collection to retry, by its
 * label.
 */
export function batchControls(job: Job) {
  const batches = job.process?.batches || [];
  const remaining = job.process?.remaining ?? 0;
  return {
    cancellable: batches.filter(
      (batch) =>
        batch.canCancel !== false &&
        providerBatchActive(batch.status) &&
        !["cancelling", "canceling"].includes(batch.status),
    ),
    uncancellable: batches.some(
      (batch) => batch.canCancel === false && providerBatchActive(batch.status),
    ),
    queue:
      batches.some((batch) => batch.provider === "openrouter") && remaining > 0
        ? {
            remaining,
            stopped: !!job.process?.queueStopped,
            canContinue: !!job.process?.queueCanContinue,
          }
        : null,
    collect: job.process?.resultsUnavailable
      ? "Retry collection"
      : canRetrySaving(job)
        ? "Retry saving results"
        : null,
  };
}
/** A complete Batch or Live run whose saved output is still intact. */
export function canReapplyRun(job: Job) {
  return (
    ["batch", "translate"].includes(job.mode || "") &&
    job.status === "complete" &&
    !job.temporary &&
    job.outputsAvailable === true &&
    Object.keys(job.outputs || {}).length > 0
  );
}
