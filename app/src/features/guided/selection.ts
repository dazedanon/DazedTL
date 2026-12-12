import type { GuidedFile } from "../../api/contracts.ts";
import type { DisplayState } from "../../ui/displayStatus.ts";

export type FileGroup = "all" | "database" | "maps" | "common";

const collator = new Intl.Collator(undefined, {
  numeric: true,
  sensitivity: "base",
});
export const sortFiles = (files: GuidedFile[]) =>
  [...files].sort((a, b) => collator.compare(a.name, b.name));
/**
 * The order a status sort lists states in: what waits on the user first,
 * then work under way, then what is finished.
 */
const attentionOrder: readonly DisplayState[] = [
  "blocked",
  "needs_review",
  "outdated",
  "ready",
  "not_started",
  "working",
  "waiting",
  "skipped",
  "done",
  "applied",
];
/** Where a state comes in a status sort, needs attention first. */
export const stateRank = (state: DisplayState) => attentionOrder.indexOf(state);
/** The states among `states` in that order, each with how many hold it. */
export function stateCounts(states: Iterable<DisplayState>) {
  const counts = new Map<DisplayState, number>();
  for (const state of states) counts.set(state, (counts.get(state) ?? 0) + 1);
  return attentionOrder
    .filter((state) => counts.has(state))
    .map((state) => ({ state, count: counts.get(state)! }));
}
/**
 * Files already in name order, listed by a column's `rank`: lowest first, or
 * highest first when `reversed`. Files without a rank follow the rest either
 * way, and files that tie keep their name order.
 */
export function orderFiles(
  files: readonly GuidedFile[],
  rank: (file: GuidedFile) => number | undefined,
  reversed: boolean,
) {
  const ranked = files.map((file, place) => ({
    file,
    place,
    rank: rank(file),
  }));
  return ranked
    .sort(
      (a, b) =>
        (a.rank === undefined ? 1 : 0) - (b.rank === undefined ? 1 : 0) ||
        (a.rank !== undefined && b.rank !== undefined
          ? (reversed ? -1 : 1) * (a.rank - b.rank)
          : 0) ||
        a.place - b.place,
    )
    .map((item) => item.file);
}
export const fileGroup = (file: GuidedFile): Exclude<FileGroup, "all"> =>
  file.group === "database"
    ? "database"
    : /^Map\d+\.json$/i.test(file.name)
      ? "maps"
      : "common";

export function filterFiles(
  files: GuidedFile[],
  group: FileGroup,
  query: string,
  selected?: ReadonlySet<string>,
) {
  const text = query.trim().toLocaleLowerCase();
  const range = /^(\d+)\s*[-–]\s*(\d+)$/.exec(text);
  const id = /^\d+$/.test(text) ? Number(text) : null;
  return files.filter((file) => {
    if (
      (group !== "all" && fileGroup(file) !== group) ||
      (selected && !selected.has(file.name))
    )
      return false;
    const map = /^Map(\d+)\.json$/i.exec(file.name);
    if (range)
      return (
        !!map &&
        Number(map[1]) >= Number(range[1]) &&
        Number(map[1]) <= Number(range[2])
      );
    if (id !== null) return !!map && Number(map[1]) === id;
    return (
      !text ||
      `${file.name} ${file.title || ""}`.toLocaleLowerCase().includes(text)
    );
  });
}

/** Change one phase's selection without replacing the other phase's checks. */
export function retainOtherScope(
  selected: readonly string[],
  files: readonly GuidedFile[],
  names: readonly string[],
) {
  const scope = new Set(files.map((file) => file.name));
  return [
    ...selected.filter((name) => !scope.has(name)),
    ...names.filter((name) => scope.has(name)),
  ];
}

export function selectMatching(
  selected: readonly string[],
  matching: readonly string[],
  add: boolean,
) {
  const result = new Set(selected);
  for (const name of matching) {
    if (add) result.add(name);
    else result.delete(name);
  }
  return [...result];
}
