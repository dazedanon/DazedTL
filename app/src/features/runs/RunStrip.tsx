/**
 * The run strip and the controls it shares with the Runs list: one status
 * for the run a screen shows, its actions, and the dialogs they open. An
 * action on a run is held across every screen until the app observes what
 * it wrote, so the strip on two screens, a double click or a click while the
 * run changes under it submits nothing twice.
 */
import { useState, useSyncExternalStore, type ReactNode } from "react";
import { MoreHorizontal } from "lucide-react";
import { api } from "../../api/client";
import type { BatchCancellation, TranslationJob } from "../../api/contracts";
import { useApplication } from "../../app/ApplicationProvider";
import { flushDrafts } from "../../state/leaveGuards";
import { useAction } from "../../state/useAction";
import { useOnChange } from "../../state/useOnChange";
import { useRead } from "../../state/useRead";
import { ActionBar } from "../../ui/ActionBar";
import { Button } from "../../ui/Button";
import { DialogBody, DialogHeader } from "../../ui/Dialog";
import { Feedback, Message } from "../../ui/Feedback";
import { FieldRow } from "../../ui/FieldRow";
import { Menu, MenuItem, MenuSeparator } from "../../ui/Menu";
import { Modal } from "../../ui/Modal";
import { Notice } from "../../ui/Notice";
import { StatusIcon } from "../../ui/StatusIcon";
import { plural } from "../../ui/displayText";
import { TranslationCost } from "../guided/TranslationReview";
import type { GuidedIntent } from "../guided/workspace/model";
import type { RunAction, Strip, StripAction } from "./runsView";

// Runs with an action in flight, as `${project}:${run}`, on every screen.
const held = new Set<string>();
const listeners = new Set<() => void>();
let version = 0;
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};
const changed = () => {
  version += 1;
  for (const listener of listeners) listener();
};

/** A run's action and its feedback, refused while any screen's action on the
 * same run is in flight, until the app observes what it wrote. */
function useRunAction(hold: string) {
  const action = useAction({ observer: useApplication() });
  useSyncExternalStore(subscribe, () => version);
  const run = async (
    task: () => Promise<unknown>,
    message: string,
    key: string,
  ) => {
    if (held.has(hold)) return { ok: false as const };
    held.add(hold);
    changed();
    try {
      return await action.run(task, message, key);
    } finally {
      held.delete(hold);
      changed();
    }
  };
  return { ...action, run, busy: action.busy || held.has(hold) };
}

/** Approves an Assistant-led or Manual run's estimate and starts it, or
 * starts its approved work again: what Approve and Resume send everywhere. */
async function startRun(
  projectId: string,
  run: Pick<TranslationJob, "id" | "approved" | "approval_token">,
) {
  await flushDrafts();
  await api.translation.start(
    projectId,
    run.id,
    run.approved ? "" : run.approval_token,
  );
}

/** A waiting estimate's cost, as Approve shows it before anything is sent. */
export function EstimateCost({ run }: { run: TranslationJob }) {
  const quote = run.quote;
  if (!quote) return null;
  const mode = run.mode === "live" ? "live" : "batch";
  return (
    <>
      <TranslationCost
        value={{
          requests: quote.requests,
          input_tokens: quote.input_tokens,
          output_tokens: quote.output_tokens,
          [mode === "batch" ? "batch_cost" : "live_cost"]: quote.cost,
          ...(mode === "batch" && {
            batch_cached_cost: quote.batch_cost_reused,
            batch_max_cost: quote.cost,
          }),
          unestimated_thinking_tokens: quote.unestimated_thinking_tokens,
          thinking_effort: quote.thinking_effort,
        }}
        mode={mode}
      />
      {!run.preparing &&
        mode === "batch" &&
        quote.provider === "openrouter" && (
          <Notice>
            OpenRouter uses a 24-hour window, and a submitted Batch cannot be
            canceled through this app.
          </Notice>
        )}
    </>
  );
}

/** Asks before canceling a provider Batch, with what the cancellation covers. */
function CancelBatchDialog({
  preview,
  busy,
  error,
  close,
  confirm,
}: {
  preview: BatchCancellation;
  busy: boolean;
  error: string;
  close: () => void;
  confirm: () => void;
}) {
  return (
    <Modal
      label="Cancel provider Batch"
      size="md"
      className="guided-sheet translation-review"
      dismissible={!busy}
      onDismiss={close}
    >
      <DialogHeader title="Cancel this Batch?" />
      <DialogBody>
        <p>
          {preview.model} · {preview.requests} requests · {preview.provider}
        </p>
        <p className="batch-run-files">{preview.batchId}</p>
        <p>
          The provider will stop unfinished requests where possible. Requests
          already running may finish and be billed. Cancellation can take
          several minutes.
        </p>
        <p>
          This affects the whole provider Batch. The run’s files are:{" "}
          {preview.files.join(", ")}.
        </p>
        <p>
          Saved requests and responses are retained. Available results are
          collected automatically after cancellation finishes. Cancellation does
          not submit replacement work.
        </p>
      </DialogBody>
      <ActionBar feedback={<Message message={error} />}>
        <Button disabled={busy} onClick={close}>
          Back
        </Button>
        <Button
          variant="danger"
          pending={busy}
          disabled={!!error}
          onClick={confirm}
        >
          Cancel Batch
        </Button>
      </ActionBar>
    </Modal>
  );
}

/** Asks for the provider's job ID of a submission it never confirmed. */
function AttachJobDialog({
  busy,
  error,
  disabled,
  close,
  attach,
}: {
  busy: boolean;
  error: string;
  disabled: boolean;
  close: () => void;
  attach: (id: string) => void;
}) {
  const [id, setId] = useState("");
  return (
    <Modal
      label="Attach a provider job"
      size="sm"
      dismissible={!busy}
      onDismiss={close}
    >
      <DialogHeader title="Attach the matching provider job?" />
      <DialogBody>
        <p>
          Use the job ID from the provider for this exact submission. Collection
          will check its request IDs. This does not submit another batch.
        </p>
        <FieldRow id="attach-provider-job" label="Provider job ID" wide>
          {(props) => (
            <input
              {...props}
              value={id}
              onChange={(event) => setId(event.target.value)}
            />
          )}
        </FieldRow>
      </DialogBody>
      <ActionBar feedback={error && <Feedback error={error} />}>
        <Button disabled={busy} onClick={close}>
          Back
        </Button>
        <Button
          variant="primary"
          disabled={!id.trim() || disabled}
          pending={busy}
          onClick={() => attach(id)}
        >
          Attach job
        </Button>
      </ActionBar>
    </Modal>
  );
}

/** Records that the user checked a Live request that may have been billed,
 * so the assistant can prepare a new quote for it. */
function AllowQuoteDialog({
  projectId,
  run,
  index,
  busy,
  error,
  close,
  resolve,
}: {
  projectId: string;
  run: string;
  index: number;
  busy: boolean;
  error: string;
  close: () => void;
  resolve: (id: string, fingerprint: string) => void;
}) {
  const [reviewed, setReviewed] = useState(false);
  const read = useRead(`${projectId}:${run}:${index}`, () =>
    api.translation.request(projectId, run, index),
  );
  const request = read.value?.request;
  return (
    <Modal
      label="Allow a new quote"
      size="sm"
      dismissible={!busy}
      onDismiss={close}
    >
      <DialogHeader
        title="Allow a new quote for this request?"
        description={request?.id}
      />
      <DialogBody>
        <p>
          This request may already have been billed. Check the provider before
          allowing another attempt.
        </p>
        <label className="toggle">
          <input
            type="checkbox"
            checked={reviewed}
            onChange={(event) => setReviewed(event.target.checked)}
          />
          I reviewed the outcome and want to prepare a new quote for this
          request.
        </label>
      </DialogBody>
      <ActionBar
        feedback={
          <Message
            message={
              error ||
              (read.error === undefined ? "" : "The request could not be read.")
            }
          />
        }
      >
        <Button disabled={busy} onClick={close}>
          Back
        </Button>
        <Button
          variant="primary"
          disabled={!reviewed || !request}
          pending={busy || read.pending}
          onClick={() => resolve(request!.id, request!.fingerprint)}
        >
          Record review; allow a new quote
        </Button>
      </ActionBar>
    </Modal>
  );
}

/** Shows a waiting estimate's cost and approves it, as Progress does. */
function ApproveDialog({
  run,
  busy,
  error,
  disabled,
  close,
  approve,
}: {
  run: TranslationJob;
  busy: boolean;
  error: string;
  disabled?: string;
  close: () => void;
  approve: () => void;
}) {
  return (
    <Modal
      label="Approve estimate"
      size="md"
      className="translation-review"
      dismissible={!busy}
      onDismiss={close}
    >
      <DialogHeader
        title="Approve this estimate?"
        description={`${run.quote?.model ?? ""} · nothing is sent until you approve`}
      />
      <DialogBody>
        <EstimateCost run={run} />
      </DialogBody>
      <ActionBar feedback={<Message message={error || disabled || ""} />}>
        <Button disabled={busy} onClick={close}>
          Back
        </Button>
        <Button
          variant="primary"
          pending={busy}
          disabled={!!disabled}
          onClick={approve}
        >
          {run.mode === "live"
            ? "Approve and start Live"
            : "Approve and submit Batch"}
        </Button>
      </ActionBar>
    </Modal>
  );
}

/** The Guided workspace's own reviews, which a strip or the Runs list opens
 * for a run: its cost approval, its resume and its saved output's Apply. */
export type RunReview = (
  kind: "review-cost" | "review-resume" | "reapply",
  run: string,
) => void;

/** Opens a run's review on the Guided page, from a screen without its
 * workspace, such as Lines or the Runs list. */
export const guidedReview =
  (open: (intent: GuidedIntent) => void): RunReview =>
  (kind, runId) =>
    open({
      kind:
        kind === "review-cost"
          ? "review"
          : kind === "review-resume"
            ? "resume"
            : "reapply",
      runId,
    });

type Dialog =
  | { kind: "cancel-batch"; preview: BatchCancellation }
  | { kind: "approve" }
  | { kind: "attach"; batch: number }
  | { kind: "allow-quote"; request: number };

const messages: Partial<Record<RunAction["kind"], string>> = {
  stop: "Stop requested. Saved work is retained.",
  collect: "Saving collected responses.",
};

/**
 * A run's actions: the first that needs the user, or else the first, as a
 * button, and the rest with Save diagnostics in its menu, with the dialogs
 * they open and their feedback for the caller to place.
 */
export function useRunControls({
  projectId,
  run,
  actions,
  review,
  costInView = false,
  label,
}: {
  projectId: string;
  run: string;
  actions: readonly StripAction[];
  review?: RunReview;
  /** The estimate's cost shows beside the controls, so Approve starts. */
  costInView?: boolean;
  /** Names the run for the menu's screen-reader label. */
  label: string;
}): {
  controls: ReactNode;
  error: string;
  notice: string;
} {
  const { snapshot } = useApplication();
  const action = useRunAction(`${projectId}:${run}`);
  const saving = useAction();
  const [dialog, setDialog] = useState<Dialog | null>(null);
  // What an action said and the dialog it opened belong to their run: once a
  // screen shows another, such as a new estimate replacing a refused one,
  // they would read as that run's.
  useOnChange(run, () => {
    action.clear();
    saving.clear();
    setDialog(null);
  });
  const job = snapshot?.translation?.jobs.find((item) => item.id === run);
  const act = (item: (typeof actions)[number]) => {
    const go = (task: () => Promise<unknown>, message = "") =>
      void action.run(task, message, item.kind);
    switch (item.kind) {
      case "review-cost":
      case "review-resume":
      case "reapply":
        return review?.(item.kind, run);
      case "stop":
        return go(() => api.stop(projectId, run), messages.stop);
      case "collect":
        return go(
          () => api.guided.batchCollect(projectId, run),
          messages.collect,
        );
      case "queue":
        return go(
          () =>
            item.stopped
              ? api.resume(projectId, run)
              : api.stop(projectId, run),
          item.stopped
            ? "Continuing the approved queue."
            : "Queued work stopped. Submitted Batches continue at OpenRouter.",
        );
      case "cancel-batch":
        return go(async () =>
          setDialog({
            kind: "cancel-batch",
            preview: await api.guided.batchCancelPreview(
              projectId,
              run,
              item.batch,
            ),
          }),
        );
      case "approve":
        if (!costInView) return setDialog({ kind: "approve" });
        return job && go(() => startRun(projectId, job));
      case "resume":
        return job && go(() => startRun(projectId, job));
      case "pause":
        return go(() => api.translation.stop(projectId, run));
      case "discard":
      case "cancel":
        return go(() => api.translation.stop(projectId, run, true));
      case "attach":
        return setDialog({ kind: "attach", batch: item.batch });
      case "allow-quote":
        return setDialog({ kind: "allow-quote", request: item.request });
    }
  };
  // A dialog's write closes it once the app observes the change.
  const confirm = (task: () => Promise<unknown>, message = "") =>
    void action.run(
      async () => {
        await task();
        setDialog(null);
      },
      message,
      "dialog",
    );
  const dialogError = action.key === "dialog" ? action.error : "";
  const primary =
    actions.find((item) => item.needsYou && !item.disabled) ?? actions[0];
  const rest = actions.filter((item) => item !== primary);
  const save = async () => {
    const saved = await saving.run(
      async () => {
        const path = await window.dazedtl.saveDiagnostics(
          `dazedtl-run-${run}.json`,
        );
        return path && api.translation.diagnostics(projectId, run, path);
      },
      "",
      "diagnostics",
    );
    if (saved.ok && saved.value)
      saving.succeed(
        `Saved diagnostics with ${plural(saved.value.requests, "request")} to ${saved.value.path}`,
        "diagnostics",
      );
  };
  const controls = (
    <span className="run-controls">
      {primary && (
        <Button
          // Only Progress, where the cost shows, starts the run as its next
          // step; elsewhere the screen keeps its own primary.
          variant={
            costInView && ["approve", "resume"].includes(primary.kind)
              ? "primary"
              : "default"
          }
          disabled={action.busy || !!primary.disabled}
          title={primary.disabled}
          pending={action.busy && action.key === primary.kind}
          onClick={() => act(primary)}
        >
          {primary.label}
        </Button>
      )}
      <Menu
        variant="quiet"
        className="run-more"
        label={`Actions for ${label}`}
        aria-label={`More for ${label}`}
        title="Save diagnostics and more"
        trigger={<MoreHorizontal size={16} aria-hidden="true" />}
      >
        {rest.map((item) => (
          <MenuItem
            key={item.label}
            disabled={action.busy || !!item.disabled}
            description={item.disabled}
            onSelect={() => act(item)}
          >
            {item.label}
          </MenuItem>
        ))}
        {!!rest.length && <MenuSeparator />}
        <MenuItem
          disabled={saving.busy}
          description="One file with this run’s requests, replies and log, for a bug report. Keys are left out."
          onSelect={() => void save()}
        >
          Save diagnostics…
        </MenuItem>
      </Menu>
      {dialog?.kind === "cancel-batch" && (
        <CancelBatchDialog
          preview={dialog.preview}
          busy={action.busy}
          error={dialogError}
          close={() => setDialog(null)}
          confirm={() =>
            confirm(
              () => api.guided.batchCancel(projectId, dialog.preview.token),
              "Cancellation requested. The provider may still be finishing requests.",
            )
          }
        />
      )}
      {dialog?.kind === "approve" && job && (
        <ApproveDialog
          run={job}
          busy={action.busy}
          error={dialogError}
          disabled={actions.find((item) => item.kind === "approve")?.disabled}
          close={() => setDialog(null)}
          approve={() => confirm(() => startRun(projectId, job))}
        />
      )}
      {dialog?.kind === "attach" && (
        <AttachJobDialog
          busy={action.busy}
          error={dialogError}
          disabled={!!snapshot?.translation?.active}
          close={() => setDialog(null)}
          attach={(id) =>
            confirm(() =>
              api.translation.attach(projectId, run, dialog.batch, id),
            )
          }
        />
      )}
      {dialog?.kind === "allow-quote" && (
        <AllowQuoteDialog
          projectId={projectId}
          run={run}
          index={dialog.request}
          busy={action.busy}
          error={dialogError}
          close={() => setDialog(null)}
          resolve={(id, fingerprint) =>
            confirm(() =>
              api.translation.resolve(projectId, run, id, fingerprint),
            )
          }
        />
      )}
    </span>
  );
  // A dialog shows its own failure; what it did reads beside the run.
  return {
    controls,
    error: (action.key !== "dialog" && action.error) || saving.error,
    notice: action.notice || saving.notice,
  };
}

/**
 * A run's one status beside its screen's title, in place of the title's
 * description: its state, a line cut with an ellipsis that reads in full on
 * hover and to screen readers, and its actions.
 */
export function RunStrip({
  projectId,
  strip,
  review,
  costInView,
}: {
  projectId: string;
  strip: Strip;
  review?: RunReview;
  costInView?: boolean;
}) {
  const { controls, error, notice } = useRunControls({
    projectId,
    run: strip.run,
    actions: strip.actions,
    review,
    costInView,
    label: strip.title,
  });
  // A result reads in place of the detail: a failure until the next
  // attempt, a notice until the run's status moves on.
  const [spent, setSpent] = useState("");
  useOnChange(`${strip.title}|${strip.detail}`, () => setSpent(notice));
  useOnChange(notice, (value) => {
    if (!value) setSpent("");
  });
  const detail = error || (notice !== spent && notice) || strip.detail;
  return (
    <div
      className="run-strip"
      data-status={strip.status}
      data-failed={error ? "" : undefined}
    >
      <StatusIcon status={strip.status} size={14} />
      <span
        className="run-strip-text"
        role="status"
        title={`${strip.title}. ${detail}`}
      >
        <strong>{strip.title}</strong> <span>{detail}</span>
      </span>
      {controls}
    </div>
  );
}
