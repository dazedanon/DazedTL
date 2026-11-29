import type {
  LaunchStep,
  LaunchSteps,
  TranslationState,
} from "../../api/contracts";
import type { DisplayState } from "../../ui/displayStatus";

/** How the finished build's check reads in the shared status words. */
const states: Record<LaunchStep["state"], DisplayState> = {
  missing: "not_started",
  // It read no window, so it says nothing of the game.
  "cannot-look": "needs_review",
  failed: "blocked",
  // The user may look in the assistant's place.
  look: "needs_review",
  outdated: "outdated",
  passed: "done",
};

const notes: Partial<Record<LaunchStep["state"], string>> = {
  "cannot-look": "Couldn't look",
  look: "Picture not looked at yet",
};

/** Where a step stands: its check, unless the user answered for it. */
export function launchStanding(step: LaunchStep): {
  state: DisplayState;
  note: string;
  at: string | null;
} {
  if (step.state !== "passed" && step.answer)
    return step.answer.choice === "checked"
      ? { state: "done", note: "You checked it yourself", at: step.answer.at }
      : {
          state: "skipped",
          note: "You went on without it",
          at: step.answer.at,
        };
  if (step.state === "passed")
    return { state: "done", note: "Seen running", at: step.checked_at };
  return {
    state: states[step.state],
    note:
      step.state === "cannot-look" && step.hidden
        ? "Screen off or locked"
        : (notes[step.state] ?? ""),
    at: null,
  };
}

/**
 * The finished build's step, the one Progress shows: an earlier check holds
 * nothing, and the assistant tells the user what it saw.
 */
export const launchFinal = (launch: LaunchSteps) =>
  launch.steps[launch.steps.length - 1];

/**
 * Whether Progress shows the launch check: while the user is asked, and once
 * it stands, unless the row of the patch built from it says the same.
 */
export function launchShown(
  state: Pick<TranslationState, "progress" | "release">,
  launch: LaunchSteps,
) {
  const final = launchFinal(launch);
  const patch = state.release?.artifacts.find((item) => item.kind === "patch");
  return (
    launchAsked(state, launch) ||
    (final.stands && launchStanding(final).at !== (patch?.launch?.at ?? ""))
  );
}

/**
 * Whether the user is asked about the finished build: once the patch waits
 * for it, or its check was tried and did not pass.
 */
export function launchAsked(
  state: Pick<TranslationState, "progress">,
  launch: LaunchSteps,
) {
  const final = launchFinal(launch);
  const phases = state.progress?.phases;
  return (
    !final.stands &&
    ((phases?.qa === "complete" && phases.patch !== "complete") ||
      ["failed", "cannot-look", "look"].includes(final.state))
  );
}
