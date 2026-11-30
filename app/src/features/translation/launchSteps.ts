import type {
  LaunchStep,
  LaunchSteps,
  PackagedLaunch,
  TranslationJob,
  TranslationState,
} from "../../api/contracts";

/**
 * Whether an operation that changes the game is at work, which holds the
 * starting prompt and the user's answer. A launch check's look is none: it
 * gives way to whatever starts, so nothing waits for it.
 */
export const operating = (
  jobs: Pick<TranslationJob, "kind" | "action" | "status">[],
) =>
  jobs.some(
    (job) =>
      job.kind === "operation" &&
      job.action !== "launch_check" &&
      ["running", "waiting"].includes(job.status),
  );

/**
 * The words a step shows, and since when: the fact its look ended in, unless
 * the user overrode it with words of their own.
 */
export const launchStanding = (step: LaunchStep): PackagedLaunch =>
  step.answer
    ? { status: step.answer.status, at: step.answer.at }
    : { status: step.status, at: step.checked_at };

/**
 * The way a look's fact came from, which the row names beside it when it is
 * not the real screen: a blank picture on a hidden display is read as that,
 * not as the build (screen checks plan, section 8).
 */
export const launchWay = (step: LaunchStep) =>
  !step.answer && step.where.at(-1) === "hidden display"
    ? "hidden display"
    : "";

/**
 * What a look made after the user's override saw, which the row says beside
 * the override's words.
 */
export const launchSince = (step: LaunchStep): PackagedLaunch | undefined =>
  step.answer && step.checked_at && step.checked_at > step.answer.at
    ? { status: step.status, at: step.checked_at }
    : undefined;

/**
 * The finished build's step, the one Progress shows: the assistant tells the
 * user what it saw of the untouched game and the canary.
 */
export const launchFinal = (launch: LaunchSteps) =>
  launch.steps[launch.steps.length - 1];

/**
 * Whether Progress shows the launch check: once there is a finished build to
 * look at, or something was seen or said of it.
 */
export function launchShown(
  state: Pick<TranslationState, "progress">,
  launch: LaunchSteps,
) {
  const final = launchFinal(launch);
  return (
    state.progress?.phases.qa === "complete" ||
    final.state !== "not-looked" ||
    !!final.summary ||
    !!final.answer
  );
}

/**
 * Whether the row tells the user that the last look could not look, with
 * its reason and the overrides: until they answer for this build, or go on
 * without it, which quiets the notice for the project until they ask for it
 * again.
 */
export const launchNotice = (launch: LaunchSteps) => {
  const step = launchFinal(launch);
  return step.state === "could-not-look" && !step.answer && !launch.quiet;
};
