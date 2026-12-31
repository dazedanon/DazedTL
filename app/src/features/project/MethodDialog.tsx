import { useState } from "react";
import type { Project, TranslationMethod } from "../../api/contracts";
import { ActionBar } from "../../ui/ActionBar";
import { Button } from "../../ui/Button";
import { DialogBody, DialogHeader } from "../../ui/Dialog";
import { projectEngine } from "../../ui/displayText";
import { Feedback } from "../../ui/Feedback";
import { Modal } from "../../ui/Modal";
import { OptionCards } from "../../ui/OptionCards";
import { PathText } from "../../ui/PathText";

export const methodLabels: Record<TranslationMethod, string> = {
  guided: "Guided steps",
  len: "Assistant-led",
  manual: "Manual",
};
export const guidedEngines = ["MVMZ", "ACE"];
const methods: TranslationMethod[] = ["guided", "len", "manual"];

/**
 * Chooses how a game is translated. A new game asks once; the Project page
 * can switch later, and the other method's saved work stays for a switch back.
 * A game whose files are being unpacked as it opens has no engine to choose
 * by yet, so the choice waits for it (packed_game.py), and an unpacking that
 * failed says why.
 */
export function MethodDialog({
  project,
  busy,
  choose,
  close,
}: {
  project: Project;
  busy: boolean;
  choose: (method: TranslationMethod) => void;
  close: () => void;
}) {
  const record = project.originals;
  const preparing = !!record?.running && record.packed;
  const guidedSupported = guidedEngines.includes(project.engine);
  const recommended: TranslationMethod = guidedSupported ? "guided" : "len";
  const current = project.method;
  // Changing starts on the first other method the game can use; a first
  // choice on the recommended one.
  const initial = () =>
    current
      ? methods.find(
          (other) =>
            other !== current && (other !== "guided" || guidedSupported),
        )!
      : recommended;
  const [method, setMethod] = useState<TranslationMethod>(initial);
  // A game unpacked as it opens is recognized only then, so the choice
  // starts again by its engine, keeping the dialog and its focus.
  const [engine, setEngine] = useState(project.engine);
  if (engine !== project.engine) {
    setEngine(project.engine);
    setMethod(initial());
  }
  // The current method is marked and can't be chosen again; nothing is
  // recommended before the engine is known.
  const badge = (value: TranslationMethod) =>
    value === current
      ? "Current"
      : value === recommended && !preparing
        ? "Recommended"
        : undefined;
  // Until then Guided reads as it will for an RPG Maker game, so the cards
  // keep their size.
  const guidedOffered = guidedSupported || preparing;
  return (
    <Modal
      label="Choose a translation method"
      size="md"
      dismissible={!busy}
      onDismiss={close}
    >
      <DialogHeader
        title={`Translate ${project.name}`}
        description={
          <span className="path-line">
            {/* The footer says what is being prepared. */}
            {!preparing && <span>{projectEngine(project)} ·</span>}
            <PathText path={project.source} />
          </span>
        }
      />
      <DialogBody>
        <OptionCards
          label="Translation method"
          value={preparing ? null : method}
          autoFocus
          disabled={busy || preparing}
          onChange={setMethod}
          options={[
            {
              value: "guided",
              title: methodLabels.guided,
              badge: badge("guided"),
              disabled: !guidedSupported || current === "guided",
              description: guidedOffered
                ? "Prepare, translate, apply and release in stages, with an estimate before any paid work."
                : "Available for RPG Maker MV, MZ and Ace games.",
            },
            {
              value: "len",
              title: methodLabels.len,
              badge: badge("len"),
              disabled: current === "len",
              description:
                "Your coding assistant translates through the app from one starting prompt, using Len's game-translation skills. Any engine.",
            },
            {
              value: "manual",
              title: methodLabels.manual,
              badge: badge("manual"),
              disabled: current === "manual",
              description:
                "Your own tools extract the text into a file and write it back; DazedTL translates the file with your API key. Any engine.",
            },
          ]}
        />
      </DialogBody>
      <ActionBar
        feedback={
          preparing ? (
            <Feedback loading loadingText={record.message} />
          ) : record?.packed && record.error ? (
            <Feedback error={record.error} />
          ) : (
            <span className="method-note">
              {current
                ? `Your ${methodLabels[current]} work stays and returns if you switch back.`
                : "You can change this later on the Project page."}
            </span>
          )
        }
      >
        <Button disabled={busy} onClick={close}>
          Cancel
        </Button>
        <Button
          variant="primary"
          pending={busy || preparing}
          onClick={() => choose(method)}
        >
          {preparing
            ? "Start"
            : current
              ? `Switch to ${methodLabels[method]}`
              : `Start with ${methodLabels[method]}`}
        </Button>
      </ActionBar>
    </Modal>
  );
}
