import { sentence } from "./displayText.ts";

/**
 * The words a job's status shows: `state` names its state, "" where nothing
 * should, and `detail` is its message without what the state already says;
 * `active` while the job is at work.
 * `compact` is beside a control, where a finished job reads as its last run;
 * `progressOnly` is beside a button busy with the job, which already says it
 * is at work, so only its progress shows.
 */
export function jobStatusText(
  job: { label: string; status: string; message: string },
  { compact = false, progressOnly = false } = {},
) {
  const active =
    progressOnly || job.status === "running" || job.status === "waiting";
  // A job that has just started says "Starting…" until it has progress to
  // report; beside its own "Running", or its busy button, that is one state
  // said twice.
  const message =
    active && job.message.trim() === "Starting…" ? "" : job.message.trim();
  // Older saved operations also carry generic completion wording. Keep any
  // useful detail following it without repeating the heading and state.
  const completion =
    job.status === "complete"
      ? [`${job.label} completed.`, `Completed: ${job.label}`].find(
          (prefix) =>
            message === prefix ||
            (message.startsWith(prefix) &&
              /^\s/.test(message.slice(prefix.length))),
        )
      : undefined;
  const detail = completion ? message.slice(completion.length).trim() : message;
  const state = job.status.replaceAll("_", " ");
  return {
    active,
    state: progressOnly
      ? ""
      : compact && !active
        ? `Last run: ${state}`
        : sentence(state),
    detail,
  };
}
