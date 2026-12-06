import type {
  GuidedState,
  LinesFile,
  LinesRow,
  WorkspaceSnapshot,
} from "../../api/contracts.ts";
import { DEFAULT_LANGUAGES } from "../../app/languages.ts";
import type { DisplayState } from "../../ui/displayStatus.ts";
import { translationFileRow } from "../guided/translationView.ts";

const amount = (lines: number) =>
  `${lines.toLocaleString()} ${lines === 1 ? "line" : "lines"}`;

/**
 * What a game's observed state says changed its lines, as the key Lines
 * reads them again under: its method, lines handed to the assistant and
 * each save of them, a run or assistant job starting,
 * ending or saving a result, a Batch's results being collected, a newly loaded Manual file, Start over, and in
 * Guided steps the count of the `file` asked about, or every file's with
 * none. The page reads once more each time it shows, which covers edits
 * made on other pages, so it never polls.
 */
export function linesInputs(
  snapshot: WorkspaceSnapshot | null | undefined,
  projectId: string,
  file?: string | null,
) {
  const project = snapshot?.application.project;
  if (project?.id !== projectId) return "";
  const guided =
    snapshot?.guided?.projectId === projectId ? snapshot.guided : null;
  const translation =
    snapshot?.translation?.projectId === projectId
      ? snapshot.translation
      : null;
  const status = guided?.sourceStatus;
  // Lines handed to the assistant: a hand-over, and each save of its.
  const handed = snapshot?.assistantTasks.find((task) => task.kind === "lines");
  return JSON.stringify([
    project.method,
    project.source,
    handed && [handed.copiedAt, handed.resultAt, handed.finishedAt],
    guided && [
      guided.files.length,
      file === undefined ? null : file ? status?.lines?.[file] : status?.lines,
      file ? status?.changed.includes(file) : status?.changed,
      // A run's worker and the watch on its Batch end apart from its
      // status, and each changes why its lines are not translated.
      guided.runs.map((run) => [
        run.id,
        run.status,
        run.workerStatus,
        run.process?.monitoring?.state,
        run.process?.resultsCollected,
      ]),
      guided.operations.map((job) => `${job.id}:${job.status}`),
    ],
    translation && [
      translation.jobs.map(
        (job) => `${job.id}:${job.status}:${job.accepted_units}`,
      ),
      translation.manual?.loaded?.sha256 ?? null,
      translation.lifecycle.started_over?.at ?? null,
    ],
  ]);
}

/** A file as its row and heading show it. */
export type ShownFile = {
  /** Its status, or null while its translated lines are still counted. */
  state: DisplayState | null;
  /** Why the file reads that state, for the mark's tooltip. */
  detail: string;
  /** Its lines translated of its lines, as the list's cell. */
  count: string;
  countTitle: string;
  /** The same in words, for the open file's heading. */
  summary: string;
};

/**
 * A listed file's status and count. A Guided file reads them by the
 * Translate task's own rule (translationFileRow), so Lines and Translate
 * never disagree; the other methods count the lines their line set holds:
 * none translated is Not started, some need review and all are Done, and a
 * large game's file shows its lines alone until its translated ones are
 * counted (LinesFiles `more`).
 */
export function shownFile(
  file: LinesFile,
  guided: GuidedState | null,
  source = DEFAULT_LANGUAGES.source,
): ShownFile {
  if (file.lines !== null && file.translated === null)
    return {
      state: null,
      detail: "",
      count: file.lines.toLocaleString(),
      countTitle: "Lines in this file",
      summary: amount(file.lines),
    };
  if (file.lines === null || file.translated === null) {
    // A Guided file whose project state has not arrived yet claims nothing.
    if (!guided)
      return {
        state: null,
        detail: "",
        count: "",
        countTitle: "",
        summary: "",
      };
    const phase =
      guided.files.find((listed) => listed.name === file.name)?.group ??
      "dialogue";
    const row = translationFileRow(guided, phase, file.name, source);
    const { done, total, running } = row.amounts;
    return {
      state: row.state,
      detail: row.detail,
      count: row.lines,
      countTitle: row.linesTitle,
      summary: running
        ? row.lines
        : total
          ? `${done.toLocaleString()} of ${amount(total)}`
          : total === 0
            ? "Nothing to translate"
            : row.lines === "-"
              ? ""
              : row.lines,
    };
  }
  const left = file.lines - file.translated;
  return {
    state: !left ? "done" : file.translated ? "needs_review" : "not_started",
    detail: !file.lines
      ? "Nothing to translate in this file."
      : left && file.translated
        ? `${amount(left)} not translated yet.`
        : "",
    count: `${file.translated.toLocaleString()} / ${file.lines.toLocaleString()}`,
    countTitle: "Lines translated of the lines in this file",
    summary: file.lines
      ? `${file.translated.toLocaleString()} of ${amount(file.lines)}`
      : "Nothing to translate",
  };
}

/** The files whose name or map name holds *query*, whatever its case. */
export function foundFiles(files: readonly LinesFile[], query: string) {
  const wanted = query.trim().toLowerCase();
  return wanted
    ? files.filter(
        (file) =>
          file.name.toLowerCase().includes(wanted) ||
          file.title.toLowerCase().includes(wanted),
      )
    : [...files];
}

/** A row of the file list: a section's heading or one of its files. */
export type FileItem =
  | { kind: "section"; key: string; text: string }
  | { kind: "file"; key: string; file: LinesFile };

/** The file list under its sections' headings; a lone unnamed section, as
 * the methods without tasks list their files, has none. */
export function fileItems(files: readonly LinesFile[]): FileItem[] {
  const items: FileItem[] = [];
  let section: string | undefined;
  for (const file of files) {
    if (file.section !== section) {
      section = file.section;
      if (section)
        items.push({
          kind: "section",
          key: `section:${section}`,
          text: section,
        });
    }
    items.push({ kind: "file", key: `file:${file.name}`, file });
  }
  return items;
}

/** A row of the lines list: a file's or scene's heading, or a line. */
export type LineItem =
  | { kind: "file"; key: string; file: string; first: string }
  | { kind: "scene"; key: string; text: string }
  | { kind: "line"; key: string; row: LinesRow };

/**
 * Lines in the order given under a heading each time their scene changes
 * and, across files (`files`), their file does; a file's heading opens the
 * file at the first line listed under it.
 */
export function lineItems(rows: readonly LinesRow[], files = false) {
  const items: LineItem[] = [];
  let file: string | undefined;
  let scene: string | undefined;
  for (const row of rows) {
    if (files && row.file !== file) {
      file = row.file;
      scene = undefined;
      items.push({
        kind: "file",
        key: `file:${row.file}`,
        file: row.file,
        first: row.id,
      });
    }
    if (row.scene !== scene) {
      // Lines outside any scene after one stand apart under a blank heading.
      if (row.scene || scene)
        items.push({
          kind: "scene",
          key: `scene:${row.file}:${row.id}`,
          text: row.scene,
        });
      scene = row.scene;
    }
    items.push({ kind: "line", key: row.id, row });
  }
  return items;
}

/** What a line says under its translation: that the user edited it by
 * hand, then its note (LinesRow `note`), such as that the game reads it as
 * code or doesn't hold the edit yet. */
export const lineNote = (row: Pick<LinesRow, "edited" | "note">) =>
  [row.edited ? "Edited by you" : "", row.note].filter(Boolean).join(" · ");

/** The files of `names` as words: each one up to three, then how many
 * more. */
export function fileList(names: readonly string[]) {
  const shown = names.length > 3 ? names.slice(0, 2) : names;
  const rest = names.length - shown.length;
  const all = rest ? [...shown, `${rest} more files`] : [...shown];
  return all.length > 1
    ? `${all.slice(0, -1).join(", ")} and ${all[all.length - 1]}`
    : (all[0] ?? "");
}

/**
 * What the lines list says when nothing it reads is listed: no line holds
 * the words `asked`, or every line of those shown is translated, or none
 * was edited by hand, or the file or game (`across`) has no line of the
 * `type` chosen, each narrowed by whatever else is chosen.
 */
export function noLines({
  across,
  asked,
  untranslated,
  edited,
  type,
}: {
  across: boolean;
  asked: string;
  untranslated: boolean;
  edited: boolean;
  type: string | null;
}) {
  const of = type ? ` of ${type}` : "";
  const where = across ? "" : " in this file";
  if (asked)
    return `No ${untranslated ? "untranslated " : ""}line${of} ${edited ? "you edited " : ""}holds “${asked}”.`;
  if (untranslated) return `Every line${of}${where} is translated.`;
  if (edited)
    return across
      ? `You haven’t edited a line${of} in this game.`
      : `You haven’t edited a line${of} in this file.`;
  if (type) return `${across ? "This game" : "This file"} has no ${type}.`;
  return "Nothing to translate in this file.";
}
