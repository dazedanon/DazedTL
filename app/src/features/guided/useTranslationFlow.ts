import {
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { api } from "../../api/client";
import { messageOf } from "../../api/errors";
import type { GuidedState, Job, Phase, Preview } from "../../api/contracts";
import { useAction } from "../../state/useAction";
import { saveModel } from "../settings/ModelMenu";
import { estimateFollowup, preparationFollowup } from "./translationView";

export type TranslationFlowState = {
  phase: Phase;
  mode: "batch" | "translate";
  files: string[];
  /** When Translate was clicked, for the time the flow has taken. */
  started: number;
  stage:
    | "preparing"
    | "estimating"
    | "batch"
    | "review"
    | "empty"
    | "error"
    | "canceling";
  estimateId?: string;
  /** The estimate is the last one, reopened because nothing changed. */
  reused?: boolean;
  /** The finished estimate's figures, shown while a Batch is prepared. */
  estimate?: Record<string, unknown>;
  runId?: string;
  job?: Job;
  preview?: Preview;
  decision?: boolean;
  namesApproved?: boolean;
  error?: string;
};
/** Working stages; the others show a result or an approval inside the dialog. */
export const flowLoading = (state: TranslationFlowState) =>
  ["preparing", "estimating", "batch", "canceling"].includes(state.stage);
type Session = {
  state: TranslationFlowState;
  advanced: boolean;
  canceled: boolean;
  finished: boolean;
  answeredApproval?: string;
};
type Options = {
  projectId: string;
  phase: Phase;
  mode: "batch" | "translate";
  files: string[];
  state: GuidedState;
  dirty: boolean;
  busy: boolean;
  /** A worker or job still runs, which settings wait for. */
  running: boolean;
  save: () => Promise<void>;
  settle: () => Promise<unknown> | void;
};

/** One visible operation, driven by the existing observer and guarded actions. */
export function useTranslationFlow(options: Options) {
  const latest = useRef(options);
  useLayoutEffect(() => {
    latest.current = options;
  });
  const current = useRef<Session | null>(null);
  const [state, setState] = useState<TranslationFlowState | null>(null);
  // Sessions keep `finished` as the guard against repeated submissions; this
  // copy only lets render show the current session as busy.
  const [finished, setFinished] = useState(false);
  function markFinished(session: Session, value: boolean) {
    session.finished = value;
    if (current.current === session) setFinished(value);
  }
  const action = useAction({
    after: async () => {
      try {
        await latest.current.settle();
      } catch (error) {
        const session = current.current;
        if (session) {
          markFinished(session, false);
          session.canceled = false;
          change(session, { stage: "error", error: messageOf(error) });
        }
        throw error;
      }
    },
  });
  const [claimed, setClaimed] = useState<ReadonlySet<string>>(() => new Set());
  useEffect(
    () => () => {
      if (current.current) current.current.canceled = true;
      current.current = null;
    },
    [],
  );
  function change(session: Session, patch: Partial<TranslationFlowState>) {
    if (current.current !== session) return;
    session.state = { ...session.state, ...patch };
    setState(session.state);
  }
  function finish(session: Session) {
    if (current.current === session) {
      current.current = null;
      setState(null);
      setFinished(false);
    }
  }
  async function abandon(session: Session) {
    // A finished estimate stays, so the next Translate reopens it while
    // nothing changes; only unfinished work and Batch preparation go.
    const id =
      session.state.runId ||
      (!session.advanced ? session.state.estimateId : undefined);
    if (id) await api.guided.discardPreparation(options.projectId, id);
    markFinished(session, true);
  }
  const canceled = (session: Session) =>
    session.canceled || current.current !== session;
  function perform(
    session: Session,
    task: () => Promise<void>,
    discardCanceled = true,
    notice = "",
  ) {
    const pending = action.run(
      async () => {
        try {
          await task();
          if (session.canceled && discardCanceled) await abandon(session);
        } catch (error) {
          session.canceled = false;
          change(session, { stage: "error", error: messageOf(error) });
          throw error;
        }
      },
      notice,
      "translation-flow",
    );
    void pending.then((result) => {
      if (result.ok && session.finished) finish(session);
    });
    return pending;
  }
  function start(files = latest.current.files) {
    if (current.current || action.busy || latest.current.busy) return;
    const session: Session = {
      advanced: false,
      canceled: false,
      finished: false,
      state: {
        phase: latest.current.phase,
        mode: latest.current.mode,
        files: [...files],
        started: Date.now(),
        stage: "preparing",
      },
    };
    current.current = session;
    setState(session.state);
    setFinished(false);
    void perform(session, async () => {
      await latest.current.save();
      if (canceled(session)) return;
      await api.phase(options.projectId, session.state.phase);
      if (canceled(session)) return;
      const preview = await api.preview(options.projectId, "start", undefined, {
        mode: "estimate",
      });
      if (canceled(session)) return;
      const estimate = await api.execute(options.projectId, preview.token);
      // Retain the ID even after cancellation so a late reply is discarded,
      // never followed into another preparation or paid submission.
      session.state.estimateId = estimate.id;
      if (!canceled(session))
        change(session, {
          stage: "estimating",
          job: estimate,
          // A new estimate is still working when it is returned.
          reused: estimate.status === "complete",
        });
    });
  }
  // Follows the observed estimate or preparation for the current session.
  const follow = useEffectEvent(() => {
    const session = current.current;
    if (!session || session.canceled || session.finished || action.busy) return;
    const value = session.state;
    if (value.stage === "estimating" && value.estimateId && !session.advanced) {
      const result = estimateFollowup(
        value.estimateId,
        options.state.estimates[value.phase],
        options.state.runs,
        options.dirty ||
          value.phase !== options.phase ||
          value.mode !== options.mode,
      );
      if (result.kind === "waiting") {
        if (result.job && result.job !== value.job)
          change(session, { job: result.job });
        return;
      }
      session.advanced = true;
      if (result.kind === "failed" || result.kind === "stale") {
        change(session, {
          stage: "error",
          error:
            result.kind === "stale"
              ? "The selection or guidance changed. Prepare a fresh estimate."
              : result.job?.message || "The estimate could not finish.",
        });
      } else if (result.kind === "empty" && value.phase !== "variables") {
        change(session, { stage: "empty", job: result.job });
        // The finished check is the result, not a preparation to cancel. The
        // backend keeps it as file status and replaces the estimate with a
        // run that writes earlier translations into the files, sending
        // nothing; the files read Working until it ends.
        void perform(
          session,
          async () => {
            await api.guided.settleEmptyEstimate(
              options.projectId,
              value.estimateId!,
            );
          },
          false,
        );
      } else {
        change(session, {
          stage: "batch",
          job: undefined,
          estimate: result.job?.estimate ?? undefined,
        });
        void perform(session, async () => {
          const preview = await api.preview(
            options.projectId,
            "start",
            undefined,
            { mode: value.mode },
          );
          if (canceled(session)) return;
          if (value.mode === "translate") {
            change(session, { stage: "review", preview });
            return;
          }
          const run = await api.execute(options.projectId, preview.token);
          session.state.runId = run.id;
          setClaimed((previous) => new Set(previous).add(run.id));
          if (!canceled(session)) change(session, { stage: "batch" });
        });
      }
    } else if (value.stage === "batch" && value.runId) {
      const result = preparationFollowup(
          value.runId,
          options.state.runs,
          session.answeredApproval,
        ),
        job = result.job;
      if (result.kind === "review")
        change(session, { stage: "review", job, decision: undefined });
      else if (result.kind === "failed")
        change(session, {
          stage: "error",
          error: job?.message || "Request preparation did not finish.",
          job,
        });
      else if (result.kind === "empty")
        change(session, { stage: "empty", job });
      else if (job && job !== value.job) change(session, { job });
    }
  });
  useEffect(
    () => follow(),
    [
      options.state.runs,
      options.state.estimates,
      options.dirty,
      options.phase,
      options.mode,
      action.busy,
      state,
    ],
  );
  function cancel() {
    const session = current.current;
    if (!session) return;
    // The approved name pass is retained paid work. Closing its preparation
    // view must not try to discard it or stop the continuing Batch collection.
    if (session.state.namesApproved) {
      finish(session);
      return;
    }
    if (
      session.state.stage === "error" ||
      (session.state.stage === "empty" &&
        session.state.job?.mode === "estimate")
    ) {
      finish(session);
      return;
    }
    session.canceled = true;
    change(session, { stage: "canceling" });
    if (!action.busy) void perform(session, async () => {});
  }
  function answer(approved: boolean) {
    const session = current.current;
    if (!session || session.finished || action.busy) return;
    const value = session.state;
    change(session, { decision: approved });
    void perform(
      session,
      async () => {
        if (value.job?.approval) {
          const prompt = value.job.approval;
          await api.answer(options.projectId, prompt.token, approved);
          session.answeredApproval = prompt.token;
          if (approved && prompt.kind === "speakers")
            change(session, {
              stage: "batch",
              job: { ...value.job, approval: undefined },
              namesApproved: true,
              decision: undefined,
            });
          else markFinished(session, true);
        } else if (approved && value.preview) {
          const run = await api.execute(options.projectId, value.preview.token);
          session.state.runId = run.id;
          markFinished(session, true);
        } else await abandon(session);
      },
      false,
      approved ? "" : "Estimate declined. Nothing was submitted.",
    );
  }
  function dismiss() {
    if (current.current) finish(current.current);
  }
  /**
   * Switches the reviewed model and prepares the same files again: the
   * reviewed preparation goes first, as Cancel removes it, since settings
   * can't change while it waits; an estimate whose requests still hold is
   * then priced again at once.
   */
  async function switchModel(model: string) {
    const session = current.current;
    if (!session || session.state.namesApproved || action.busy) return;
    const files = session.state.files;
    session.canceled = true;
    change(session, { stage: "canceling" });
    const released = await perform(session, async () => {});
    if (!released.ok) return;
    // The files are prepared again whichever model the save leaves.
    try {
      // Settings wait for the reviewed preparation's worker to end, which
      // the snapshots after its discard show.
      await latest.current.settle();
      const until = Date.now() + 30_000;
      while (latest.current.running) {
        if (Date.now() > until)
          throw new Error("The reviewed preparation is still stopping.");
        await new Promise((resolve) => setTimeout(resolve, 200));
      }
      await saveModel(model);
    } finally {
      start(files);
    }
  }
  return {
    state,
    /** The last finished decision's result, shown beside Translate. */
    notice: action.notice,
    active: !!state || action.busy,
    pending: action.busy || (!!state && flowLoading(state)),
    busy: action.busy || finished,
    claimed,
    start,
    cancel,
    answer,
    dismiss,
    switchModel,
    retry: () => {
      const files = current.current?.state.files;
      dismiss();
      start(files);
    },
  };
}
