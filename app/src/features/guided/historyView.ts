import type { Job } from "../../api/contracts.ts";
import { plural } from "../../ui/displayText.ts";
import {
  activeRun,
  needsSubmissionReview,
  translatedOutputs,
} from "./translationView.ts";

type HistoryOutcome = {
  kind:
    | "active"
    | "approval"
    | "review"
    | "failed"
    | "stopped"
    | "canceled"
    | "estimate"
    | "saved"
    | "partial"
    | "missing"
    | "empty"
    | "finished";
  label: string;
  detail: string;
};
/** How a run names its phase. */
const phaseLabels: Record<string, string> = {
  database: "Database",
  dialogue: "Maps & events",
  advanced: "Other event text",
  variables: "Comparisons",
  speakers: "Speakers",
};
export const historyPhase = (job: Job) =>
  (job.logicalPhase && phaseLabels[job.logicalPhase]) || "Translation";
export const historyMode = (job: Job) =>
  job.mode === "estimate"
    ? "Estimate"
    : job.mode === "batch"
      ? "Batch"
      : job.mode === "speakers"
        ? "Names"
        : job.mode === "offline"
          ? "Offline"
          : "Live";

/** Describe retained evidence without treating a completed job as saved output. */
export function historyOutcome(job: Job): HistoryOutcome {
  const process = job.process;
  const saved =
    job.availableOutputs ??
    (job.outputsAvailable === true
      ? Object.keys(job.outputs || {})
      : undefined);
  // An output that changed nothing, such as one with nothing to translate,
  // saved no translation.
  const translated = saved && translatedOutputs(job, saved);
  const partialNames = new Set(job.partialOutputs || []);
  const partial = translated?.filter((name) => partialNames.has(name)) || [];
  const whole = translated?.filter((name) => !partialNames.has(name));
  const output = [
    whole?.length ? `${plural(whole.length, "file")} saved` : "",
    partial.length ? `${plural(partial.length, "partial file")} saved` : "",
  ]
    .filter(Boolean)
    .join(" · ");
  const prepared = process?.prepared;
  const received = process?.received;
  // Requests the provider errored, refused or never received.
  const failed = process?.failed;
  const requestDetail = [
    failed ? `${failed.toLocaleString()} failed` : "",
    process?.remaining ? `${process.remaining.toLocaleString()} unsent` : "",
    received ? `${received.toLocaleString()} received` : "",
  ]
    .filter(Boolean)
    .join(" · ");
  const evidence =
    [output, requestDetail].filter(Boolean).join(" · ") ||
    (prepared != null
      ? `${plural(prepared, "request")} prepared`
      : "Request counts not recorded");
  if (job.approval)
    return {
      kind: "approval",
      label: "Review cost",
      detail:
        prepared != null
          ? `${plural(prepared, "request")} prepared`
          : "Approval required",
    };
  const atProvider = job.mode === "batch" && !!job.phase?.startsWith("poll");
  if (activeRun(job))
    return {
      kind: "active",
      label:
        job.mode === "estimate"
          ? "Estimating"
          : job.phase === "poll_capacity"
            ? "Waiting for capacity"
            : // The provider has finished; the app downloads its results.
              job.process?.monitoring?.state === "collecting"
              ? "Receiving results"
              : atProvider
                ? "At provider"
                : "In progress",
      // Requests at the provider are submitted, not merely prepared.
      detail:
        atProvider && !output && !requestDetail && prepared != null
          ? `${plural(prepared, "request")} submitted`
          : evidence,
    };
  if (needsSubmissionReview(job))
    return {
      kind: "review",
      label: "Check submission",
      detail: process?.uncertain
        ? `${plural(process.uncertain, "uncertain request")}`
        : evidence,
    };
  if (job.status === "failed")
    return { kind: "failed", label: "Failed", detail: evidence };
  if (job.status === "interrupted" || job.status === "stopped")
    return {
      kind: "stopped",
      label: job.status === "stopped" ? "Stopped" : "Interrupted",
      detail: evidence,
    };
  if (job.status === "canceled" || job.status === "cancelled")
    return { kind: "canceled", label: "Canceled", detail: evidence };
  if (job.mode === "estimate")
    return {
      kind: "estimate",
      label: "Estimate ready",
      detail:
        prepared != null
          ? `${plural(prepared, "request")} planned`
          : "Request count not recorded",
    };
  const savedNames = new Set(saved);
  const missing = Object.keys(job.outputs || {}).filter(
    (name) => saved && !savedNames.has(name),
  );
  if (
    missing.length ||
    (job.outputsAvailable === false &&
      Object.keys(job.outputs || {}).length &&
      !saved)
  )
    return {
      kind: "missing",
      label: "Output unavailable",
      detail: output || "Saved output could not be verified",
    };
  if (process?.validationIssues?.length)
    return {
      kind: "partial",
      label: output ? "Saved with issues" : "Validation failed",
      detail: [
        output,
        process.rejected
          ? `${process.rejected} ${process.rejected === 1 ? "request" : "requests"} rejected`
          : "Translation validation needs review",
      ]
        .filter(Boolean)
        .join(" · "),
    };
  if (partial.length)
    return { kind: "partial", label: "Progress saved", detail: output };
  if (whole?.length)
    return { kind: "saved", label: "Output saved", detail: output };
  if (saved === undefined && Object.keys(job.outputs || {}).length)
    return {
      kind: "finished",
      label: "Finished",
      detail: "Output availability not recorded",
    };
  if (prepared === 0)
    return { kind: "empty", label: "No new requests", detail: "" };
  return {
    kind: "finished",
    label:
      job.status === "complete" ? "Finished" : job.status.replaceAll("_", " "),
    detail: requestDetail || "Output not recorded",
  };
}

function dayKey(created?: string): string {
  const value = new Date(created || "");
  return Number.isNaN(value.getTime())
    ? "undated"
    : `${value.getFullYear()}-${value.getMonth()}-${value.getDate()}`;
}
/** "Today" or "Yesterday" for a recent day, otherwise undefined. */
function recentDay(date: Date) {
  const now = new Date(),
    yesterday = new Date(now);
  yesterday.setDate(yesterday.getDate() - 1);
  const day = dayKey(date.toISOString());
  return day === dayKey(now.toISOString())
    ? "Today"
    : day === dayKey(yesterday.toISOString())
      ? "Yesterday"
      : undefined;
}
const shortDate = (date: Date) =>
  date.toLocaleDateString([], {
    month: "short",
    day: "numeric",
    ...(date.getFullYear() !== new Date().getFullYear()
      ? { year: "numeric" }
      : {}),
  });
export function historyDate(created?: string): string {
  const date = new Date(created || "");
  if (Number.isNaN(date.getTime())) return "Date not recorded";
  return `${recentDay(date) || date.toLocaleDateString([], { weekday: "short" })} · ${shortDate(date)}`;
}
/** A run's start time as its row in the Runs list shows it. */
export const historyTime = (created: string) =>
  new Date(created).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
  });
/** When a run started, in words that find its row in the Runs list. */
export function historyWhen(created?: string): string {
  const date = new Date(created || "");
  if (!created || Number.isNaN(date.getTime())) return "";
  const day = recentDay(date);
  return `${day ? day.toLowerCase() : "on " + shortDate(date)} at ${historyTime(created)}`;
}
