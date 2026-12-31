import type { Project } from "../api/contracts";
/** Text for loosely typed run data; objects never render as "[object Object]". */
export function displayText(value: unknown, fallback = "") {
  return typeof value === "string"
    ? value
    : typeof value === "number" || typeof value === "bigint"
      ? String(value)
      : fallback;
}

/** "just now", "47 min ago", "3 h ago" or "2 days ago". */
export function timeAgo(since: string, now: number) {
  const minutes = Math.max(
    0,
    Math.floor((now - new Date(since).getTime()) / 60_000),
  );
  const hours = Math.floor(minutes / 60);
  const days = Math.floor(hours / 24);
  return minutes < 1
    ? "just now"
    : minutes < 60
      ? `${minutes} min ago`
      : hours < 24
        ? `${hours} h ago`
        : `${days} ${days === 1 ? "day" : "days"} ago`;
}

/** A status code as a phrase: "in_progress" reads "In progress". */
export function sentence(value: string) {
  return value.charAt(0).toUpperCase() + value.slice(1).replaceAll("_", " ");
}

const engines: Record<string, string> = {
  MVMZ: "RPG Maker MV / MZ",
  ACE: "RPG Maker VX Ace",
  WOLF: "WOLF RPG",
};
/** The player-facing engine name for a backend engine code. */
export function engineLabel(code: string) {
  return engines[code] || code;
}

/** The engine a project shows beside its name: none yet while its files
 * are being unpacked as it opens (packed_game.py). */
export function projectEngine(
  project: Pick<Project, "engine" | "engine_label" | "originals">,
) {
  return project.originals?.running && project.originals.packed
    ? "Preparing the game's files…"
    : engineLabel(project.engine_label || project.engine);
}

// One formatter, as toLocaleString builds one per call, which a status poll
// pays for every run in a long history.
const counts = new Intl.NumberFormat();
/** A count with its thousands marks, as toLocaleString writes it: "1,204". */
export const formatCount = (count: number) => counts.format(count);
/** A count and its noun, plural unless one: "1 image", "1,204 images". */
export const plural = (count: number, word: string) =>
  `${counts.format(count)} ${word}${count === 1 ? "" : "s"}`;

/** "2 indexed · 1 examined": counts joined in order, leaving out zeros. */
export function countSummary(
  parts: [count: number | undefined, label: string][],
) {
  return parts
    .filter(([count]) => !!count)
    .map(([count, label]) => `${count!.toLocaleString()} ${label}`)
    .join(" · ");
}

/** A short selection's names, or two names and a count for a longer one. */
export function selectionNames(names: readonly string[]) {
  return names.length > 3
    ? `${names.slice(0, 2).join(", ")} and ${names.length - 2} more`
    : names.join(", ");
}

/** Why a game's workspace can't show while its folder is gone, in the
 * Project page's words: "Game folder unavailable. Reconnect the drive…". */
export function unavailableReason(project: {
  status?: string;
  detail?: string;
}) {
  return [project.status, project.detail].filter(Boolean).join(". ");
}
