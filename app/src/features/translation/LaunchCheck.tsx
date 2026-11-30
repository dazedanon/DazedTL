import { useState } from "react";
import { api } from "../../api/client";
import type {
  LaunchStep,
  LaunchSteps,
  TranslationJob,
} from "../../api/contracts";
import { flushDrafts } from "../../state/leaveGuards";
import type { useAction } from "../../state/useAction";
import { useRead } from "../../state/useRead";
import { Check } from "lucide-react";
import { ActionControl } from "../../ui/ActionControl";
import { FadingNote } from "../../ui/FadingNote";
import { ActionRow } from "../../ui/ActionList";
import { Button } from "../../ui/Button";
import { DialogBody, DialogHeader } from "../../ui/Dialog";
import { Menu, MenuItem, MenuSeparator } from "../../ui/Menu";
import { Modal } from "../../ui/Modal";
import { StatusHeading } from "../../ui/StatusMark";
import {
  launchFinal,
  launchNotice,
  launchSince,
  launchStanding,
  launchWay,
  operating,
} from "./launchSteps";

const when = (at: string) => new Date(at).toLocaleString();
/** Why a look that started the game saw nothing, as a locked screen does. */
const HIDDEN =
  "Nothing showed the window: it was minimized, or the screen was off or locked.";

/** The check that is running now, started here or by the assistant. */
export const launchRunning = (jobs: TranslationJob[]) =>
  jobs.find(
    (job) =>
      job.action === "launch_check" &&
      ["running", "waiting"].includes(job.status),
  );

/**
 * The finished build's launch check beside the build it belongs to, on
 * Assistant-led's Progress and Guided's Release alike: the fact DazedTL's
 * look ended in, a look of the user's own, the task that has an assistant
 * read the translation in its picture, and the user's override. A look that
 * could not look says why and offers the overrides in the row itself, until
 * the user goes on without it.
 */
export function LaunchCheck({
  projectId,
  launch,
  jobs,
  active,
  action,
}: {
  projectId: string;
  launch: LaunchSteps;
  /** The project's jobs, which a running look is one of. */
  jobs: TranslationJob[];
  /** Whether other work holds the project, which a new look waits for. */
  active: boolean;
  action: ReturnType<typeof useAction>;
}) {
  const [details, setDetails] = useState(false);
  // The look a click started, until the project's jobs show it at work.
  const [started, setStarted] = useState("");
  const step = launchFinal(launch);
  const { status, at } = launchStanding(step);
  const since = launchSince(step);
  const running = launchRunning(jobs);
  const starting = !!started && !jobs.some((job) => job.id === started);
  // A look starting reads as at work already, so the row keeps its shape.
  const looking = !!running || starting;
  const notice = !looking && launchNotice(launch);
  // Only an operation changing the game holds up an answer; a Batch waiting
  // at its provider doesn't.
  const waits = operating(jobs)
    ? "Wait for the current work to finish."
    : undefined;
  // A check that could not run reports beside its button until the next one.
  const last = jobs.find((job) => job.action === "launch_check");
  const refused =
    [
      "launch-checked",
      "launch-without",
      "launch-notify",
      "launch-task",
    ].includes(action.key) && action.error;
  const answer = (choice: "checked" | "without" | "notify") =>
    void action.run(
      () => api.translation.launchAnswer(projectId, choice),
      "",
      "launch-" + choice,
    );
  const override = (choice: "checked" | "without", label: string) =>
    notice ? (
      <Button
        variant="link"
        disabled={action.busy || !!waits}
        title={waits}
        onClick={() => answer(choice)}
      >
        {label}
      </Button>
    ) : (
      <MenuItem
        current={step.answer?.choice === choice}
        disabled={action.busy || !!waits}
        description={waits}
        onSelect={() => answer(choice)}
      >
        {label}
      </MenuItem>
    );
  return (
    <ActionRow
      name="Launch check"
      label={
        <>
          {/* A heading with no state would keep an empty icon slot. */}
          {looking ? (
            <StatusHeading title="Launch check" state="working" />
          ) : (
            <strong>Launch check</strong>
          )}
          <small role={looking ? "status" : undefined}>
            {looking
              ? (running?.message ?? "Starting…").replace(
                  /^Starting…$/,
                  "Starting the game",
                )
              : [status, launchWay(step), at && when(at)]
                  .filter(Boolean)
                  .join(" · ")}
          </small>
          {!looking && since && (
            <small>
              {[since.status, since.at && when(since.at)].join(" · ")}
            </small>
          )}
          {notice ? (
            <>
              <small>{step.hidden ? HIDDEN : step.summary}</small>
              <small>
                <span className="launch-choices">
                  {override("checked", "I checked it myself")}
                  <span aria-hidden="true">·</span>
                  {override("without", "Continue without it")}
                </span>
              </small>
            </>
          ) : (
            !looking && step.hidden && !step.answer && <small>{HIDDEN}</small>
          )}
          {refused && <small role="alert">{refused}</small>}
          {action.key === "launch-task" && !action.busy && action.notice && (
            // A new copy clears the notice first, so its note mounts afresh.
            <small>
              <FadingNote className="feedback" onGone={action.clear}>
                <Check size={15} className="feedback-mark" />
                {action.notice}
              </FadingNote>
            </small>
          )}
        </>
      }
    >
      {looking ? (
        <ActionControl
          label={running?.stop_requested ? "Stopping" : "Stop"}
          // A look is stopped once it shows as at work.
          disabled={!running || action.busy || running.stop_requested}
          pending={action.busy && action.key === "launch-stop"}
          pendingText="Stopping…"
          error={action.key === "launch-stop" ? action.error : ""}
          onClick={() =>
            void action.run(
              () => api.translation.stop(projectId, running!.id),
              "",
              "launch-stop",
            )
          }
        />
      ) : (
        <>
          <ActionControl
            label={step.checked_at ? "Check again" : "Check now"}
            disabled={action.busy || active}
            disabledReason={
              active ? "Wait for the current work to finish." : ""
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
                  // No job has this ID, so the row reads as starting at once.
                  setStarted("asked");
                  try {
                    const reply = await api.translation.launchCheck(
                      projectId,
                      step.step,
                    );
                    setStarted(reply.operation?.id ?? "");
                  } catch (error) {
                    // A refusal shows beside Check now again.
                    setStarted("");
                    throw error;
                  }
                },
                "",
                "launch-check",
              )
            }
          />
          {!notice && (
            <Menu trigger="More" label="Launch check">
              {step.summary && (
                <MenuItem onSelect={() => setDetails(true)}>Details</MenuItem>
              )}
              <MenuItem
                disabled={action.busy}
                description="Your assistant reads the translation in its picture"
                onSelect={() =>
                  void action.run(
                    async () =>
                      window.dazedtl.copyText(
                        (await api.translation.launchTask(projectId)).text,
                      ),
                    "Task copied. Paste it into your assistant.",
                    "launch-task",
                  )
                }
              >
                Copy task to read it
              </MenuItem>
              <MenuSeparator />
              {override("checked", "I checked it myself")}
              {override("without", "Continue without it")}
              {launch.quiet && (
                <MenuItem
                  disabled={action.busy || !!waits}
                  description={waits}
                  onSelect={() => answer("notify")}
                >
                  Tell me when it can&apos;t look
                </MenuItem>
              )}
            </Menu>
          )}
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
