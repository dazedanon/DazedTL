import type { Phase, Project } from "../../../api/contracts";
import { displayText } from "../../../ui/displayText";
import type { SettingsSection } from "../../settings/Settings";

export const speakers = [
  "NAMES",
  "FIRSTLINESPEAKERS",
  "INLINE401SPEAKERS",
  "FACENAME101",
  "AUTONAMEPOPUP101",
  "SPEAKERS408",
];
export const advanced = [
  "CODE122",
  "CODE122_VAR_RANGES",
  "CODE357",
  "ENABLED_PLUGINS_357",
  "CODE355655",
  "ENABLED_PATTERNS_355655",
  "CODE657",
  "CODE356",
  "CODE108",
];
export const advancedCodes = advanced.filter(
  (key) => key.startsWith("CODE") && key !== "CODE122_VAR_RANGES",
);
export const phaseLabels: Record<Phase, string> = {
  database: "Database files",
  dialogue: "Maps & events",
  variables: "Update comparisons",
  advanced: "Other event text",
  speakers: "Optional name translation",
};
export const actionKey = (
  name: string,
  options: Record<string, unknown> = {},
) =>
  name === "start"
    ? `start:${displayText(options.mode)}:${displayText(options.phase) || "speakers"}`
    : name === "runtime_restore" || name === "runtime_undo"
      ? `${name}:${displayText(options.publication)}`
      : name === "export_selected" && options.run_id
        ? `export_selected:${displayText(options.run_id)}`
        : name;
/** Footer notices about an earlier run, which a new translation retires. */
export const runNotices = ["run:finished", "run:stop", "run:answer:false"];
export const jobTime = (job: { updated?: string; created?: string }) =>
  Date.parse(job.updated || job.created || "") || 0;
export const fileCount = (count: number) =>
  `${count} ${count === 1 ? "file" : "files"}`;
/** Whether any run or operation started after `job` ended, such as an
 * estimate or an Apply after a reload, so `job`'s result is no longer the
 * latest news. */
export const workSince = (
  job: { id: string; updated?: string; created?: string },
  jobs: readonly { id: string; created?: string }[],
) =>
  jobs.some(
    (other) =>
      other.id !== job.id &&
      (Date.parse(other.created || "") || 0) > jobTime(job),
  );
export const pathKey = (name: string) => name;
export type Panel =
  | "files"
  | "speakers"
  | "speaker-names"
  | "widths"
  | "translation-context"
  | "tools"
  | "preparation"
  | "release-assets"
  | null;
export const panelTitles: Record<Exclude<Panel, null>, string> = {
  files: "Choose files for this pass",
  speakers: "Speaker detection",
  "speaker-names": "Speaker names",
  widths: "Line widths",
  "translation-context": "Translation options",
  tools: "Playtest tools",
  preparation: "Preparation tools",
  "release-assets": "Additional runtime assets",
};
/** A review the Project page asks the Translation workspace to open. */
export type GuidedIntent =
  | { kind: "reapply"; runId: string }
  | { kind: "resume"; runId: string }
  // A run strip or the Runs list opens a run's cost approval.
  | { kind: "review"; runId: string }
  // History restores a text batch, such as QA's corrections, through its review.
  | { kind: "restore"; publication: string }
  // A finished game update opens its task with the files it changed selected,
  // leaving the other group's selection as it was.
  | { kind: "select"; group: "database" | "dialogue"; files: string[] };
/** Project tools live on the Project page; tasks link to their tab. */
export type ProjectLink = (
  tab: "history" | "checkpoints",
  historyQuery?: string,
) => void;
export type GuidedProps = {
  project: Project;
  opening?: boolean;
  settings: (section?: SettingsSection) => void;
  openProject: ProjectLink;
  intent?: GuidedIntent | null;
  intentHandled?: () => void;
};
