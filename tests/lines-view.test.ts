import assert from "node:assert/strict";
import test from "node:test";
import type {
  LinesFile,
  LinesRow,
  WorkspaceSnapshot,
} from "../app/src/api/contracts.ts";
import {
  fileItems,
  lineItems,
  linesInputs,
  shownFile,
} from "../app/src/features/lines/linesView.ts";

const row = (file: string, id: string, scene: string): LinesRow => ({
  id,
  file,
  scene,
  label: "",
  source: "はい",
  translation: null,
  translated: false,
  edited: false,
  reason: null,
});

const listed = (
  name: string,
  section: string,
  lines: number | null = null,
  translated: number | null = null,
): LinesFile => ({ name, title: "", section, lines, translated });

test("lines list under a heading each time their scene or file changes", () => {
  const shape = (rows: LinesRow[], files = false) =>
    lineItems(rows, files).map((item) =>
      item.kind === "line"
        ? item.row.id
        : item.kind === "scene"
          ? `scene:${item.text}`
          : `file:${item.file}>${item.first}`,
    );
  // Lines before any scene need no heading; lines after one that belong to
  // none stand apart under a blank one, not under the scene before them.
  assert.deepEqual(
    shape([
      row("Map001", "a", ""),
      row("Map001", "b", "EV001"),
      row("Map001", "c", "EV001"),
      row("Map001", "d", "EV002"),
      row("Map001", "e", ""),
    ]),
    ["a", "scene:EV001", "b", "c", "scene:EV002", "d", "scene:", "e"],
  );
  // Across files each file is headed and opens at its first found line, and
  // two files' fields of one name are each headed.
  assert.deepEqual(
    shape(
      [
        row("Actors", "a", "Name"),
        row("Items", "b", "Name"),
        row("Items", "c", "Name"),
      ],
      true,
    ),
    [
      "file:Actors>a",
      "scene:Name",
      "a",
      "file:Items>b",
      "scene:Name",
      "b",
      "c",
    ],
  );
  const keys = lineItems(
    [row("Actors", "a", "Name"), row("Items", "b", "Name")],
    true,
  ).map((item) => item.key);
  assert.equal(new Set(keys).size, keys.length);
});

test("a file outside Guided reads its status from its own counts", () => {
  const shown = (lines: number, translated: number) => {
    const file = shownFile(listed("Map001", "", lines, translated), null);
    return [file.state, file.count, file.summary, file.detail];
  };
  assert.deepEqual(shown(1200, 1200), [
    "done",
    "1,200 / 1,200",
    "1,200 of 1,200 lines",
    "",
  ]);
  assert.deepEqual(shown(3, 2), [
    "needs_review",
    "2 / 3",
    "2 of 3 lines",
    "1 line not translated yet.",
  ]);
  assert.deepEqual(shown(1, 0), ["not_started", "0 / 1", "0 of 1 line", ""]);
  assert.deepEqual(shown(0, 0).slice(0, 3), [
    "done",
    "0 / 0",
    "Nothing to translate",
  ]);
  // A file whose translated lines are still counted shows its lines alone.
  const counting = shownFile(listed("Map001", "", 1200), null);
  assert.deepEqual(
    [counting.state, counting.count, counting.summary],
    [null, "1,200", "1,200 lines"],
  );
  // A Guided file whose project state has not arrived yet claims nothing.
  assert.equal(
    shownFile(listed("Map001.json", "Maps & events"), null).count,
    "",
  );
});

test("the file list puts each section's files under its heading", () => {
  const shape = (files: LinesFile[]) =>
    fileItems(files).map((item) =>
      item.kind === "file" ? item.file.name : `# ${item.text}`,
    );
  assert.deepEqual(
    shape([
      listed("Items.json", "Database"),
      listed("System.json", "Database"),
      listed("Map001.json", "Maps & events"),
    ]),
    [
      "# Database",
      "Items.json",
      "System.json",
      "# Maps & events",
      "Map001.json",
    ],
  );
  assert.deepEqual(shape([listed("Map001", ""), listed("Items", "")]), [
    "Map001",
    "Items",
  ]);
});

test("Lines reads again when its game's lines may have changed", () => {
  const snapshot = (change: {
    count?: number;
    other?: number;
    run?: string;
    collected?: boolean;
    job?: number;
    handed?: string;
  }) =>
    ({
      application: {
        project: { id: "p", method: "guided", source: "/game" },
      },
      assistantTasks: [
        {
          kind: "lines",
          copiedAt: "2026-12-06T10:00:00Z",
          resultAt: change.handed ?? null,
          finishedAt: null,
        },
      ],
      guided: {
        projectId: "p",
        files: [{ name: "Map001.json" }, { name: "Items.json" }],
        sourceStatus: {
          lines: {
            "Map001.json": { lines: 6, translated: change.count ?? 5 },
            "Items.json": { lines: 2, translated: change.other ?? 2 },
          },
          changed: [],
        },
        runs: [
          {
            id: "r1",
            status: change.run ?? "running",
            process: { resultsCollected: change.collected ?? false },
          },
        ],
        operations: [],
      },
      translation: {
        projectId: "p",
        jobs: [
          { id: "j1", status: "running", accepted_units: change.job ?? 1 },
        ],
        manual: null,
        lifecycle: {},
      },
    }) as unknown as WorkspaceSnapshot;
  const key = (change: Parameters<typeof snapshot>[0], file?: string | null) =>
    linesInputs(snapshot(change), "p", file);
  // The open file reads again when its own count moves, not when another
  // file's does, which a long run changes every few seconds.
  assert.notEqual(key({}, "Map001.json"), key({ count: 6 }, "Map001.json"));
  assert.equal(key({}, "Map001.json"), key({ other: 1 }, "Map001.json"));
  // A search across files follows every file's count.
  assert.notEqual(key({}, null), key({ other: 1 }, null));
  // A run ending and an assistant's saved result change any of them.
  assert.notEqual(
    key({}, "Map001.json"),
    key({ run: "completed" }, "Map001.json"),
  );
  assert.notEqual(key({}, "Map001.json"), key({ job: 2 }, "Map001.json"));
  // So does each save of the lines handed to the assistant, which may write
  // nothing the game's state shows, as a Manual line's.
  assert.notEqual(
    key({}, "Map001.json"),
    key({ handed: "2026-12-06T10:01:00Z" }, "Map001.json"),
  );
  // So does a Batch whose results come in after its run ended, which changes
  // why its lines are not translated.
  assert.notEqual(
    key({ run: "failed" }, "Map001.json"),
    key({ run: "failed", collected: true }, "Map001.json"),
  );
  // Another project's snapshot is no reason to read.
  assert.equal(linesInputs(snapshot({}), "other"), "");
});
