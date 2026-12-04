/** Translate's phased runs, and the event text sources Context chooses for them. */
import type { ReactNode } from "react";
import { api } from "../../../../api/client";
import { Button } from "../../../../ui/Button";
import { ExpandableText } from "../../../../ui/ExpandableText";
import { StatusIcon } from "../../../../ui/StatusIcon";
import { TranslateWorkspace } from "../../TranslateWorkspace";
import { RunStrip } from "../../../runs/RunStrip";
import { guidedStrip } from "../../../runs/runsView";
import { speakerNotice } from "../../contextView";
import { nothingToTranslate } from "../../eventTextSelection";
import { historyWhen } from "../../historyView";
import {
  activeRun,
  completeForSelection,
  estimateEmpty,
  phaseRun,
  reloadBeforeApply,
  reloadFirst,
  savedTranslations,
  translationStopLabel,
  unconfirmedSubmission,
  unsettledBatches,
} from "../../translationView";
import { actionKey, runNotices } from "../model";
import type { GuidedWorkspace } from "../useGuidedWorkspace";
import type { TaskView } from "./view";

export function phaseView(w: GuidedWorkspace): TaskView {
  const {
    advance,
    project,
    state,
    settings,
    action,
    values,
    setPanel,
    setSubmission,
    setResume,
    setComparisonReview,
    setComparisonsAccepted,
    openProject,
    setRunHistory,
    inspectionTarget,
    baseline,
    changed,
    enabledCodes,
    advancedReady,
    mode,
    phase,
    phaseFiles,
    currentEstimate,
    activeOperation,
    edit,
    translationFlow,
    disabled,
    stepTask,
    translateSelected,
    task,
    resyncPending,
    inspect,
  } = w;
  let content: ReactNode, actionContext: ReactNode;
  const selectedNames = phaseFiles.map((file) => file.name);
  const latest = phaseRun(state.runs, phase, selectedNames);
  const saved =
    state.phaseRuns[phase]?.id === latest?.id ? state.phaseRuns[phase] : latest;
  const current =
    saved && !state.sourceStatus.retired?.includes(saved.id)
      ? {
          ...saved,
          scopeComplete: completeForSelection(saved, selectedNames),
        }
      : undefined;
  const quote = currentEstimate(phase);
  const localEstimate = state.estimates[phase]?.job;
  const pendingBatches = unsettledBatches(state.runs, selectedNames);
  const locked =
    activeRun(current) ||
    activeRun(localEstimate) ||
    translationFlow.active ||
    !!pendingBatches.length;
  // A file a Live run is still translating has only partial output to apply,
  // and one no run of this task translated has nothing of its to apply.
  const {
    outputs: translatedOutputs,
    applied: appliedOutputs,
    counting: countingOutputs,
  } = savedTranslations(state, phase);
  // Saved files whose lines are still counted may be translated, so Apply's
  // amount waits for the count.
  const applyCounting = selectedNames.some((name) =>
    countingOutputs.includes(name),
  );
  const applyFiles = selectedNames.filter(
    (name) =>
      translatedOutputs.includes(name) &&
      !(
        activeRun(current) &&
        current?.mode !== "batch" &&
        current?.files?.includes(name)
      ),
  );
  // Apply rewrites every saved file, but only those not yet read as Applied
  // change the game, so they are what its count and reason name.
  const unappliedFiles = applyFiles.filter(
    (name) => !appliedOutputs.includes(name),
  );
  const noRemainingWork = estimateEmpty(quote);
  // Other event text whose chosen sources leave nothing has no run to start.
  const nothingLeft =
    phase === "advanced" &&
    nothingToTranslate(state.eventText, values.engine_options);
  // The run strip beside the task's title shows the latest attempt, or an
  // unconfirmed Batch first, which warns before anything is sent again.
  const unconfirmed = pendingBatches.find(unconfirmedSubmission);
  // A newer run's outcome is not this Batch's, so name when it started.
  const earlier =
    unconfirmed &&
    unconfirmed.id !== current?.id &&
    state.runs.some(
      (run) =>
        run.logicalPhase === phase &&
        run.mode !== "estimate" &&
        !run.temporary &&
        (run.created || "") > (unconfirmed.created || ""),
    );
  const when = earlier ? historyWhen(unconfirmed.created) : "";
  const shownStrip = guidedStrip(unconfirmed || current, w.running);
  const strip = shownStrip && {
    ...shownStrip,
    detail: when
      ? `This Batch started ${when}. ${shownStrip.detail}`
      : shownStrip.detail,
  };
  // What the strip says of the latest attempt is said nowhere else.
  const stripShowsCurrent = !!strip && strip.run === current?.id;

  const prerequisites =
    resyncPending ||
    !baseline ||
    !!changed.length ||
    !state.provider.model ||
    !phaseFiles.length ||
    (phase === "advanced" && !advancedReady) ||
    (phase === "variables" && state.comparisons.status !== "ready");
  const estimating = translationFlow.active;
  // The open dialog owns its result or approval; only its work is pending here.
  const preparing =
    translationFlow.pending ||
    (action.busy && action.key === actionKey("start", { mode, phase }));
  const stopLabel =
    estimating || current?.mode === "batch"
      ? null
      : translationStopLabel(current);
  // A Live run saves results until it ends; a new run would copy its partial
  // working files and drop the rest. Stop it or wait instead.
  const liveRunning = activeRun(current) && current?.mode !== "batch";
  content = (
    <TranslateWorkspace
      key={phase}
      state={state}
      phase={phase}
      values={values}
      mode={mode}
      run={current}
      estimate={localEstimate}
      currentEstimate={!!quote}
      disabled={disabled || resyncPending}
      locked={translationFlow.active}
      change={edit}
      settings={settings}
      options={() => setPanel("translation-context")}
      history={() => setRunHistory(phase)}
      inspect={inspect}
      inspectedFile={inspectionTarget?.file}
      fileActions={task(
        "refresh_sources",
        "Reload from game…",
        {},
        !selectedNames.length || !!activeOperation,
        "default",
        selectedNames,
      )}
    >
      {!baseline && (
        <p className="translation-error">
          Preserve the original and save its version baseline before
          translating.
        </p>
      )}
      {!state.provider.enabled && (
        <p className="muted">
          Provider execution is disabled for this launch. Local estimates are
          available.
        </p>
      )}
      {phase === "advanced" && (
        <>
          <p>
            {nothingLeft
              ? "Event text sources found no other event text to translate."
              : !enabledCodes.length
                ? "No source chosen yet."
                : `${enabledCodes.length} ${enabledCodes.length === 1 ? "source" : "sources"} enabled${advancedReady ? "" : " · Source choices need fixes"}`}
          </p>
          <Button
            variant="link"
            disabled={disabled || locked}
            onClick={() =>
              stepTask(enabledCodes.length || nothingLeft ? "sources" : "audit")
            }
          >
            {enabledCodes.length || nothingLeft
              ? "Edit source choices"
              : "Choose sources"}
          </Button>
        </>
      )}
      {phase === "variables" && (
        <>
          <p>{state.comparisons.message}</p>
          {state.comparisons.status === "recovery_needed" ? (
            <Button onClick={() => openProject("checkpoints")}>
              Open Checkpoints
            </Button>
          ) : (
            state.comparisons.matches > 0 && (
              <Button
                disabled={disabled || locked}
                onClick={() => {
                  setComparisonsAccepted(false);
                  setComparisonReview(true);
                }}
              >
                Review matching comparisons
              </Button>
            )
          )}
        </>
      )}
    </TranslateWorkspace>
  );
  // Why Apply is unavailable, shown beside it.
  const applyBlocked =
    !baseline ||
    !!state.collectionError ||
    (w.archiveRead && "Convert Ace data in Set up first.") ||
    reloadBeforeApply(applyFiles, changed) ||
    (applyCounting && "Counting lines…") ||
    // The files' rows read Applied, so Apply has nothing to do.
    (!unappliedFiles.length && "Nothing new to apply.");
  // Only Maps & events sends the messages speakers name, and the notice
  // never holds up a run.
  const speakers = phase === "dialogue" ? speakerNotice(state) : "";
  const guidance = !selectedNames.length
    ? "Select files to translate."
    : !baseline
      ? "Set up the game before translating."
      : preparing
        ? "Estimating the cost · please wait"
        : stripShowsCurrent && (current?.approval || activeRun(current))
          ? ""
          : current?.approval
            ? "Awaiting your cost approval"
            : activeRun(current)
              ? current!.message
              : current?.temporary &&
                  ["failed", "interrupted", "stopped"].includes(current.status)
                ? current.message ||
                  "Preparation did not finish. Click Translate to try again."
                : changed.length
                  ? // A changed file keeps Translate unavailable; Apply says so
                    // beside itself when it would write one.
                    applyFiles.length && applyBlocked === reloadFirst
                    ? ""
                    : reloadFirst
                  : pendingBatches.some((run) => !unconfirmedSubmission(run))
                    ? applyFiles.length
                      ? "Earlier Batches are available in Run history. You can apply saved output."
                      : "Earlier Batches are available in Run history. Translate starts a new estimate."
                    : noRemainingWork
                      ? "Checked these files: no new API requests are needed."
                      : speakers ||
                        "Translate prepares an estimate for your approval.";
  const footerGuidance =
    (runNotices.includes(action.key) && action.notice) ||
    translationFlow.notice ||
    guidance;
  // The speaker notice links to the Context task that sets speakers up.
  const speakersShown = !!speakers && footerGuidance === speakers;
  actionContext = (
    <div className="translation-action-scope">
      {/* Apply's label counts the saved files left to apply. */}
      <strong>{selectedNames.length} selected</strong>
      {/* One line of the guidance fits beside the count; a longer one keeps an
          explicit Show more instead of being cut off at narrow widths. */}
      <small>
        <ExpandableText
          key={footerGuidance}
          text={footerGuidance}
          label="Translate guidance"
          appearance="inline"
          lines={1}
          lead={speakersShown && <StatusIcon status="warning" size={14} />}
        />
        {speakersShown && (
          <Button
            variant="link"
            disabled={action.busy}
            onClick={() => stepTask("names")}
          >
            Set up speakers
          </Button>
        )}
      </small>
    </div>
  );
  const secondary = (
    <>
      {current?.approval && !stripShowsCurrent && (
        <Button disabled={disabled} onClick={() => setSubmission(current)}>
          Review cost
        </Button>
      )}
      {stopLabel && !stripShowsCurrent && (
        <Button
          variant="quiet"
          disabled={disabled}
          pending={action.busy && action.key === "run:stop"}
          onClick={() =>
            action.run(
              () => api.stop(project.id, current!.id),
              "Stop requested. Saved work is retained.",
              "run:stop",
            )
          }
        >
          {stopLabel}
        </Button>
      )}
      {/* Apply publishes each file's newest copy, the copy its row reads,
          which holds every task's saved text; Run history reapplies one
          run's own files. */}
      {(!!applyFiles.length || applyCounting) &&
        task(
          "export_selected",
          applyCounting || !unappliedFiles.length
            ? "Apply"
            : `Apply (${unappliedFiles.length})`,
          {},
          applyBlocked,
          "default",
          applyFiles,
        )}
    </>
  );
  return {
    content,
    secondary,
    action: !nothingLeft && (
      <Button
        variant="primary"
        pending={preparing}
        disabled={
          disabled || prerequisites || liveRunning || !state.provider.ready
        }
        onClick={translateSelected}
      >
        Translate
      </Button>
    ),
    next: advance(undefined, undefined, nothingLeft ? "primary" : "quiet"),
    actionContext,
    heading: {
      ...(phase === "advanced"
        ? {
            title: "Translate event codes",
            description:
              "Translate the enabled sources in the selected event files.",
          }
        : phase === "variables"
          ? {
              title: "Update comparisons",
              description:
                "Update variable comparisons from the audited assignments.",
            }
          : {}),
      status: strip && (
        <RunStrip
          projectId={project.id}
          strip={strip}
          review={(kind, id) => {
            const run = state.runs.find((item) => item.id === id);
            if (!run) return;
            if (kind === "review-cost") setSubmission(run);
            if (kind === "review-resume") setResume(run);
          }}
        />
      ),
    },
  };
}
