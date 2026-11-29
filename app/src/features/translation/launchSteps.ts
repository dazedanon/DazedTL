import type {
  LaunchStep,
  LaunchSteps,
  PackagedLaunch,
  TranslationState,
} from "../../api/contracts";

/**
 * The words a step shows, and since when: the fact its look ended in, unless
 * the user overrode it with words of their own.
 */
export const launchStanding = (step: LaunchStep): PackagedLaunch =>
  step.answer
    ? { status: step.answer.status, at: step.answer.at }
    : { status: step.status, at: step.checked_at };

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
