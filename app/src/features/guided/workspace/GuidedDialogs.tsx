import { api } from "../../../api/client";
import { ActionBar } from "../../../ui/ActionBar";
import { Button } from "../../../ui/Button";
import { Message } from "../../../ui/Feedback";
import { DialogBody, DialogHeader } from "../../../ui/Dialog";
import { Modal } from "../../../ui/Modal";
import { EventTextPicker } from "../EventTextPicker";
import { TranslationFlowDialog } from "../TranslationFlowDialog";
import { TranslationReview } from "../TranslationReview";
import { runsListShows } from "../../runs/runsView";
import { fileCount } from "./model";
import type { GuidedWorkspace } from "./useGuidedWorkspace";

/** Comparison review, approvals and resume. */
export function GuidedDialogs({ w }: { w: GuidedWorkspace }) {
  const {
    project,
    state,
    application,
    action,
    submission,
    setSubmission,
    resume,
    setResume,
    comparisonReview,
    setComparisonReview,
    comparisonsAccepted,
    setComparisonsAccepted,
    save,
    translationFlow,
    disabled,
    saveSourcePicker,
    openProject,
  } = w;

  return (
    <>
      {state.eventText.picker && (
        <EventTextPicker
          key={state.eventText.picker.key}
          projectId={project.id}
          state={state.eventText}
          initial={state.eventText.picker}
          save={saveSourcePicker}
          refresh={application.refresh}
        />
      )}
      {comparisonReview && (
        <Modal
          label="Review comparison coverage"
          size="md"
          className="guided-sheet"
          dismissible={!action.busy}
          onDismiss={() => setComparisonReview(false)}
        >
          <DialogHeader title="Review matching comparisons" />
          <DialogBody>
            <p>
              Mappings are keyed by literal text, not variable ID. The engine
              updates every matching quoted literal in these selected code-111
              expressions. A saved mapping does not prove a logic string is safe
              to translate.
            </p>
            <p>
              {state.comparisons.matches} matched ·{" "}
              {state.comparisons.unmatched} unmatched literals will remain
              unchanged.
            </p>
            {state.comparisons.rows.map((row, index) => (
              <section className="event-text-source" key={index}>
                <strong>
                  {row.file} · {row.location}
                </strong>
                <p>
                  Variable IDs:{" "}
                  {row.variables.join(", ") ||
                    "Dynamic or unresolved - inspect the full expression"}
                </p>
                <p>
                  {row.literal} → {row.translation}
                </p>
              </section>
            ))}
            <label className="toggle">
              <input
                type="checkbox"
                checked={comparisonsAccepted}
                onChange={(event) =>
                  setComparisonsAccepted(event.target.checked)
                }
              />
              I checked every matched use, including internal references and
              logic, and accept these literal-based updates.
            </label>
          </DialogBody>
          <ActionBar feedback={<Message message={action.error} />}>
            <Button
              disabled={action.busy}
              onClick={() => setComparisonReview(false)}
            >
              Cancel
            </Button>
            <Button
              variant="primary"
              disabled={!comparisonsAccepted || !state.comparisons.matches}
              pending={action.busy}
              onClick={() =>
                action.run(
                  async () => {
                    await save();
                    await api.guided.comparisonsReview(
                      project.id,
                      state.comparisons.fingerprint,
                      true,
                    );
                    setComparisonReview(false);
                  },
                  "Comparison coverage reviewed.",
                  "event-text:comparisons",
                )
              }
            >
              Confirm comparison coverage
            </Button>
          </ActionBar>
        </Modal>
      )}
      <TranslationFlowDialog
        projectId={project.id}
        flow={translationFlow}
        provider={state.provider}
        executionEnabled={state.provider.enabled}
        approvalCurrent={
          !translationFlow.state?.job?.approval ||
          state.runs.some(
            (run) =>
              run.approval?.token ===
              translationFlow.state?.job?.approval?.token,
          )
        }
        // The run's row in the Runs list holds its actions.
        runs={
          runsListShows(state.runs, translationFlow.state?.runId)
            ? () => {
                translationFlow.dismiss();
                openProject("runs");
              }
            : undefined
        }
      />
      {submission?.approval && (
        <TranslationReview
          projectId={project.id}
          job={submission}
          busy={action.busy}
          pendingKey={action.key}
          disabled={disabled}
          executionEnabled={state.provider.enabled}
          approvalCurrent={state.runs.some(
            (run) => run.approval?.token === submission.approval!.token,
          )}
          error={action.key.startsWith("run:answer:") ? action.error : ""}
          later={() => setSubmission(null)}
          answer={(approved) =>
            action.run(
              async () => {
                await api.answer(
                  project.id,
                  submission.approval!.token,
                  approved,
                );
                setSubmission(null);
              },
              approved ? "" : "Submission declined.",
              "run:answer:" + approved,
            )
          }
        />
      )}
      {resume && (
        <Modal
          label="Resume saved run"
          size="sm"
          dismissible={!action.busy}
          onDismiss={() => setResume(null)}
        >
          <DialogHeader
            title="Resume the saved run?"
            description={`${resume.model} · ${fileCount(resume.files?.length || 0)} · saved run settings`}
          />
          <DialogBody>
            <p>
              Resume continues with the run&apos;s saved model and settings, not
              the ones selected now. To use your current model, cancel and press
              Translate. Remaining requests may incur charges.
            </p>
          </DialogBody>
          <ActionBar
            feedback={
              <Message
                message={action.key === "run:resume" ? action.error : ""}
              />
            }
          >
            <Button disabled={action.busy} onClick={() => setResume(null)}>
              Cancel
            </Button>
            <Button
              variant="primary"
              pending={action.busy}
              onClick={() =>
                action.run(
                  async () => {
                    await api.resume(project.id, resume.id);
                    setResume(null);
                  },
                  "",
                  "run:resume",
                )
              }
            >
              Resume saved run
            </Button>
          </ActionBar>
        </Modal>
      )}
    </>
  );
}
