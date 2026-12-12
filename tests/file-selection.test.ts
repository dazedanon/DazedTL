import assert from "node:assert/strict";
import test from "node:test";
import type { GuidedFile } from "../app/src/api/contracts.ts";
import type { DisplayState } from "../app/src/ui/displayStatus.ts";
import {
  filterFiles,
  orderFiles,
  selectMatching,
  sortFiles,
  stateCounts,
  stateRank,
  retainOtherScope,
} from "../app/src/features/guided/selection.ts";
import { selectItem } from "../app/src/ui/selection.ts";

test("large filtered scopes retain hidden checks and modifier ranges use the whole matching list", () => {
  // Protect against losing a different phase's selected files, and against
  // Shift ranges stopping at the currently mounted virtual rows.
  const files: GuidedFile[] = [
    { name: "Actors.json", group: "database" },
    ...Array.from({ length: 600 }, (_, index): GuidedFile => ({
      name: `Map${index + 1}.json`,
      title: index === 41 ? "Forest temple" : "",
      group: "dialogue",
    })),
  ];
  const sorted = sortFiles(files.reverse());
  const maps = filterFiles(sorted, "maps", "").map((file) => file.name);
  assert.deepEqual(maps.slice(0, 3), ["Map1.json", "Map2.json", "Map3.json"]);
  const matching = filterFiles(sorted, "maps", "10–25").map(
    (file) => file.name,
  );
  assert.equal(matching.length, 16);
  const selected = selectMatching(["Actors.json", "Map1.json"], matching, true);
  assert.equal(selected.length, 18);
  assert.deepEqual(selectMatching(selected, matching, false), [
    "Actors.json",
    "Map1.json",
  ]);
  assert.deepEqual(
    filterFiles(sorted, "maps", "forest").map((file) => file.name),
    ["Map42.json"],
  );
  assert.equal(filterFiles(sorted, "maps", "25–10").length, 0);
  const range = selectItem(
    selected,
    maps,
    "Map500.json",
    "range",
    "Map20.json",
  );
  assert.equal(range.selected.length, 481);
  assert.equal(range.anchor, "Map20.json");
  assert.equal(range.selected.includes("Actors.json"), false);
  assert.deepEqual(
    retainOtherScope(
      ["Actors.json", "Map1.json"],
      sorted.filter((file) => file.group === "dialogue"),
      ["Map2.json"],
    ),
    ["Actors.json", "Map2.json"],
  );
  assert.deepEqual(
    retainOtherScope(
      ["Actors.json", "Map1.json"],
      sorted.filter((file) => file.group === "database"),
      [],
    ),
    ["Map1.json"],
  );
  const added = selectItem(
    ["Actors.json", "Map1.json"],
    maps,
    "Map500.json",
    "add-range",
    "Map20.json",
  );
  assert.equal(added.selected.length, 483);
  assert.equal(
    selectItem(added.selected, maps, "Map500.json", "toggle", added.anchor)
      .selected.length,
    482,
  );
  assert.deepEqual(
    selectItem(selected, matching, "Map25.json", "add-range", "Map1.json")
      .selected,
    selected,
  );
  assert.deepEqual(
    selectItem(selected, matching, "not-in-filter.json", "replace", null)
      .selected,
    selected,
  );
});

test("a status sort puts the files that need the user first and keeps name order within each status", () => {
  // Protects the Step 3 list's Status heading: after a run on a big game the
  // few files that need review or failed must lead it, Applied ones trail it,
  // and the second click turns that around without scattering a status.
  const states: Record<string, DisplayState> = {
    "Map001.json": "applied",
    "Map002.json": "needs_review",
    "Map003.json": "applied",
    "Map004.json": "blocked",
    "Map005.json": "needs_review",
    "Map006.json": "not_started",
  };
  const files = sortFiles(
    Object.keys(states).map((name): GuidedFile => ({
      name,
      group: "dialogue",
    })),
  );
  const rank = (file: GuidedFile) => stateRank(states[file.name]);
  const names = (list: GuidedFile[]) => list.map((file) => file.name);
  assert.deepEqual(names(orderFiles(files, rank, false)), [
    "Map004.json",
    "Map002.json",
    "Map005.json",
    "Map006.json",
    "Map001.json",
    "Map003.json",
  ]);
  assert.deepEqual(names(orderFiles(files, rank, true)), [
    "Map001.json",
    "Map003.json",
    "Map006.json",
    "Map002.json",
    "Map005.json",
    "Map004.json",
  ]);
  // The status menu lists the states present in the same order, with counts.
  assert.deepEqual(stateCounts(Object.values(states)), [
    { state: "blocked", count: 1 },
    { state: "needs_review", count: 2 },
    { state: "not_started", count: 1 },
    { state: "applied", count: 2 },
  ]);
});

test("files without a value stay last whichever way a column sorts", () => {
  // A file with no recorded cost, time or line count must not jump to the
  // top when the user reverses the order to see the cheapest files.
  const cost: Record<string, number | undefined> = {
    "Map001.json": 0.02,
    "Map002.json": undefined,
    "Map003.json": 0.05,
    "Map004.json": 0.02,
  };
  const files = sortFiles(
    Object.keys(cost).map((name): GuidedFile => ({ name, group: "dialogue" })),
  );
  const rank = (file: GuidedFile) => {
    const value = cost[file.name];
    return value === undefined ? undefined : -value;
  };
  const names = (list: GuidedFile[]) => list.map((file) => file.name);
  assert.deepEqual(names(orderFiles(files, rank, false)), [
    "Map003.json",
    "Map001.json",
    "Map004.json",
    "Map002.json",
  ]);
  assert.deepEqual(names(orderFiles(files, rank, true)), [
    "Map001.json",
    "Map004.json",
    "Map003.json",
    "Map002.json",
  ]);
});
