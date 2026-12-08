/** Which version of the game this is: Guided's Set up and Assistant-led's
 * Options ask it the same way before the game's Git records it. */
import { useState } from "react";
import { api } from "../../api/client";
import type { Project, TranslationState } from "../../api/contracts";
import { useApplication } from "../../app/ApplicationProvider";
import { useAction } from "../../state/useAction";
import { ActionBar } from "../../ui/ActionBar";
import { ActionList, ActionRow } from "../../ui/ActionList";
import { Button } from "../../ui/Button";
import { DialogBody, DialogHeader } from "../../ui/Dialog";
import { Message } from "../../ui/Feedback";
import { FieldRow } from "../../ui/FieldRow";
import { JobStatus } from "../../ui/JobStatus";
import { Modal } from "../../ui/Modal";
import { Notice } from "../../ui/Notice";
import { PathInput } from "../../ui/PathInput";

/** The answer before it is recorded; `untranslated` is null until chosen. */
export type VersionAnswer = {
  version: string;
  untranslated: boolean | null;
  original: string;
};

// The label Git records for a game whose version nobody gave.
const PLACEHOLDER = "initial-unversioned";

/** What the answer still lacks, as a disabled control's reason; "" once
 * it is complete. */
export function versionMissing(answer: VersionAnswer) {
  return !answer.version.trim()
    ? "Enter the game version."
    : answer.untranslated === null
      ? "Choose whether the game already contains translations."
      : !answer.untranslated && !answer.original.trim()
        ? "Choose the matching original folder."
        : "";
}

/** The version, whether the game already holds translations, and the
 * matching original folder when it does. */
export function VersionFields({
  id,
  value,
  onChange,
  chooseOriginal,
}: {
  id: string;
  value: VersionAnswer;
  onChange: (value: VersionAnswer) => void;
  /** Opens the folder picker for the matching original. */
  chooseOriginal: () => void;
}) {
  const edit = (change: Partial<VersionAnswer>) =>
    onChange({ ...value, ...change });
  return (
    <>
      <FieldRow id={`${id}-version`} label="Game version">
        {(props) => (
          <input
            {...props}
            className="short-control"
            value={value.version}
            placeholder="e.g. 1.2.3"
            onChange={(event) => edit({ version: event.target.value })}
          />
        )}
      </FieldRow>
      <fieldset className="version-baseline-choice">
        <legend>Translation state</legend>
        <label>
          <input
            type="radio"
            name={`${id}-baseline`}
            checked={value.untranslated === true}
            onChange={() => edit({ untranslated: true })}
          />
          This game is untranslated
        </label>
        <label>
          <input
            type="radio"
            name={`${id}-baseline`}
            checked={value.untranslated === false}
            onChange={() => edit({ untranslated: false })}
          />
          This game already contains translations
        </label>
      </fieldset>
      {value.untranslated === false && (
        <FieldRow
          id={`${id}-original`}
          label="Matching original folder"
          help="Choose the untranslated original this translated game was made from."
        >
          {(props) => (
            <div className="version-folder-field">
              <PathInput
                {...props}
                value={value.original}
                placeholder="Select matching original game folder"
                onChange={(event) => edit({ original: event.target.value })}
              />
              <Button onClick={chooseOriginal}>Browse…</Button>
            </div>
          )}
        </FieldRow>
      )}
    </>
  );
}

/**
 * Assistant-led's Game version: required before the assistant starts,
 * saved at once, and recorded by the assistant's Git setup. Once recorded,
 * its label is corrected through operation relabel_version.
 */
export function GameVersionRow({
  project,
  state,
  disabled,
}: {
  project: Project;
  state: TranslationState;
  disabled: boolean;
}) {
  const [open, setOpen] = useState(false);
  const recorded = state.git?.configured
    ? state.git.original_version || PLACEHOLDER
    : null;
  const given = state.gameVersion;
  const placeholder = recorded === PLACEHOLDER;
  // A correction runs as an operation: it shows here while it works, and
  // stays if it fails until one succeeds.
  const correction = state.jobs.find((job) => job.action === "relabel_version");
  const description = recorded
    ? placeholder
      ? `Not given - recorded as ${PLACEHOLDER}`
      : `${recorded} · Recorded`
    : given
      ? `${given.version} · ${given.untranslated ? "Untranslated" : "Already contains translations"}`
      : "Required before your assistant starts. Later game updates are merged against it.";
  // A distinct name, since Languages' row has a "Change…" button too.
  const verb = recorded
    ? placeholder
      ? "Enter"
      : "Correct"
    : given
      ? "Change"
      : "Set";
  return (
    <>
      <ActionList>
        <ActionRow title="Game version" description={description}>
          <Button
            variant={
              placeholder || (!recorded && !given) ? "primary" : "default"
            }
            disabled={disabled}
            aria-label={`${verb} game version`}
            onClick={() => setOpen(true)}
          >
            {verb === "Set"
              ? "Set version…"
              : verb === "Enter"
                ? "Enter version…"
                : `${verb}…`}
          </Button>
        </ActionRow>
      </ActionList>
      {correction && correction.status !== "complete" && (
        <JobStatus job={correction} />
      )}
      {placeholder && (
        <Notice tone="warning">
          <span>
            Enter the game's real version before you publish, so players and
            later updates know which release this patch is for.
          </span>
        </Notice>
      )}
      {open &&
        (recorded ? (
          <CorrectDialog
            projectId={project.id}
            current={placeholder ? "" : recorded}
            close={() => setOpen(false)}
          />
        ) : (
          <SetDialog
            projectId={project.id}
            given={given}
            close={() => setOpen(false)}
          />
        ))}
    </>
  );
}

function SetDialog({
  projectId,
  given,
  close,
}: {
  projectId: string;
  given: TranslationState["gameVersion"];
  close: () => void;
}) {
  const application = useApplication();
  const action = useAction({ observer: application });
  const [answer, setAnswer] = useState<VersionAnswer>(
    given ?? { version: "", untranslated: null, original: "" },
  );
  const missing = versionMissing(answer);
  return (
    <Modal
      label="Set game version"
      size="sm"
      dismissible={!action.busy}
      onDismiss={close}
    >
      <DialogHeader title="Set this game's version" />
      <DialogBody>
        <p>
          Use the version the store page or title screen shows. Your assistant
          records the untranslated game under it, so a later release can be
          merged into your translation.
        </p>
        <fieldset disabled={action.busy}>
          <VersionFields
            id="game-version"
            value={answer}
            onChange={(value) => {
              action.clear();
              setAnswer(value);
            }}
            chooseOriginal={() =>
              void action.run(async () => {
                const folder = await window.dazedtl.chooseFolder();
                if (folder)
                  setAnswer((current) => ({ ...current, original: folder }));
              })
            }
          />
        </fieldset>
      </DialogBody>
      <ActionBar
        feedback={
          action.error ? (
            <Message message={action.error} />
          ) : (
            missing && (
              <div className="feedback" role="status">
                {missing}
              </div>
            )
          )
        }
      >
        <Button data-autofocus disabled={action.busy} onClick={close}>
          Cancel
        </Button>
        <Button
          variant="primary"
          pending={action.busy}
          disabled={!!missing}
          onClick={() =>
            void action.run(async () => {
              await api.translation.gameVersion(
                projectId,
                answer.version.trim(),
                answer.untranslated === true,
                answer.untranslated ? "" : answer.original.trim(),
              );
              close();
            })
          }
        >
          Save version
        </Button>
      </ActionBar>
    </Modal>
  );
}

function CorrectDialog({
  projectId,
  current,
  close,
}: {
  projectId: string;
  current: string;
  close: () => void;
}) {
  const application = useApplication();
  const action = useAction({ observer: application });
  const [version, setVersion] = useState(current);
  const label = version.trim();
  return (
    <Modal
      label="Correct game version"
      size="sm"
      dismissible={!action.busy}
      onDismiss={close}
    >
      <DialogHeader title="Correct this game's version" />
      <DialogBody>
        <p>
          DazedTL rewords the commits that carry the old label and keeps every
          checkpoint. Branches you already published need a force-push
          afterwards.
        </p>
        <fieldset disabled={action.busy}>
          <FieldRow id="game-version-correct" label="Game version">
            {(props) => (
              <input
                {...props}
                className="short-control"
                value={version}
                placeholder="e.g. 1.2.3"
                onChange={(event) => {
                  action.clear();
                  setVersion(event.target.value);
                }}
              />
            )}
          </FieldRow>
        </fieldset>
      </DialogBody>
      <ActionBar feedback={<Message message={action.error} />}>
        <Button data-autofocus disabled={action.busy} onClick={close}>
          Cancel
        </Button>
        <Button
          variant="primary"
          pending={action.busy}
          disabled={!label || label === current || label === PLACEHOLDER}
          onClick={() =>
            void action.run(async () => {
              await api.translation.operation(projectId, "relabel_version", {
                version: label,
              });
              close();
            })
          }
        >
          Save version
        </Button>
      </ActionBar>
    </Modal>
  );
}
