import { Check, LoaderCircle } from "lucide-react";
import type { TranslationJob } from "../api/contracts";
import { ExpandableText } from "./ExpandableText";
import { jobStatusText } from "./jobStatusText";

export function JobStatus({
  job,
  compact = false,
  progressOnly = false,
}: {
  job: Pick<TranslationJob, "label" | "status" | "message">;
  compact?: boolean;
  /** With compact, beside a busy button, which already says the job is at
   * work: only its progress shows, and nothing until it has some. */
  progressOnly?: boolean;
}) {
  const { active, state, detail } = jobStatusText(job, {
    compact,
    progressOnly,
  });
  if (progressOnly && !detail) return null;

  const stateLabel = (
    <span className="job-status-state" data-state={job.status}>
      {active ? (
        <LoaderCircle
          size={15}
          className="job-status-spinner"
          aria-hidden="true"
        />
      ) : job.status === "complete" ? (
        <Check size={15} aria-hidden="true" />
      ) : null}
      {state}
    </span>
  );

  return (
    <div
      className={`job-status-status${compact ? " job-status-status--compact" : ""}${progressOnly ? " job-status-status--progress" : ""}`}
      role="status"
      aria-atomic="true"
    >
      {compact && detail ? (
        // Beside a control, the state and a long detail read as one sentence
        // that stays two lines, like an action's other results.
        <p>
          <ExpandableText
            // Progress messages replace each other while an operation runs;
            // an expanded one stays open until the operation's state changes.
            key={`${job.label}:${job.status}`}
            text={detail}
            label={`${job.label} details`}
            appearance="inline"
            lines={2}
            lead={state ? <>{stateLabel} </> : undefined}
          />
        </p>
      ) : (
        <>
          <div className="job-status-heading">
            {!compact && <strong>{job.label}</strong>}
            {stateLabel}
          </div>
          {detail && <p>{detail}</p>}
        </>
      )}
    </div>
  );
}
