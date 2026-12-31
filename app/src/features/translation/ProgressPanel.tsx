import { useState, type ReactNode } from "react";
import { api } from "../../api/client";
import type {
  Coverage,
  QaState,
  TranslationJob,
  TranslationOptions,
  TranslationState,
} from "../../api/contracts";
import { flushDrafts } from "../../state/leaveGuards";
import { useMinute } from "../../state/useMinute";
import { useLanguages } from "../../app/LanguagesProvider";
import type { useAction } from "../../state/useAction";
import { ActionControl } from "../../ui/ActionControl";
import { ActionList } from "../../ui/ActionList";
import { AssistantTask } from "../../ui/AssistantTask";
import { Button } from "../../ui/Button";
import { DialogBody, DialogHeader } from "../../ui/Dialog";
import { HelpPopover } from "../../ui/HelpPopover";
import type { DisplayState } from "../../ui/displayStatus";
import { timeAgo } from "../../ui/displayText";
import { JobStatus } from "../../ui/JobStatus";
import { StatusPanel } from "../../ui/StatusPanel";
import { Modal } from "../../ui/Modal";
import { Notice } from "../../ui/Notice";
import { StepProgress } from "../../ui/StepProgress";
import { EstimateCost, RunStrip } from "../runs/RunStrip";
import { assistantStrip } from "../runs/runsView";
import { ModelMenu } from "../settings/ModelMenu";
import type { SettingsSection } from "../settings/Settings";
import type { ProjectLink } from "../guided/workspace/model";
import {
  approvalUntold,
  attemptJobs,
  awaitingQuote,
  declinedEstimate,
  declinedRun,
  estimateOutdated,
  finishingRun,
  latestApiRun,
  outdatedNote,
  priceRange,
  redoneEstimate,
} from "./apiRun";
import { assistantRunState, phaseStates, stopLine } from "./assistantPhases";
import { DeclinedLines } from "./DeclinedLines";
import { GameProblem } from "./GameProblem";
import { launchLook } from "./launchLooks";
import { modeLabels } from "./OptionsPanel";
import { OpenReleaseFolder, patchWaiting } from "./ReleaseTab";
import { ReleaseArtifactRow } from "../guided/Release";
import { StartOver } from "./StartOver";

/** The assistant reports at least every 10 minutes while it works. */
const QUIET_MINUTES = 20;
const money = (value: number) => "$" + value.toFixed(2);

/**
 * Where the assistant's run stands, from its saved reports: what it needs,
 * which phase it is in, what is translated, and any API run the app holds.
 */
export function ProgressPanel({
  state,
  options,
  action,
  openProject,
  showOptions,
  settings,
  disabled,
  resume,
  qa,
  finalCheck,
  checksOnly,
  openQa,
  feedback,
}: {
  state: TranslationState;
  options: TranslationOptions;
  action: ReturnType<typeof useAction>;
  openProject: ProjectLink;
  showOptions: () => void;
  settings: (section?: SettingsSection) => void;
  /** Work is running, which holds the model as it holds Options. */
  disabled: boolean;
  /** Copies the prompt that hands the work back to the assistant. */
  resume: ReactNode;
  /** The text QA task the assistant prepared, if any. */
  qa: QaState | null;
  /** For MV/MZ, the final check's playtest has yet to settle after QA. */
  finalCheck: boolean;
  /** Options turn Text QA's review off, so QA is its checks only. */
  checksOnly: boolean;
  openQa: () => void;
  /** The assistant's tool feedback row, once it saved some. */
  feedback: ReactNode;
}) {
  const now = useMinute();
  const languages = useLanguages();
  const [report, setReport] = useState(false);
  const progress = state.progress;
  const reported = !!progress?.updated_at;
  // The latest sign of the assistant is its use of the helper, which also
  // sends its reports. An API run republishes the report while it works, so
  // the report's time stands in only for projects from before DazedTL noted
  // helper use.
  const activity = state.assistantSeenAt || progress?.updated_at || undefined;
  const stop = state.assistantStopped;
  const status = assistantRunState(progress, !!activity, finalCheck, stop);
  const text = progress?.metrics.text;
  const images = progress?.metrics.images;
  const movies = progress?.metrics.movies;
  const attempt = attemptJobs(state);
  const run = latestApiRun(attempt);
  const declined = declinedRun(attempt);
  const untold = approvalUntold(run, state.assistantSeenAt);
  // An outdated estimate is redone here, and its panel shows that work.
  const redo =
    run && estimateOutdated(run) && !run.finishes
      ? redoneEstimate(attempt, run)
      : undefined;
  // The API run's reminders already say to paste the prompt.
  const quiet =
    status === "waiting" &&
    !untold &&
    !estimateOutdated(run) &&
    now - new Date(activity!).getTime() > QUIET_MINUTES * 60_000;
  const problem = state.launch?.problem;
  // Declined lines report their own estimate beside its button.
  const operation = attempt.find(
    (job) =>
      job.kind === "operation" &&
      job.action !== "start_over" &&
      // No screen shows a look at the game.
      !launchLook(job) &&
      !job.finishes &&
      job.id !== redo?.id &&
      ["running", "waiting"].includes(job.status),
  );
  const total = text && (text.total ?? text.discovered);
  // The patch the assistant packaged, or Release saved, for the Patch phase.
  const patch = state.release?.artifacts.find((item) => item.kind === "patch");
  const qaQuestions =
    qa && !qa.applied && qa.current
      ? qa.questions.filter((row) => !row.choice).length
      : 0;
  return (
    <>
      <div className="translation-mode-summary">
        {options.mode !== "agent" && state.connection ? (
          <>
            <span>
              {modeLabels[options.mode]} · {state.connection.name} ·
            </span>
            <ModelMenu
              model={state.connection.model}
              connection={state.connection.name}
              disabled={disabled}
              manage={() => settings("api")}
            />
          </>
        ) : (
          <>
            <span>{modeLabels[options.mode]}</span>
            <Button variant="link" onClick={showOptions}>
              Change mode
            </Button>
          </>
        )}
      </div>
      <AssistantTask
        state={status}
        progress={activity && "last active " + timeAgo(activity, now)}
        description={
          (stop && stopLine(stop)) ||
          progress?.blocker ||
          progress?.next_action ||
          // A report without a next step leaves the phases to speak.
          (reported
            ? undefined
            : activity
              ? "Your assistant has started preparing the game. Its first report will appear here."
              : "Copy the starting prompt into your coding assistant. It prepares the game, extracts and translates the text and builds a patch on its own; its reports appear here.")
        }
        help="These are your assistant's saved reports and the last time it used DazedTL. Neither shows that its session is still running, and finished text doesn't mean the game has been checked."
        guide="assistant-led"
      >
        {stop && (
          <Notice tone="warning">
            <span>
              <strong>Needs you:</strong> switch the model in your coding
              assistant if you like, then copy the prompt to resume. Saved work
              is kept.
            </span>
            <Button variant="link" onClick={() => openProject("checkpoints")}>
              Go back to an earlier phase
            </Button>
          </Notice>
        )}
        {status === "blocked" && !stop && (
          <Notice tone="warning">
            <span>
              <strong>Needs you:</strong>{" "}
              {progress!.next_action ||
                "answer your assistant, then paste the prompt to resume."}
            </span>
          </Notice>
        )}
        {quiet && (
          <Notice>
            If your assistant has stopped, for example at a usage limit, paste
            the prompt into a new session; it picks up the saved work.
          </Notice>
        )}
        {!!qaQuestions && (
          <Notice tone="warning">
            <span>
              <strong>Needs you:</strong> answer text QA's questions; it applies
              its corrections once you have.
            </span>
            <Button variant="link" onClick={openQa}>
              Answer in Text QA
            </Button>
          </Notice>
        )}
        <StepProgress
          label="Assistant phases"
          steps={phaseStates(
            progress,
            !!activity,
            options.include_images || options.include_movies,
            qa,
            finalCheck,
            checksOnly,
            stop,
          )}
        />
        {!!(
          state.coverage ||
          text?.translated ||
          text?.reviewed ||
          images?.translated ||
          movies?.translated
        ) && (
          <p className="translation-metrics">
            {state.coverage && <CoverageNote coverage={state.coverage} />}
            {!!text?.translated && (
              <span>
                <strong>{text.translated.toLocaleString()}</strong>
                {total == null
                  ? " lines translated"
                  : ` of ${total.toLocaleString()} lines translated`}
                {text.total === null && (
                  <span className="muted"> (count not final)</span>
                )}
              </span>
            )}
            {!!text?.reviewed && (
              <span>
                <strong>{text.reviewed.toLocaleString()}</strong> checked
                against the {languages.source}
              </span>
            )}
            {options.include_images && !!images?.translated && (
              <span>
                <strong>{images.translated.toLocaleString()}</strong>
                {images.total === null
                  ? " images translated"
                  : ` of ${images.total.toLocaleString()} images translated`}
              </span>
            )}
            {options.include_movies && !!movies?.translated && (
              <span>
                <strong>{movies.translated.toLocaleString()}</strong>
                {movies.total === null
                  ? " movies subtitled"
                  : ` of ${movies.total.toLocaleString()} movies subtitled`}
              </span>
            )}
          </p>
        )}
        {problem && (
          <GameProblem projectId={state.projectId} problem={problem} />
        )}
        {(patch || feedback) && (
          <ActionList>
            {patch && (
              <ReleaseArtifactRow
                title="Patch ZIP"
                artifact={patch}
                // A patch that can't be compared keeps the row's own note.
                outdatedNote={
                  patch.current === false
                    ? patchWaiting(state) || "Build it again on Release."
                    : undefined
                }
                open={
                  <OpenReleaseFolder
                    artifact={patch}
                    action={action}
                    feedbackKey="patch-open"
                  />
                }
              />
            )}
            {feedback}
          </ActionList>
        )}
        {operation && <JobStatus job={operation} />}
      </AssistantTask>
      {declined && (
        <DeclinedLines
          run={declined}
          finishing={finishingRun(attempt, declined)}
          estimate={declinedEstimate(attempt, declined)}
          state={state}
          action={action}
        />
      )}
      {(options.mode !== "agent" || run) && (
        <ApiRun
          run={run}
          redo={redo}
          state={state}
          options={options}
          action={action}
          untold={untold}
          resume={resume}
        />
      )}
      <div className="lens-project-links">
        {state.statusText && (
          <Button variant="link" onClick={() => setReport(true)}>
            Assistant&apos;s report
          </Button>
        )}
        <Button variant="link" onClick={() => openProject("runs")}>
          Runs
        </Button>
        <Button variant="link" onClick={() => openProject("checkpoints")}>
          Checkpoints
        </Button>
        <StartOver
          state={state}
          activity={activity}
          available={!!(reported || state.assistantSeenAt || attempt.length)}
        />
      </div>
      {report && (
        <Modal
          label="Assistant's report"
          size="lg"
          onDismiss={() => setReport(false)}
        >
          <DialogHeader
            title="Assistant's report"
            description="The detailed notes your assistant keeps in status.md."
            onClose={() => setReport(false)}
          />
          <DialogBody>
            <pre className="translation-report">{state.statusText}</pre>
          </DialogBody>
        </Modal>
      )}
    </>
  );
}

const reasons: Record<string, string> = {
  asset_name: "file names",
  identifier: "internal names",
  comment: "comments",
  script_code: "script code",
  not_displayed: "text not shown in the game",
  other_language: "other languages",
};

/**
 * Whether the assistant extracted all the source text DazedTL counted in
 * the game itself, and what rules set aside as never shown to players; a
 * count that is out of date claims nothing. Each fact is its own
 * item of the metrics row, so the row wraps between facts, not inside one.
 */
function CoverageNote({ coverage }: { coverage: Coverage }) {
  const { source } = useLanguages();
  if (coverage.stale)
    return (
      <span>
        The text count is out of date; your assistant counts again when it
        continues
      </span>
    );
  const pieces = (count: number) =>
    `${count.toLocaleString()} ${count === 1 ? "piece" : "pieces"}`;
  return (
    <>
      <span>
        {coverage.uncovered ? (
          <>
            <strong>{pieces(coverage.uncovered)}</strong> of the game&apos;s{" "}
            {source} text not extracted
          </>
        ) : (
          `All of the game's ${source} text is extracted`
        )}
        {coverage.source === "assistant_dump" && (
          <span className="muted">
            {" "}
            (counted from your assistant&apos;s decoded files)
          </span>
        )}
        {coverage.needs_dump.length > 0 && (
          <span className="muted">
            {" "}
            ({coverage.needs_dump.length.toLocaleString()} archives not read
            yet)
          </span>
        )}
      </span>
      {coverage.set_aside > 0 && (
        <span>
          {pieces(coverage.set_aside)} set aside{" "}
          <HelpPopover label="Text set aside">
            <SetAside rules={coverage.rules} pieces={pieces} />
          </HelpPopover>
        </span>
      )}
    </>
  );
}

/**
 * What rules set aside: DazedTL's own by reason, and each rule the
 * assistant wrote with the field it covers, since those are its decisions.
 */
function SetAside({
  rules,
  pieces,
}: {
  rules: Coverage["rules"];
  pieces: (count: number) => string;
}) {
  const builtIn = new Map<string, number>();
  for (const rule of rules.filter((item) => item.by === "tool"))
    builtIn.set(rule.reason, (builtIn.get(rule.reason) || 0) + rule.runs);
  const assistant = rules.filter((rule) => rule.by === "assistant");
  return (
    <>
      <p>
        Text players never see, set aside by rules for a kind of field across
        the game, some only in matching files or for listed words.
      </p>
      {builtIn.size > 0 && (
        <p>
          DazedTL&apos;s rules:{" "}
          {[...builtIn]
            .map(
              ([reason, runs]) =>
                `${reasons[reason] || reason} (${runs.toLocaleString()})`,
            )
            .join(", ")}
        </p>
      )}
      {assistant.length > 0 && (
        <>
          <p>Your assistant&apos;s rules:</p>
          <ul>
            {assistant.map((rule, index) => (
              <li key={index}>
                {pieces(rule.runs)} of {reasons[rule.reason] || rule.reason}:{" "}
                <code>
                  {rule.kind} {rule.field}
                </code>
                {rule.file && (
                  <>
                    {" "}
                    in <code>{rule.file}</code>
                  </>
                )}
                {rule.values !== undefined &&
                  `, ${rule.values.toLocaleString()} listed ${rule.values === 1 ? "word" : "words"}`}
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}

/** How a saved API run reads in the shared status words. */
const runStates: Record<string, DisplayState> = {
  ready: "not_started",
  running: "working",
  waiting: "waiting",
  // A paused run waits to be resumed; its message says it was paused. A
  // canceled one, as a failed one, waits for nothing: the rest needs a new
  // estimate, so it reads blocked.
  stopped: "waiting",
  complete: "done",
};

/**
 * The latest API run the app holds, with its spending: the assistant's, or a
 * Manual project's own.
 */
export function ApiRun({
  run,
  redo,
  state,
  options,
  action,
  untold = false,
  resume = null,
  reestimate = true,
  waiting = "Your assistant's estimate appears here, and nothing is sent until you approve it.",
}: {
  run: TranslationJob | undefined;
  /** The preparation estimating an outdated run again, if one started. */
  redo: TranslationJob | undefined;
  state: TranslationState;
  options: TranslationOptions;
  action: ReturnType<typeof useAction>;
  untold?: boolean;
  resume?: ReactNode;
  /** Whether an outdated estimate gets its own Estimate again here; Manual's
   * footer one estimates the loaded file again instead. */
  reestimate?: boolean;
  /** What the panel says before there is an estimate. */
  waiting?: string;
}) {
  if (!run)
    return (
      <StatusPanel title="API run" state="not_started" description={waiting} />
    );
  const mode = run.mode === "live" ? "live" : "batch";
  const charged = run.usage.openrouter_cost;
  const quote = awaitingQuote(run);
  const outdated = estimateOutdated(run);
  // Approve waits while the assistant may still change the text.
  const preparing = !!quote && !outdated && !!run.preparing;
  const reminder = ["running", "waiting"].includes(run.status)
    ? "tell your assistant you approved this run here, so it waits for the results and carries on."
    : run.status === "complete"
      ? "tell your assistant this run has finished, so it carries on."
      : "tell your assistant you approved this run here, so it checks the run and carries on.";
  // The strip in the panel's header holds the run's status and actions;
  // the estimate it approves shows below it.
  const strip = assistantStrip(run, state, true);
  return (
    <StatusPanel
      title="API run"
      state={
        outdated
          ? "outdated"
          : preparing
            ? "waiting"
            : quote
              ? "needs_review"
              : runStates[run.status] || "blocked"
      }
      progress={modeLabels[mode]}
      strip={
        strip && (
          <RunStrip projectId={state.projectId} strip={strip} costInView />
        )
      }
      description={
        outdated
          ? outdatedNote(run)
          : preparing
            ? "Your assistant is still preparing the text, so this estimate may change."
            : quote
              ? "Nothing is sent until you approve this estimate."
              : run.message
      }
    >
      <div className="status-panel-body">
        {outdated && run.finishes ? (
          <Notice tone="warning">
            <span>
              <strong>Needs you:</strong> estimate the declined lines again.
            </span>
          </Notice>
        ) : outdated ? (
          reestimate && (
            <ActionControl
              variant="primary"
              label="Estimate again"
              disabled={action.busy || state.active || options.mode === "agent"}
              disabledReason={
                options.mode === "agent"
                  ? "Choose API Batch or Live API in Options first."
                  : state.active && !redo
                    ? "Wait for the current work to finish."
                    : ""
              }
              pending={action.busy && action.key === "reestimate"}
              pendingText="Estimating…"
              error={action.key === "reestimate" ? action.error : ""}
              feedbackKey="reestimate"
              job={redo}
              onClick={() =>
                void action.run(
                  async () => {
                    await flushDrafts();
                    await api.translation.reestimate(state.projectId, run.id);
                  },
                  "",
                  "reestimate",
                )
              }
            />
          )
        ) : quote ? (
          <EstimateCost run={run} />
        ) : (
          <>
            <p className="translation-metrics">
              <span>
                <strong>{run.accepted_units.toLocaleString()}</strong> of{" "}
                {run.units.toLocaleString()} lines saved
              </span>
              {run.quote && (
                <span>
                  Estimate{" "}
                  {priceRange(
                    money,
                    run.quote.cost,
                    run.mode === "batch"
                      ? run.quote.batch_cost_reused
                      : undefined,
                  )}
                </span>
              )}
              {charged != null ? (
                <span>Charged {money(charged)}</span>
              ) : (
                run.usage_cost != null && (
                  <span>Spent {money(run.usage_cost)}</span>
                )
              )}
            </p>
            {untold && (
              <>
                <Notice tone="warning">
                  <span>
                    <strong>Needs you:</strong> {reminder} If its session has
                    ended, paste the prompt into a new one.
                  </span>
                </Notice>
                {resume}
              </>
            )}
          </>
        )}
      </div>
    </StatusPanel>
  );
}
