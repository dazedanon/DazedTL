import assert from "node:assert/strict";
import test from "node:test";
import {
  measured,
  rowOffsets,
  rowsShown,
  unmeasured,
} from "../app/src/ui/virtualRows.ts";

const keys = Array.from({ length: 400 }, (_, index) => `Map${index}`);
const drawn = (from: number, to: number, height: number) =>
  keys.slice(from, to).map((key) => [key, height] as const);

test("a list opens about as long as it ends once its first rows are drawn", () => {
  // Rows with a map name are 46.8 px tall where the font alone suggests 38.4:
  // the list grew by a fifth as it was first scrolled, under the scroll bar.
  const first = measured(unmeasured, "900:38.4", drawn(0, 12, 46.8));
  const opened = rowOffsets(keys, first.heights, first.estimate ?? 38.4);
  assert.ok(Math.abs(opened[400] - 400 * 46.8) < 0.001);

  // Rows of another height drawn later move only the rows after them: the
  // estimate stays, so nothing above a viewport shifts while it is scrolled.
  const later = measured(first, "900:38.4", drawn(200, 212, 34));
  assert.equal(later.estimate, first.estimate);
  const offsets = rowOffsets(keys, later.heights, later.estimate ?? 38.4);
  assert.ok(Math.abs(offsets[200] - 200 * 46.8) < 0.001);
  assert.ok(Math.abs(offsets[400] - (388 * 46.8 + 12 * 34)) < 0.001);
});

test("heights are kept for the layout they were measured at", () => {
  const first = measured(unmeasured, "900:38.4", drawn(0, 12, 46.8));
  // Unchanged heights, and rows a hidden list reports as 0 tall, change nothing.
  assert.equal(measured(first, "900:38.4", drawn(0, 12, 46.8)), first);
  assert.equal(measured(first, "900:38.4", drawn(0, 12, 0)), first);
  // A narrower list wraps its rows: it starts again from what it draws.
  const narrow = measured(first, "500:38.4", drawn(0, 4, 80));
  assert.deepEqual([...narrow.heights], drawn(0, 4, 80));
  assert.equal(narrow.estimate, 80);
});

test("a viewport draws the rows it shows and a few spare ones", () => {
  const offsets = rowOffsets(keys, new Map(), 40);
  assert.deepEqual(rowsShown(offsets, 0, 200), { start: 0, end: 11 });
  assert.deepEqual(rowsShown(offsets, 4000, 200), { start: 93, end: 111 });
  assert.deepEqual(rowsShown(offsets, 15800, 200), { start: 388, end: 400 });
  assert.deepEqual(rowsShown([0], 0, 200), { start: 0, end: 0 });
});
