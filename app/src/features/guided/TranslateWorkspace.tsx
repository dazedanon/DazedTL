import { useCallback, useMemo, type ReactNode } from "react";
import { TextAlignStart } from "lucide-react";
import type {
  GuidedOptions,
  GuidedState,
  Job,
  Phase,
} from "../../api/contracts";
import { useLanguages } from "../../app/LanguagesProvider";
import { Button } from "../../ui/Button";
import { FileSelection, type FileColumn } from "./FileSelection";
import {
  activeRun,
  countedPhase,
  fileWork,
  translationFileRow,
} from "./translationView";
import { retainOtherScope, stateRank } from "./selection";
import { StatusMark } from "../../ui/StatusMark";
import { SegmentedControl } from "../../ui/SegmentedControl";
import { ModelMenu } from "../settings/ModelMenu";
import type { SettingsSection } from "../settings/Settings";

/** Reads each file's value the first time it is asked for, then reuses it. */
function readOnce<T>(read: (name: string) => T) {
  const cache = new Map<string, T>();
  return (name: string) => {
    if (!cache.has(name)) cache.set(name, read(name));
    return cache.get(name)!;
  };
}

export function TranslateWorkspace({
  state,
  phase,
  values,
  mode,
  run,
  disabled,
  locked,
  change,
  settings,
  options,
  runs,
  openLines,
  fileActions,
  children,
}: {
  state: GuidedState;
  phase: Phase;
  values: GuidedOptions;
  /** The method shown and run, which reads Batch as Live while the
   * connection cannot run it. */
  mode: GuidedOptions["mode"];
  run?: Job;
  disabled: boolean;
  locked: boolean;
  change: <K extends keyof GuidedOptions>(
    key: K,
    value: GuidedOptions[K],
  ) => void;
  settings: (section?: SettingsSection) => void;
  options: () => void;
  /** Opens the Runs list on the Project page. */
  runs: () => void;
  /** Opens a file in Lines, to look over its lines. */
  openLines: (file: string) => void;
  fileActions?: ReactNode;
  children?: ReactNode;
}) {
  const languages = useLanguages();
  const unavailable = state.provider.batchUnavailable;
  // Why Batch waits while whether the connection runs it isn't read yet,
  // where Live goes ahead; Batch stays choosable meanwhile.
  const reason = unavailable || state.provider.batchUnread;
  const rows = useMemo(
    () =>
      state.files.filter(
        (row) => row.group === (phase === "database" ? "database" : "dialogue"),
      ),
    [state.files, phase],
  );
  const selected = new Set(values.selected);
  const scoped = rows.filter((row) => selected.has(row.name));
  // The runs each row shows, read once per row.
  const works = useMemo(
    () =>
      new Map(
        rows.map((row) => [
          row.name,
          fileWork(state.runs, phase, row.name, state.sourceStatus.retired),
        ]),
      ),
    [rows, state.runs, phase, state.sourceStatus.retired],
  );
  const counted = countedPhase(phase);
  // Each row as the list shows it, read when a row is drawn, or for every
  // file once the list sorts or filters by what it holds.
  const shownOf = useMemo(() => {
    const changedFiles = new Set(state.sourceStatus.changed);
    return readOnce((name) =>
      translationFileRow(
        state,
        phase,
        name,
        languages.source,
        works.get(name),
        changedFiles.has(name),
      ),
    );
  }, [state, phase, languages.source, works]);
  const status = useCallback(
    (row: { name: string }) => shownOf(row.name).state,
    [shownOf],
  );
  const columns = useMemo((): FileColumn[] => {
    const metricsOf = (name: string) =>
      works.get(name)?.changed?.process?.fileMetrics?.[name];
    // Ranks the files by a value, largest first.
    const largest =
      (value: (name: string) => number | undefined) =>
      (row: { name: string }) => {
        const amount = value(row.name);
        return amount === undefined ? undefined : -amount;
      };
    return [
      {
        key: "lines",
        label: "Lines",
        className: "translation-file-lines",
        title: counted
          ? `Lines translated of the lines in each file that hold ${languages.source}`
          : "Lines saved of the lines the latest run prepared",
        orders: ["most lines first", "fewest lines first"],
        rank: largest((name) => shownOf(name).amounts.total || undefined),
        cell: (row) => {
          const shown = shownOf(row.name);
          return (
            <span
              key="lines"
              className="translation-file-lines"
              title={shown.linesTitle}
            >
              {shown.lines}
            </span>
          );
        },
      },
      {
        key: "status",
        label: "Status",
        orders: ["needs attention first", "finished first"],
        rank: (row) => stateRank(shownOf(row.name).state),
        cell: (row) => {
          const shown = shownOf(row.name);
          return (
            <span
              key="status"
              className="translation-file-status"
              title={shown.detail || undefined}
            >
              <StatusMark state={shown.state} size={14} />
            </span>
          );
        },
      },
      {
        key: "cost",
        label: "Cost",
        className: "translation-file-cost",
        orders: ["highest first", "lowest first"],
        rank: largest((name) => metricsOf(name)?.cost),
        cell: (row) => {
          const metrics = metricsOf(row.name);
          return (
            <span
              key="cost"
              className="translation-file-cost"
              title={
                metrics
                  ? "Engine-reported cost from the last run that changed this file"
                  : "Cost not recorded"
              }
            >
              {metrics ? `$${metrics.cost.toFixed(4)}` : "-"}
            </span>
          );
        },
      },
      {
        key: "time",
        label: "Time",
        className: "translation-file-time",
        title: "Engine processing time; excludes Batch provider waiting",
        orders: ["longest first", "shortest first"],
        rank: largest((name) => metricsOf(name)?.seconds),
        cell: (row) => {
          const metricRun = works.get(row.name)?.changed,
            metrics = metricsOf(row.name);
          return (
            <span
              key="time"
              className="translation-file-time"
              title={
                metrics
                  ? `${metrics.seconds.toFixed(1)} seconds of engine processing${metricRun?.mode === "batch" ? "; excludes provider waiting" : ""}`
                  : "Time not recorded"
              }
            >
              {metrics ? `${metrics.seconds.toFixed(1)}s` : "-"}
            </span>
          );
        },
      },
    ];
  }, [counted, languages.source, shownOf, works]);
  return (
    <div className="translation-workspace">
      <div className="translation-toolbar" aria-label="Translation setup">
        <SegmentedControl
          label="Translation method"
          value={mode}
          disabled={disabled || locked}
          onChange={(mode) => change("mode", mode)}
          options={[
            {
              value: "batch",
              label: "Batch",
              disabled: !!unavailable,
              title: reason || "Review Batch pricing before submitting",
            },
            { value: "translate", label: "Live" },
          ]}
        />
        {/* Why Batch is off stays when a narrow, short window hides the
            recommendation. */}
        <small
          className="translation-method-hint"
          data-reason={reason ? "" : undefined}
        >
          {reason || "Batch recommended · often 50% cheaper"}
        </small>
        {/* The model follows the method controls, so the note that a model
            was saved grows into free space instead of moving them. */}
        <span className="translation-model">
          <span className="muted">Model</span>
          <ModelMenu
            model={state.provider.model}
            connection={state.provider.connection}
            disabled={locked}
            manage={() => settings("api")}
          />
        </span>
        <div className="translation-tools">
          <Button variant="quiet" onClick={runs}>
            Runs
          </Button>
          <Button variant="quiet" onClick={options}>
            Options
          </Button>
        </div>
      </div>
      <div className="translation-notices">{children}</div>
      <div className="translation-columns">
        <section
          className="translation-files"
          aria-label="Translation files"
          // A Live run records cost and time as files finish, so its
          // columns appear when it starts rather than shifting mid-run.
          data-metrics={
            (activeRun(run) && run?.mode !== "batch") ||
            rows.some(
              (row) =>
                works.get(row.name)?.changed?.process?.fileMetrics?.[row.name],
            )
          }
        >
          <FileSelection
            state={{ ...state, files: rows }}
            selected={scoped.map((row) => row.name)}
            disabled={disabled || locked}
            actions={fileActions}
            change={(names) =>
              change("selected", retainOtherScope(values.selected, rows, names))
            }
            inline={{
              after: (row) => (
                <Button
                  variant="quiet"
                  className="translation-file-lines-link"
                  aria-label={`Show ${row.name} in Lines`}
                  title="Show in Lines"
                  onClick={(event) => {
                    // The row's own click and keys choose files.
                    event.stopPropagation();
                    openLines(row.name);
                  }}
                  onKeyDown={(event) => event.stopPropagation()}
                >
                  <TextAlignStart size={15} aria-hidden="true" />
                </Button>
              ),
              status,
              columns,
            }}
          />
        </section>
      </div>
    </div>
  );
}
