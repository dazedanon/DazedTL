/** Checkpoints' Runs list: every paid run with what it cost and how it
 * ended, and the actions left on each. */
import { useMemo, useState } from "react";
import { api } from "../../api/client";
import type { Project, TranslationJob } from "../../api/contracts";
import { messageOf } from "../../api/errors";
import { useApplication } from "../../app/ApplicationProvider";
import { Button } from "../../ui/Button";
import { Message } from "../../ui/Feedback";
import { Notice } from "../../ui/Notice";
import { StatusIcon } from "../../ui/StatusIcon";
import { historyDate, historyTime } from "../guided/historyView";
import { useRunControls, type RunReview } from "./RunStrip";
import { useRead } from "../../state/useRead";
import { runRows, runsRead, type RunRow } from "./runsView";

const PAGE = 30;

function Row({
  projectId,
  row,
  review,
}: {
  projectId: string;
  row: RunRow;
  review?: RunReview;
}) {
  // Formatting a date costs more than the rest of a row, and every status
  // poll draws every row again.
  const when = useMemo(
    () =>
      row.created
        ? `${historyDate(row.created).split(" · ")[0]} ${historyTime(row.created)}`
        : "Date not recorded",
    [row.created],
  );
  const { controls, error, notice } = useRunControls({
    projectId,
    run: row.run,
    actions: row.actions,
    review,
    label: `${row.what}, ${when}`,
  });
  return (
    <div role="row">
      <span role="cell" className="muted">
        {when}
      </span>
      <span role="cell" title={`${row.what}, ${row.scope}`}>
        <strong>{row.what}</strong> <span className="muted">{row.scope}</span>
      </span>
      <span role="cell" className="muted" title={row.model}>
        {row.model}
      </span>
      <span role="cell" className="runs-cost">
        {row.cost || "-"}
      </span>
      <span
        role="cell"
        className="runs-outcome"
        title={[row.outcome, row.detail].filter(Boolean).join(". ")}
      >
        <StatusIcon status={row.status} size={14} />
        <span>{row.outcome}</span>
        {row.detail && <span className="sr-only">{row.detail}</span>}
      </span>
      <span role="cell" className="runs-actions">
        {controls}
      </span>
      {(error || notice) && (
        <span role="cell" className="runs-feedback">
          {error ? <Message message={error} /> : notice}
        </span>
      )}
    </div>
  );
}

export function RunsList({
  project,
  review,
}: {
  project: Project;
  /** Opens a Guided run's review on the Guided page. */
  review?: RunReview;
}) {
  const { snapshot } = useApplication();
  const [shown, setShown] = useState(PAGE);
  // The poll carries only the newest runs; the rest are read here.
  const read = useRead(runsRead(project, snapshot), () =>
    api.translation.runs(project.id),
  );
  // The last read stays in the list while a newer one is read.
  const [kept, setKept] = useState<{
    project: string;
    runs: TranslationJob[];
  } | null>(null);
  if (read.value && kept?.runs !== read.value)
    setKept({ project: project.id, runs: read.value });
  const rows = runRows(
    project,
    snapshot,
    read.value ?? (kept?.project === project.id ? kept.runs : []),
  );
  const failed = read.error === undefined ? "" : messageOf(read.error);
  const unread = failed && (
    <Notice tone="warning">
      <span>Older runs couldn’t be read. {failed}</span>
      <Button onClick={read.retry}>Try again</Button>
    </Notice>
  );
  if (!rows.length)
    return unread || <p className="runs-foot">No paid runs yet.</p>;
  return (
    <>
      {unread}
      <div className="runs-list" role="table" aria-label="Paid runs">
        <div className="runs-head" role="row">
          <span role="columnheader">Date</span>
          <span role="columnheader">What</span>
          <span role="columnheader">Model</span>
          <span role="columnheader" className="runs-cost">
            Cost
          </span>
          <span role="columnheader">Outcome</span>
          <span role="columnheader">
            <span className="sr-only">Actions</span>
          </span>
        </div>
        {rows.slice(0, shown).map((row) => (
          <Row key={row.run} projectId={project.id} row={row} review={review} />
        ))}
      </div>
      <p className="runs-foot">
        Paid runs only.{" "}
        {rows.length > shown && (
          <Button variant="link" onClick={() => setShown(shown + PAGE)}>
            Show {Math.min(PAGE, rows.length - shown)} more
          </Button>
        )}
      </p>
    </>
  );
}
