import type { LineEditor } from "../../api/contracts.ts";

/** A stretch of a line's text as its editor draws it: words, or a code the
 * game reads, which is drawn as a chip that moves whole. */
export type Token = { code: boolean; text: string };

/** `text` cut at each of `codes`, the longest first where two start alike. */
export function tokens(text: string, codes: readonly string[]): Token[] {
  const known = [...new Set(codes)]
    .filter(Boolean)
    .sort((one, other) => other.length - one.length);
  if (!known.length) return text ? [{ code: false, text }] : [];
  const cut = new RegExp(
    `(${known.map((code) => code.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`,
  );
  return text
    .split(cut)
    .map((part, index) => ({ code: index % 2 === 1, text: part }))
    .filter((token) => token.text);
}

/** `text` with the `length` characters at `from` moved to `to`, a place in
 * `text` as it is; a place inside them moves nothing. */
export function moved(text: string, from: number, length: number, to: number) {
  if (to >= from && to <= from + length) return text;
  const piece = text.slice(from, from + length);
  const rest = text.slice(0, from) + text.slice(from + length);
  const at = to > from ? to - length : to;
  return rest.slice(0, at) + piece + rest.slice(at);
}

/** Pasted text with each line break as the editor shows one, so the text
 * reads as the save will write it (hand_edits `typed` in the backend, which
 * decides what a save keeps). */
export const pasted = (text: string) =>
  text.replace(/\r\n?|[\u2028\u2029]/g, "\n");

/** Why a save was refused, with the codes its text lacked then. */
export type Refusal = {
  message: string;
  missing: string[];
  /** The text the codes are missing from, as the save sent it. */
  part: string | null;
  text: string;
};

/** The codes of a refusal that `text` still lacks: each one put back since
 * the save, by hand or from the refusal's buttons, is no longer missing. */
export function stillMissing(
  refusal: Refusal,
  text: string,
  codes: readonly string[],
) {
  const count = (value: string) => {
    const found = new Map<string, number>();
    for (const token of tokens(value, codes))
      if (token.code) found.set(token.text, (found.get(token.text) ?? 0) + 1);
    return found;
  };
  const had = count(refusal.text);
  const now = count(text);
  const back = new Map<string, number>();
  return refusal.missing.filter((code) => {
    const gained =
      (now.get(code) ?? 0) - (had.get(code) ?? 0) - (back.get(code) ?? 0);
    if (gained <= 0) return true;
    back.set(code, (back.get(code) ?? 0) + 1);
    return false;
  });
}

/** A line's editor while it is open: what it opened on, each text as typed,
 * the last refusal and the save under way. */
export type LineDraft = {
  kind: "draft";
  editor: LineEditor;
  /** Each text of the line by its ID. */
  texts: Record<string, string>;
  refusal: Refusal | null;
  /** The save or removal under way: its operation once it shows among the
   * game's, and whether it ended well and waits for its lines to be read,
   * with what its row says then (LineSave `saved`). */
  saving: {
    operation: string | null;
    remove: boolean;
    done: boolean;
    said?: string;
  } | null;
  /** Just opened, so its text takes the keyboard once. */
  fresh: boolean;
};

/** What the page holds for a line beyond its row: its open editor, or what
 * a click on it said, such as why it can't be edited. */
export type LineEntry =
  { kind: "note"; text: string; failed: boolean } | LineDraft;

// Open editors live outside the page's components, by project and line: a
// draft stays through scrolling, another file, another page and another
// project, until it is saved or cancelled.
const entries = new Map<string, LineEntry>();
const listeners = new Set<() => void>();
let active: string | null = null;
let changes = 0;
let saves = 0;

const told = () => {
  changes++;
  for (const listener of listeners) listener();
};

/** A count of every change to the open editors, for whoever follows them
 * all. */
export const entryChanges = () => changes;

/** A count of the saves that ended without an operation of the game's to
 * follow, after which the page reads its lines again. */
export const savesDone = () => saves;

export const entryKey = (projectId: string, line: string) =>
  JSON.stringify([projectId, line]);

export function watchEntries(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export const lineEntry = (key: string) => entries.get(key);

/** The editor used last, whose Save is the page's main action. */
export const activeEntry = () => active;

export function setActiveEntry(key: string) {
  if (active === key) return;
  active = key;
  told();
}

export function setLineEntry(key: string, entry: LineEntry | null) {
  if (entry) entries.set(key, entry);
  else if (!entries.delete(key)) return;
  if (entry?.kind === "draft" && entry.fresh) active = key;
  told();
}

/** Changes the open editor under `key`; a closed one stays closed. */
export function updateDraft(
  key: string,
  change: (draft: LineDraft) => LineDraft,
) {
  const entry = entries.get(key);
  if (entry?.kind !== "draft") return;
  const next = change(entry);
  if (next === entry) return;
  entries.set(key, next);
  told();
}

/** The open editors of a project, each with its key. */
export function projectDrafts(projectId: string) {
  const found: [string, LineDraft][] = [];
  for (const [key, entry] of entries)
    if (entry.kind === "draft" && JSON.parse(key)[0] === projectId)
      found.push([key, entry]);
  return found;
}

const unfinished = ["ready", "running", "waiting"];

/**
 * Follows each save under way in a project through its observed operations:
 * one that failed gives its editor back with the reason, and one that ended
 * well closes its editor, once its lines are read again (`closeSaved`) where
 * its file is the one listed (`listed`), so the old text never shows in
 * between.
 */
export function settleSaves(
  projectId: string,
  jobs: readonly { id: string; status: string; message?: string | null }[],
  listed: string | null,
) {
  for (const [key, draft] of projectDrafts(projectId)) {
    const saving = draft.saving;
    if (!saving?.operation || saving.done) continue;
    const job = jobs.find((item) => item.id === saving.operation);
    if (job && unfinished.includes(job.status)) continue;
    if (!job)
      // An operation no longer listed ended unseen: the editor comes back.
      updateDraft(key, (now) => ({ ...now, saving: null }));
    else if (job.status !== "complete")
      updateDraft(key, (now) => ({
        ...now,
        saving: null,
        refusal: {
          message: job.message || "The edit couldn’t be saved.",
          missing: [],
          part: null,
          text: "",
        },
      }));
    else if (draft.editor.file === listed)
      updateDraft(key, (now) => ({
        ...now,
        saving: { ...saving, done: true },
      }));
    else setLineEntry(key, null);
  }
}

/** Ends the save under way in the editor under `key` that needed no
 * operation, such as one saved at once or one that changed nothing: its
 * editor closes once its lines are read again (`closeSaved`), saying
 * `said` in its place. */
export function savedAtOnce(key: string, said: string) {
  const entry = entries.get(key);
  if (entry?.kind !== "draft" || !entry.saving) return;
  entries.set(key, {
    ...entry,
    saving: { ...entry.saving, done: true, said },
  });
  saves++;
  told();
}

/** Closes each editor of a project whose save ended, now that its lines
 * were read again, with what its save says of the line in its place. */
export function closeSaved(projectId: string) {
  for (const [key, draft] of projectDrafts(projectId))
    if (draft.saving?.done)
      setLineEntry(
        key,
        draft.saving.said
          ? { kind: "note", text: draft.saving.said, failed: false }
          : null,
      );
}
