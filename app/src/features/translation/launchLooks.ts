import type { TranslationJob } from "../../api/contracts";

/**
 * The jobs that look at the game, launch_check LOOKS in the backend: a launch
 * check's look and a screen proof's begin and look (translation/screen_proof).
 */
const LOOKS = new Set(["launch_check", "screen_proof"]);

/**
 * Whether a job is a look at the game, which no screen shows: a look is the
 * assistant's tool, it gives way to whatever the user starts, and the screens
 * say something about the game only when the assistant reports a problem it
 * could not fix (GameProblem).
 */
export const launchLook = (job: Pick<TranslationJob, "action">) =>
  LOOKS.has(job.action ?? "");

/**
 * Whether an operation that changes the game is at work, which holds the
 * starting prompt. A look is none: it gives way to whatever starts, so
 * nothing waits for it.
 */
export const operating = (
  jobs: Pick<TranslationJob, "kind" | "action" | "status">[],
) =>
  jobs.some(
    (job) =>
      job.kind === "operation" &&
      !launchLook(job) &&
      ["running", "waiting"].includes(job.status),
  );
