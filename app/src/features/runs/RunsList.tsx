/** Checkpoints' Runs list: every paid run with what it cost and how it
 * ended, and the actions left on each. */
import { useMemo, useState } from "react";
import type { Project } from "../../api/contracts";
import { useApplication } from "../../app/ApplicationProvider";
import { Button } from "../../ui/Button";
import { Message } from "../../ui/Feedback";
import { StatusIcon } from "../../ui/StatusIcon";
import { historyDate, historyTime } from "../guided/historyView";
import { useRunControls, type RunReview } from "./RunStrip";
import { runRows, type RunRow } from "./runStrip";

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
  const rows = runRows(project, snapshot);
  if (!rows.length) return <p className="runs-foot">No paid runs yet.</p>;
  return (
    <>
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
