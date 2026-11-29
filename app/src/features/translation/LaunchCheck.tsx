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
import { Button } from "../../ui/Button";
import { DialogBody, DialogHeader } from "../../ui/Dialog";
import { Modal } from "../../ui/Modal";
import { StatusPanel } from "../../ui/StatusPanel";
import { launchFinal, launchStanding } from "./launchSteps";

const when = (at: string) =>
  new Date(at).toLocaleString([], {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });

/** The check that is running now, started here or by the assistant. */
export const launchRunning = (jobs: TranslationJob[]) =>
  jobs.find(
    (job) =>
      job.action === "launch_check" &&
      ["running", "waiting"].includes(job.status),
  );

/**
 * The launch check on Progress: what DazedTL saw when it started the finished
 * build, and while the patch waits for it, the user's own answers.
 */
export function LaunchCheck({
  state,
  launch,
  asked,
  running,
  action,
}: {
  state: TranslationState;
  launch: LaunchSteps;
  asked: boolean;
  running: TranslationJob | undefined;
  action: ReturnType<typeof useAction>;
}) {
  const step = launchFinal(launch);
  const { state: shown, note, at } = launchStanding(step);
  const checking = asked ? running : undefined;
  return (
    <StatusPanel
      title="Launch check"
      state={checking ? "working" : shown}
      progress={["Finished build", asked && !checking && note]
        .filter(Boolean)
        .join(" · ")}
      help={
        <>
          <p>
            DazedTL starts the finished build as you would, looks at its window
            and closes it again.
          </p>
          <p>
            The patch waits until it has seen the game run or you answer.
            Translation never waits for it.
          </p>
        </>
      }
      guide="assistant-led"
    >
      {checking ? (
        <div className="status-panel-body launch-running">
          {/* The header says it is working; this says at what. */}
          <p role="status">
            {checking.message.replace(/^Starting…$/, "Starting the game")}
          </p>
          <ActionControl
            label={checking.stop_requested ? "Stopping" : "Stop"}
            disabled={action.busy || checking.stop_requested}
            pending={action.busy && action.key === "launch-stop"}
            pendingText="Stopping…"
            error={action.key === "launch-stop" ? action.error : ""}
            onClick={() =>
              void action.run(
                () => api.translation.stop(state.projectId, checking.id),
                "",
                "launch-stop",
              )
            }
          />
        </div>
      ) : asked ? (
        <Asked step={step} launch={launch} state={state} action={action} />
      ) : (
        <ActionRow title={[note, at && when(at)].filter(Boolean).join(" · ")}>
          {step.picture && (
            <PictureButton projectId={state.projectId} step={step} />
          )}
        </ActionRow>
      )}
    </StatusPanel>
  );
}

/** What the finished build's check saw, beside what the user can do. */
function Asked({
  step,
  launch,
  state,
  action,
}: {
  step: LaunchStep;
  launch: LaunchSteps;
  state: TranslationState;
  action: ReturnType<typeof useAction>;
}) {
  const projectId = state.projectId;
  const tried = step.state !== "missing";
  // A check that could not run reports beside its button until the next one.
  const last = state.jobs.find((job) => job.action === "launch_check");
  // Only an operation, such as a check, holds up an answer; a Batch waiting
  // at its provider doesn't.
  const operating = state.jobs.some(
    (job) =>
      job.kind === "operation" && ["running", "waiting"].includes(job.status),
  );
  const answer = (choice: "checked" | "without", label: string) => {
    const key = "launch-" + choice;
    return (
      <ActionControl
        label={label}
        disabled={action.busy || operating}
        pending={action.busy && action.key === key}
        pendingText="Saving…"
        error={action.key === key ? action.error : ""}
        feedbackKey={key}
        onClick={() =>
          void action.run(
            () => api.translation.launchAnswer(projectId, choice),
            "",
            key,
          )
        }
      />
    );
  };
  return (
    <div className="status-panel-body launch-check">
      {step.picture && <Picture projectId={projectId} step={step} />}
      <div className="launch-check-said">
        <p>
          {step.state === "outdated"
            ? launch.package
            : step.summary ||
              "Your assistant has DazedTL start the finished build, or you can."}
        </p>
        {step.unread.length > 0 && step.state === "look" && (
          <p className="muted">
            Not seen yet: {step.unread.map((text) => `“${text}”`).join(", ")}
          </p>
        )}
        <p className="muted">
          The patch isn&apos;t packaged until it passes or you answer.
        </p>
        <div className="actions">
          <ActionControl
            variant="primary"
            label={tried ? "Check again" : "Check now"}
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
          {answer("checked", "I checked it myself")}
          {answer("without", "Continue without it")}
        </div>
      </div>
    </div>
  );
}

/** The game's window as the check saved it; opens at its full size. */
function Picture({ projectId, step }: { projectId: string; step: LaunchStep }) {
  const [open, setOpen] = useState(false);
  const read = usePicture(projectId, step);
  if (!read.value) return null;
  return (
    <>
      <button
        type="button"
        className="launch-picture"
        aria-label="View the picture"
        onClick={() => setOpen(true)}
      >
        <img src={read.value.url} alt="The game's window when it was checked" />
      </button>
      {open && (
        <PictureDialog
          step={step}
          url={read.value.url}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

function PictureButton({
  projectId,
  step,
}: {
  projectId: string;
  step: LaunchStep;
}) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button variant="link" onClick={() => setOpen(true)}>
        View picture
      </Button>
      {open && (
        <Opened
          projectId={projectId}
          step={step}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

function Opened({
  projectId,
  step,
  onClose,
}: {
  projectId: string;
  step: LaunchStep;
  onClose: () => void;
}) {
  const read = usePicture(projectId, step);
  return (
    <PictureDialog
      step={step}
      url={read.value?.url}
      error={read.error}
      onClose={onClose}
    />
  );
}

const usePicture = (projectId: string, step: LaunchStep) =>
  useRead(`${projectId}\n${step.step}\n${step.checked_at}`, () =>
    api.translation.launchPicture(projectId, step.step),
  );

function PictureDialog({
  step,
  url,
  error,
  onClose,
}: {
  step: LaunchStep;
  url?: string;
  error?: unknown;
  onClose: () => void;
}) {
  return (
    <Modal label="Launch check picture" onDismiss={onClose} size="lg">
      <DialogHeader
        title="Finished build"
        description={step.summary}
        onClose={onClose}
      />
      <DialogBody className="launch-picture-full">
        {url ? (
          <img src={url} alt="The game's window when it was checked" />
        ) : (
          <p className="muted">
            {error instanceof Error
              ? error.message
              : error
                ? "The picture could not be read."
                : "Loading…"}
          </p>
        )}
      </DialogBody>
    </Modal>
  );
}
