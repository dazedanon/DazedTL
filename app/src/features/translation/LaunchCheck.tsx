import { useState } from "react";
import { api } from "../../api/client";
import type {
  LaunchStep,
  LaunchSteps,
  TranslationJob,
  TranslationState,
} from "../../api/contracts";
import { flushDrafts } from "../../state/leaveGuards";
import type { useAction } from "../../state/useAction";
import { useRead } from "../../state/useRead";
import { ActionControl } from "../../ui/ActionControl";
import { ActionRow } from "../../ui/ActionList";
import { DialogBody, DialogHeader } from "../../ui/Dialog";
import { Menu, MenuItem } from "../../ui/Menu";
import { Modal } from "../../ui/Modal";
import { StatusHeading } from "../../ui/StatusMark";
import { launchFinal, launchSince, launchStanding } from "./launchSteps";

const when = (at: string) => new Date(at).toLocaleString();

/** The check that is running now, started here or by the assistant. */
export const launchRunning = (jobs: TranslationJob[]) =>
  jobs.find(
    (job) =>
      job.action === "launch_check" &&
      ["running", "waiting"].includes(job.status),
  );

/**
 * The launch check on Progress, beside the patch: the fact DazedTL's look at
 * the finished build ended in, a look of the user's own, and their override.
 */
export function LaunchCheck({
  state,
  launch,
  running,
  action,
}: {
  state: TranslationState;
  launch: LaunchSteps;
  running: TranslationJob | undefined;
  action: ReturnType<typeof useAction>;
}) {
  const [details, setDetails] = useState(false);
  const step = launchFinal(launch);
  const { status, at } = launchStanding(step);
  const since = launchSince(step);
  // Only an operation, such as a check, holds up an answer; a Batch waiting
  // at its provider doesn't.
  const waits = state.jobs.some(
    (job) =>
      job.kind === "operation" && ["running", "waiting"].includes(job.status),
  )
    ? "Wait for the current work to finish."
    : undefined;
  const projectId = state.projectId;
  // A check that could not run reports beside its button until the next one.
  const last = state.jobs.find((job) => job.action === "launch_check");
  const refused =
    ["launch-checked", "launch-without"].includes(action.key) && action.error;
  const answer = (choice: "checked" | "without") =>
    void action.run(
      () => api.translation.launchAnswer(projectId, choice),
      "",
      "launch-" + choice,
    );
  return (
    <ActionRow
      name="Launch check"
      label={
        <>
          <StatusHeading
            title="Launch check"
            state={running ? "working" : undefined}
          />
          <small role={running ? "status" : undefined}>
            {running
              ? running.message.replace(/^Starting…$/, "Starting the game")
              : [status, at && when(at)].filter(Boolean).join(" · ")}
          </small>
          {!running && since && (
            <small>
              {[since.status, since.at && when(since.at)].join(" · ")}
            </small>
          )}
          {!running && step.hidden && !step.answer && (
            <small>
              Nothing showed the window: it was minimized, or the screen was off
              or locked.
            </small>
          )}
          {refused && <small role="alert">{refused}</small>}
        </>
      }
    >
      {running ? (
        <ActionControl
          label={running.stop_requested ? "Stopping" : "Stop"}
          disabled={action.busy || running.stop_requested}
          pending={action.busy && action.key === "launch-stop"}
          pendingText="Stopping…"
          error={action.key === "launch-stop" ? action.error : ""}
          onClick={() =>
            void action.run(
              () => api.translation.stop(projectId, running.id),
              "",
              "launch-stop",
            )
          }
        />
      ) : (
        <>
          <ActionControl
            label={step.checked_at ? "Check again" : "Check now"}
            disabled={action.busy || state.active}
            disabledReason={
              state.active ? "Wait for the current work to finish." : ""
            }
            pending={action.busy && action.key === "launch-check"}
            pendingText="Starting…"
            error={action.key === "launch-check" ? action.error : ""}
            feedbackKey="launch-check"
            job={
              last && ["failed", "interrupted"].includes(last.status)
                ? last
                : undefined
            }
            onClick={() =>
              void action.run(
                async () => {
                  await flushDrafts();
                  await api.translation.launchCheck(projectId, step.step);
                },
                "",
                "launch-check",
              )
            }
          />
          <Menu trigger="More" label="Launch check">
            {step.summary && (
              <MenuItem onSelect={() => setDetails(true)}>Details</MenuItem>
            )}
            <MenuItem
              current={step.answer?.choice === "checked"}
              disabled={action.busy || !!waits}
              description={waits}
              onSelect={() => answer("checked")}
            >
              I checked it myself
            </MenuItem>
            <MenuItem
              current={step.answer?.choice === "without"}
              disabled={action.busy || !!waits}
              description={waits}
              onSelect={() => answer("without")}
            >
              Continue without it
            </MenuItem>
          </Menu>
        </>
      )}
      {details && (
        <Details
          projectId={projectId}
          step={step}
          onClose={() => setDetails(false)}
        />
      )}
    </ActionRow>
  );
}

/** What the look saw, where, and the game's window as it saved it. */
function Details({
  projectId,
  step,
  onClose,
}: {
  projectId: string;
  step: LaunchStep;
  onClose: () => void;
}) {
  const words = (texts: string[]) =>
    texts.map((text) => `“${text}”`).join(", ");
  const started = [
    step.executable,
    ...step.where,
    step.checked_at && when(step.checked_at),
  ].filter(Boolean);
  return (
    <Modal label="Launch check details" onDismiss={onClose} size="lg">
      <DialogHeader
        title={step.status}
        description={step.summary}
        onClose={onClose}
      />
      <DialogBody className="launch-details">
        {step.state === "seen" && step.unread.length > 0 && (
          <p className="muted">Not read: {words(step.unread)}</p>
        )}
        {step.state === "not-shown" && (
          <p className="muted">Looked for {words(step.texts)}</p>
        )}
        {started.length > 0 && <p className="muted">{started.join(" · ")}</p>}
        <p className="muted">
          This says what DazedTL saw when it started the build, not whether the
          game works. Nothing waits for it.
        </p>
        {step.picture && <Picture projectId={projectId} step={step} />}
      </DialogBody>
    </Modal>
  );
}

function Picture({ projectId, step }: { projectId: string; step: LaunchStep }) {
  const read = useRead(`${projectId}\n${step.step}\n${step.checked_at}`, () =>
    api.translation.launchPicture(projectId, step.step),
  );
  return read.value ? (
    <img src={read.value.url} alt="The game's window when it was checked" />
  ) : (
    <p className="muted">
      {read.error instanceof Error
        ? read.error.message
        : read.error
          ? "The picture could not be read."
          : "Loading…"}
    </p>
  );
}
