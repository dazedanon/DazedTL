/**
 * Assistant-led text QA: the starting prompt runs it, and this tab shows
 * where it stands, the questions only the user can answer and what it
 * corrected, with Undo.
 */

import type { ReactNode } from "react";
import type { PlaytestState, QaOutside, QaState } from "../../api/contracts";
import type { useAction } from "../../state/useAction";
import type { OperationEnd } from "../guided/qaSteps";
import {
  runQaStep,
  type QaStepDetails,
  type QaStepName,
} from "../guided/qaSteps";
import { TextQaWork } from "../guided/TextQa";
import { qaPhase } from "../guided/qaView";
import { ActionBar } from "../../ui/ActionBar";
import { ActionControl } from "../../ui/ActionControl";
import { Notice } from "../../ui/Notice";
import { PageBody } from "../../ui/PageLayout";
import { plural } from "../../ui/displayText.ts";

/**
 * The lines the assistant's run translated that the review leaves out, such
 * as text a plugin reads from files of its own, which Text QA's text-only
 * checks read instead.
 */
export function outsideNote(outside: QaOutside) {
  const names = outside.files.map((row) => row.file);
  const files = names.length
    ? ` in ${names.slice(0, 3).join(", ")}${names.length > 3 ? ` and ${plural(names.length - 3, "more file")}` : ""}`
    : "";
  const state =
    outside.open === undefined
      ? "; those checks haven't run yet"
      : outside.open
        ? `; ${plural(outside.open, "problem")} ${outside.open === 1 ? "waits" : "wait"}`
        : "; no problem waits";
  return `The review leaves out ${plural(outside.units, "line")} your assistant translated${files && `,${files}`}, which ${outside.units === 1 ? "gets" : "get"} Text QA's text-only checks instead${state}.`;
}

export function TextQaTab({
  projectId,
  qa,
  byUnits,
  outside = null,
  playtest,
  action,
  disabled,
  finished,
  copy,
}: {
  projectId: string;
  qa: QaState;
  /** QA reviews the assistant's units, whose corrections the assistant
   * writes into the game itself. */
  byUnits: boolean;
  /** The translated units the review leaves out, if any. */
  outside?: QaOutside | null;
  /** The playtest's results, which starting QA over can clear. */
  playtest: PlaytestState | null;
  action: ReturnType<typeof useAction>;
  disabled: boolean;
  finished: OperationEnd;
  /** The page's starting prompt, which runs QA. */
  copy: ReactNode;
}) {
  const phase = qaPhase(qa, true);
  const feedback = (key: string, pendingText = "Working…") => ({
    feedbackKey: key,
    pending: action.busy && action.key === key,
    pendingText,
    error: action.key === key ? action.error : "",
    notice: action.key === key ? action.notice : "",
  });
  const step = (
    key: string,
    name: QaStepName,
    details: QaStepDetails = {},
    success = "",
  ) =>
    action.run(
      () => runQaStep(projectId, name, details, finished),
      success,
      key,
    );
  return (
    <>
      <PageBody>
        {outside && <Notice>{outsideNote(outside)}</Notice>}
        {byUnits && (
          <Notice>
            A correction, undo or apply again here reaches the game once your
            assistant writes its translation in again.
          </Notice>
        )}
        <TextQaWork
          projectId={projectId}
          qa={qa}
          playtest={playtest}
          // The starting prompt hands QA to the assistant.
          waiting
          assistantLed
          disabled={disabled}
          feedback={feedback}
          applyFailed=""
          run={step}
          rerun="Copy the prompt to resume, and your assistant runs QA again."
        />
      </PageBody>
      <ActionBar feedback={null}>
        {phase === "ready" && (
          <ActionControl
            label="Apply corrections"
            disabled={disabled}
            {...feedback("qa-apply", "Applying…")}
            onClick={() =>
              step("qa-apply", "apply", {}, "Corrections applied.")
            }
          />
        )}
        {copy}
      </ActionBar>
    </>
  );
}
