import { useState } from "react";
import { api } from "../../api/client";
import type { LaunchProblem } from "../../api/contracts";
import { useRead } from "../../state/useRead";
import { Button } from "../../ui/Button";
import { DialogBody, DialogHeader } from "../../ui/Dialog";
import { Modal } from "../../ui/Modal";
import { Notice } from "../../ui/Notice";

/**
 * The problem with the finished build that the assistant reported and could
 * not fix, in its own words, above the build on Assistant-led's Progress and
 * Guided's Release alike: the one thing either screen shows of the launch
 * check (translation/launch_gate `report`). It blocks nothing, and it goes
 * once the build's files change or the assistant takes it back. "See
 * picture" shows the finished build's window as the last look kept it.
 */
export function GameProblem({
  projectId,
  problem,
}: {
  projectId: string;
  problem: LaunchProblem;
}) {
  const [picture, setPicture] = useState(false);
  return (
    <Notice tone="warning">
      <span>
        <strong>Your assistant couldn&apos;t fix this:</strong> {problem.text}
      </span>
      {problem.picture && (
        <Button variant="link" onClick={() => setPicture(true)}>
          See picture
        </Button>
      )}
      {picture && (
        <Picture
          projectId={projectId}
          at={problem.at}
          onClose={() => setPicture(false)}
        />
      )}
    </Notice>
  );
}

function Picture({
  projectId,
  at,
  onClose,
}: {
  projectId: string;
  /** When the problem was reported, so a later report reads it anew. */
  at: string;
  onClose: () => void;
}) {
  const read = useRead(`${projectId}\nfinal\n${at}`, () =>
    api.translation.launchPicture(projectId, "final"),
  );
  return (
    <Modal label="The game's window" onDismiss={onClose} size="lg">
      <DialogHeader
        title="The game's window"
        description="As your assistant's last look at the finished build saw it."
        onClose={onClose}
      />
      <DialogBody className="game-problem-picture">
        {read.value ? (
          <img
            src={read.value.url}
            alt="The game's window when your assistant looked"
          />
        ) : (
          <p className="muted">
            {read.error instanceof Error
              ? read.error.message
              : read.error
                ? "The picture could not be read."
                : "Loading…"}
          </p>
        )}
      </DialogBody>
    </Modal>
  );
}
