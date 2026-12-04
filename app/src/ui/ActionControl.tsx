import {
  useEffect,
  useId,
  useRef,
  type ComponentProps,
  type ReactNode,
} from "react";
import { Button } from "./Button";
import { Feedback } from "./Feedback";
import { JobStatus } from "./JobStatus";
import { busyBeside } from "./jobStatusText";
import type { Job } from "../api/contracts";
import { useFeedbackOwner, useOutcomeShown } from "./FeedbackOwners";

// A success finished before this interface loaded is old news, not shown
// beside the control; failures stay until a newer attempt replaces them.
const loadedAt = performance.timeOrigin;
export const earlierSuccess = (job: Pick<Job, "status" | "updated">) =>
  job.status === "complete" &&
  !!job.updated &&
  Date.parse(job.updated) < loadedAt;

export function ActionControl({
  label,
  pending = false,
  pendingText = "Working…",
  error = "",
  notice = "",
  inline = false,
  feedbackKey,
  disabledReason = "",
  note = "",
  job: reported,
  icon,
  ...button
}: Omit<ComponentProps<typeof Button>, "children"> & {
  label: string;
  /** An icon before the label, for actions the icon rule marks (open a folder, add). */
  icon?: ReactNode;
  /** The action key whose result this control reports, so fallbacks skip it. */
  feedbackKey?: string;
  pendingText?: string;
  error?: string;
  notice?: string;
  /**
   * The toolbar presentation: pending text replaces the label and the result
   * appears once beside the action. In a row of related inline steps, such as
   * a run's buttons, only the last control shows the one result, so a result
   * never moves the button just clicked.
   */
  inline?: boolean;
  /** Shown beside the control while it is disabled for this reason. */
  disabledReason?: string;
  /** Shown beside the enabled control, with no result to show, for what to
   * know before using it. */
  note?: string;
  job?: Pick<Job, "label" | "status" | "message" | "updated">;
}) {
  // Each status shows once: a success that a status heading for this action
  // already says Done is left out here. Pending work and failures always
  // stay beside the control.
  const shown = useOutcomeShown(feedbackKey);
  const job =
    reported &&
    !earlierSuccess(reported) &&
    !(shown && reported.status === "complete")
      ? reported
      : undefined;
  const { busy: active, announce } = job
    ? busyBeside({ label: job.label || label, status: job.status })
    : { busy: false, announce: "" };
  useFeedbackOwner(feedbackKey);
  const feedbackId = useId();
  const control = useRef<HTMLDivElement>(null);
  const feedback = useRef<HTMLDivElement>(null);
  const invoked = useRef(false);
  const failure =
    error ||
    (job && ["failed", "interrupted"].includes(job.status)
      ? job.message || job.status
      : "");
  useEffect(() => {
    if (failure && !pending && !active && invoked.current) {
      invoked.current = false;
      if (
        document.activeElement === document.body ||
        control.current?.contains(document.activeElement)
      ) {
        feedback.current?.scrollIntoView({
          block: "nearest",
          inline: "nearest",
        });
      }
    }
  }, [failure, pending, active]);
  const result =
    pending || (inline && active) ? (
      !inline && <Feedback loading loadingText={pendingText} />
    ) : error ? (
      <Feedback error={error} />
    ) : job ? (
      <JobStatus
        compact
        // The busy button is the one sign that the job is at work.
        progressOnly={active}
        job={{
          label: job.label || label,
          status: job.status,
          message: job.message,
        }}
      />
    ) : notice && !shown ? (
      <Feedback notice={notice} />
    ) : button.disabled && disabledReason ? (
      <span className="action-control-reason">{disabledReason}</span>
    ) : !button.disabled && note ? (
      <span className="action-control-reason">{note}</span>
    ) : null;
  return (
    <div
      className={`action-control${inline ? " action-control--inline" : ""}`}
      ref={control}
    >
      <Button
        {...button}
        pending={pending || !!active}
        onClick={(event) => {
          invoked.current = true;
          button.onClick?.(event);
        }}
        aria-describedby={[button["aria-describedby"], feedbackId]
          .filter(Boolean)
          .join(" ")}
      >
        {!(pending || active) && icon}
        <span className="action-control-label">
          {inline && (pending || active) ? pendingText : label}
        </span>
      </Button>
      <div id={feedbackId} className="action-control-feedback" ref={feedback}>
        {result}
      </div>
      {active && !pending && !inline && !error && (
        // Screen readers still hear the state the busy button shows; out of
        // the feedback, it leaves the feedback empty until there is progress.
        <span className="sr-only" role="status">
          {announce}
        </span>
      )}
    </div>
  );
}
