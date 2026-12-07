import assert from "node:assert/strict";
import { test } from "node:test";
import {
  boxedTiles,
  draftChanges,
  folderTree,
  gridStep,
  idsBetween,
  imageDiscovery,
  imageSkipNote,
  rebaseImageDraft,
  sameImages,
  virtualRows,
} from "../app/src/features/images/imageSelection.ts";
import {
  aroundScreen,
  ThumbnailQueue,
} from "../app/src/features/images/thumbnails.ts";
import {
  begin,
  PageReader,
  read,
} from "../app/src/features/images/imagePages.ts";
import { imageFlow } from "../app/src/features/images/imageFlow.ts";
import {
  fitScale,
  imagePoint,
  scrollTo,
  wheelZoom,
  zoomChoices,
} from "../app/src/features/images/panZoom.ts";
import type {
  ImageAsset,
  ImageCounts,
  ImageDraft,
  ImageList,
  ImagePixels,
} from "../app/src/api/contracts.ts";

test("image Shift ranges read past the loaded pages within the list's read limit", async () => {
  // Protect against a range stopping at the mounted tiles or asking the
  // backend for more images than one read returns.
  const ids = Array.from({ length: 1200 }, (_, index) => `img/${index}.png`);
  const loaded = (index: number) =>
    index < 100 || index >= 1100 ? ids[index] : undefined;
  assert.deepEqual(
    idsBetween(10, 20, loaded, () => assert.fail()),
    [...ids.slice(10, 21)],
  );
  const reads: [number, number][] = [];
  const range = await idsBetween(50, 1150, loaded, async (offset, limit) => {
    reads.push([offset, limit]);
    return ids.slice(offset, offset + limit);
  });
  assert.deepEqual(range, ids.slice(50, 1151));
  assert.deepEqual(reads, [
    [100, 500],
    [600, 500],
  ]);
  // Images removed since the grid loaded end the range early.
  const short = await idsBetween(90, 120, loaded, async () => ["img/new.png"]);
  assert.deepEqual(short, [...ids.slice(90, 100), "img/new.png"]);
});

test("large image grids keep a bounded visible range and recover stale scroll positions", () => {
  const range = virtualRows(30000, 12, 114, 125000, 650);
  assert.ok(range.end - range.start <= 12 * (Math.ceil(650 / 114) + 5));
  assert.equal(range.start % 12, 0);
  assert.equal(range.top, (range.start / 12) * 114);
  assert.equal(range.height, 2500 * 114);
  const reduced = virtualRows(3, 12, 114, 125000, 650);
  assert.equal(reduced.start, 0);
  assert.equal(reduced.end, 3);
  assert.deepEqual(virtualRows(0, 12, 114, 0, 650), {
    start: 0,
    end: 0,
    top: 0,
    height: 0,
  });
  // Arrow keys stay in the grid: down into a shorter last row ends on its
  // last tile, and up from the first row stays put.
  assert.equal(gridStep("ArrowDown", 13, 12, 30), 25);
  assert.equal(gridStep("ArrowDown", 23, 12, 30), 29);
  assert.equal(gridStep("ArrowDown", 25, 12, 30), 25);
  assert.equal(gridStep("ArrowUp", 5, 12, 30), 5);
  assert.equal(gridStep("End", 5, 12, 30), 29);
});

test("a box dragged over the grid covers the tiles it touches, drawn or not", () => {
  // 4 columns of 100px with 10px gaps; rows of 80px; 30 images.
  const grid = { total: 30, columns: 4, rowHeight: 80, width: 430, gap: 10 };
  // From the gap left of column 1 into column 2, rows 0 and 1.
  assert.deepEqual(
    boxedTiles({ left: 105, top: 10, right: 225, bottom: 90 }, grid),
    [
      { first: 1, last: 2 },
      { first: 5, last: 6 },
    ],
  );
  // A box only in the gap between columns touches nothing.
  assert.deepEqual(
    boxedTiles({ left: 101, top: 0, right: 109, bottom: 500 }, grid),
    [],
  );
  // Far down the grid, past the drawn rows, and past the last image.
  assert.deepEqual(
    boxedTiles({ left: 0, top: 500, right: 430, bottom: 5000 }, grid),
    [
      { first: 24, last: 27 },
      { first: 28, last: 29 },
    ],
  );
});

test("thumbnails on screen load ahead of the view's planned ones, one read each", async () => {
  // Protect against loading the whole view ahead making the tiles on screen
  // wait, the viewer and a tile reading one image twice, and an image planned
  // ahead being dropped when its tile scrolls away before it loads.
  const reads: string[] = [];
  const replies = new Map<string, () => void>();
  const pixels = { url: "data:image/webp;base64," } as ImagePixels;
  const queue = new ThumbnailQueue(
    (asset) =>
      new Promise((resolve) => {
        reads.push(asset.id);
        replies.set(asset.id, () => resolve(pixels));
      }),
  );
  const image = (index: number) =>
    ({ id: `img/${index}.png`, sourceHash: String(index) }) as ImageAsset;
  const settle = async (index: number) => {
    replies.get(`img/${index}.png`)!();
    await new Promise((resolve) => setImmediate(resolve));
  };
  queue.prefetch(
    Array.from({ length: 8 }, (_, index) => image(index)),
    64,
  );
  assert.deepEqual(reads, ["img/0.png", "img/1.png", "img/2.png", "img/3.png"]);
  const shown: unknown[] = [];
  queue.get(image(7), 64, (value) => shown.push(value));
  queue.get(image(7), 64, (value) => shown.push(value));
  queue.get(image(5), 64, () => assert.fail("The tile left."))();
  await settle(0);
  await settle(1);
  assert.deepEqual(reads.slice(4), ["img/7.png", "img/5.png"]);
  await settle(7);
  assert.deepEqual(shown, [pixels, pixels]);
  // Loaded images show at once, without another read.
  assert.equal(queue.peek(image(0), 64), pixels);
  queue.get(image(0), 64, (value) => shown.push(value));
  assert.equal(shown.length, 3);
  assert.equal(reads.filter((id) => id === "img/0.png").length, 1);
  // A big view plans the thumbnails near the screen, not all of it: its
  // first open once read 4,901 to show 21.
  const listed = Array.from({ length: 5000 }, (_, index) => ({
    index,
    asset: image(index),
  }));
  const near = aroundScreen(listed, 1000, 1021).map((asset) => asset.id);
  assert.equal(near.length, 21 * 5);
  assert.deepEqual(near.slice(0, 2), ["img/1010.png", "img/1011.png"]);
  assert.ok(!near.includes("img/4000.png"));
});

test("a view's pages read ahead show once, and a page on screen at once", async () => {
  // Protect against the grid rendering once per page read ahead, about 50
  // renders per switch to a big view, and against a page on screen waiting
  // for the rest of the view.
  const replies = new Map<number, () => void>();
  const shown: number[][] = [];
  const pages = new PageReader({
    read: (offset) =>
      new Promise((resolve) => {
        replies.set(offset, () =>
          resolve({
            items: [{ id: `img/${offset}.png` } as ImageAsset],
            total: 450,
          } as ImageList),
        );
      }),
    show: (loaded) => shown.push([...loaded.keys()].sort((a, b) => a - b)),
    fail: () => assert.fail(),
    from: () => 0,
  });
  const settle = async (offset: number) => {
    replies.get(offset)!();
    await new Promise((resolve) => setImmediate(resolve));
  };
  await settle(0);
  assert.deepEqual(shown, [[0]]);
  await settle(100);
  await settle(200);
  assert.equal(shown.length, 1);
  // Scrolling to a page read ahead shows it without waiting for the rest.
  pages.want([200]);
  assert.deepEqual(shown.at(-1), [0, 100, 200]);
  await settle(300);
  await settle(400);
  assert.deepEqual(shown, [[0], [0, 100, 200], [0, 100, 200, 300, 400]]);
});

test("switching views keeps the last one's tiles until the next one's first page", () => {
  // Protect against a blank grid frame on every switch between views.
  const page = new Map([[0, [{ id: "img/a.png" } as ImageAsset]]]);
  const all = { filters: { status: "all" } };
  const list = { filters: { status: "list" } };
  const shown = {
    scope: all,
    pages: page,
    stale: new Map(),
    previousView: false,
    total: 1,
    error: "",
  };
  const switched = begin(shown, list);
  assert.deepEqual(
    [switched.stale, switched.previousView, switched.total],
    [page, true, 1],
  );
  const arrived = read(switched, list);
  assert.deepEqual([arrived.stale.size, arrived.previousView], [0, false]);
});

test("Images leads with the step its saved work reaches", () => {
  // Protect the one leading button: an answered investigation moves on to
  // choosing, partial translations still offer Apply, and applying finishes
  // Images even while the list holds an image to translate in a later round.
  const flow = (
    counts: Partial<ImageCounts>,
    discovery = "idle",
    editing = "idle",
    investigated = discovery === "complete",
  ) =>
    imageFlow({
      counts: {
        examined: 0,
        applied: 0,
        selected: 0,
        ...counts,
      } as ImageCounts,
      investigated,
      discovery: { status: discovery },
      editing: { status: editing },
    });
  const at = (...args: Parameters<typeof flow>) => flow(...args).step;
  assert.equal(at({}), "investigate");
  assert.equal(at({ examined: 1 }, "partial"), "investigate");
  assert.equal(at({ examined: 2, selected: 1 }, "complete"), "choose");
  assert.equal(
    at({ examined: 2, selected: 1 }, "complete", "awaiting_results"),
    "translate",
  );
  assert.equal(
    at({ examined: 2, selected: 2, selectedReady: 1 }, "complete", "complete"),
    "apply",
  );
  assert.equal(
    at({ examined: 2, selected: 2 }, "complete", "complete"),
    "translate",
  );
  assert.equal(
    at(
      { examined: 2, applied: 1, selected: 2, selectedApplied: 1 },
      "complete",
      "complete",
    ),
    "done",
  );
  // An investigation that leaves nothing ticked finishes Images.
  assert.equal(at({ examined: 2, uncertain: 1 }, "complete"), "done");
  // Images an investigation left unexamined, such as a new image folder's,
  // still need investigating, as images --status says.
  assert.equal(at({ examined: 2 }, "complete", "idle", false), "investigate");
  // An empty list then waits for the investigation, not finished; one with
  // every image examined has nothing left.
  assert.equal(flow({}).unexamined, true);
  assert.equal(
    flow({ examined: 2 }, "complete", "idle", false).unexamined,
    true,
  );
  assert.equal(
    flow({ examined: 2, uncertain: 1 }, "complete").unexamined,
    false,
  );
  // One the user stopped leaves them to choose, ticked or not yet.
  assert.equal(at({ examined: 1 }, "stopped"), "choose");
  assert.equal(at({ examined: 1, selected: 2 }, "stopped"), "choose");
  // An empty list then waits for their ticks, not finished.
  assert.equal(flow({ examined: 1 }, "stopped").unticked, true);
  assert.equal(flow({ examined: 1, selected: 2 }, "stopped").unticked, false);
  assert.equal(flow({ examined: 2, uncertain: 1 }, "complete").unticked, false);
});

const draft = (
  selection: string[],
  scroll = 0,
  notes: Record<string, string> = {},
): ImageDraft => ({
  selection,
  notes,
  view: {
    query: "",
    status: "all",
    folder: "",
    showSelected: false,
    tileSize: 112,
    scroll,
  },
  discoveryScope: "all",
  folders: [],
});

test("edits made while a report is picked up keep its new ticks", () => {
  // Protect the assistant's recommendations: a scroll or tick made while the
  // report check is on its way must not save the older selection over them,
  // and the user's own tick and untick still apply.
  const before = draft(["a.png", "b.png"]);
  const saved = draft(["a.png", "b.png", "sign.png"]);
  saved.view.showSelected = true;
  assert.deepEqual(
    rebaseImageDraft(before, draft(before.selection, 300), saved),
    {
      ...saved,
      view: { ...saved.view, scroll: 300 },
    },
  );
  assert.deepEqual(
    rebaseImageDraft(before, draft(["b.png", "c.png"]), saved).selection,
    ["b.png", "sign.png", "c.png"],
  );
});

test("notes written while a report is picked up keep its answers", () => {
  // Protect saved revision notes: the report answered a.png's note, so the
  // older draft must not bring it back, while the note the user wrote or
  // cleared meanwhile still saves.
  const notes = { "a.png": "Bigger", "b.png": "Redo", "c.png": "Fix" };
  const before = draft([], 0, notes);
  const saved = draft([], 0, { "b.png": "Redo", "c.png": "Fix" });
  const current = draft([], 0, {
    "a.png": "Bigger",
    "b.png": "Redo the sign",
    "d.png": "New",
  });
  assert.deepEqual(rebaseImageDraft(before, current, saved).notes, {
    "b.png": "Redo the sign",
    "d.png": "New",
  });
});

test("a scroll saves the view alone and leaves the list unchanged", () => {
  // Protect against a scroll or preview sending the list to translate again,
  // which checked every ticked image on each save and counted as an unsaved
  // list, holding Copy translation task and Apply to game while it ran.
  const saved = draft(["a.png", "b.png"]);
  const scrolled = draft(saved.selection, 300);
  assert.deepEqual(draftChanges(saved, scrolled), { view: scrolled.view });
  assert.ok(sameImages(["b.png", "a.png"], saved.selection));
  assert.ok(!sameImages(["a.png"], saved.selection));
});

test("the folder list counts what choosing a folder shows", () => {
  // Protect against a folder's number leaving out its subfolders, which its
  // grid includes, and against rows that name only a shared parent path.
  const rows = folderTree([
    { path: "img/faces", count: 2 },
    { path: "img/pictures/10 Ending", count: 1 },
    { path: "img/pictures/2 Scene", count: 6 },
    { path: "img/pictures/2 Scene/Clothed", count: 4 },
    { path: "img/pictures/2 Scene/No background", count: 3 },
  ]);
  assert.deepEqual(
    rows.map((row) => [row.name, row.depth, row.count]),
    [
      ["faces", 0, 2],
      ["pictures", 0, 14],
      ["2 Scene", 1, 13],
      ["Clothed", 2, 4],
      ["No background", 2, 3],
      ["10 Ending", 1, 1],
    ],
  );
  // A folder every image sits under is left out until folders differ.
  assert.deepEqual(
    folderTree([
      { path: "img/pictures/a", count: 1 },
      { path: "img/pictures/b", count: 2 },
    ]).map((row) => [row.path, row.depth]),
    [
      ["img/pictures/a", 0],
      ["img/pictures/b", 0],
    ],
  );
});

test("Compare names an image's discovery class once", () => {
  // Protect against the Discovery line repeating the class its heading
  // already shows, while it still names a class the heading leaves out.
  const found = {
    id: "img/Title.png",
    state: "indexed",
    classification: "recommended",
    reason: "Japanese label",
  } as ImageAsset;
  assert.equal(imageDiscovery(found, true, "English", true), "Japanese label");
  // A blocked image's heading shows what blocks it instead.
  assert.equal(
    imageDiscovery({ ...found, state: "blocked" }, true, "English", false),
    "Recommended · Japanese label",
  );
  // A reviewed image's heading names who reviewed it.
  assert.equal(
    imageDiscovery({ ...found, userReviewed: true }, true, "English", true),
    "Recommended · Japanese label",
  );
});

test("an image discovery or the user left out says why under its state", () => {
  // Protect against the preview and tile naming only the class, such as
  // Background lettering or the user's Excluded, without the reason.
  const sign = {
    id: "img/Street.png",
    state: "indexed",
    classification: "background_lettering",
    reason: "A shop sign behind the characters.",
  } as ImageAsset;
  assert.equal(imageSkipNote(sign, false), sign.reason);
  // Ticked, it is to translate; skipped by the translation, its own skip
  // reason says why.
  assert.equal(imageSkipNote(sign, true), "");
  assert.equal(imageSkipNote({ ...sign, state: "skipped" }, false), "");
});

test("Compare's wheel zoom keeps the image point under the pointer", () => {
  // Protect against a zoom that jumps the picture away from the pointer, or
  // scrolls past the image's edges, when the pointer is near one.
  const image = { width: 320, height: 120 };
  const pane = { width: 600, height: 400 };
  const pointer = { x: 450, y: 100 };
  const before = imagePoint(image, 4, pane, { x: 300, y: 20 }, pointer);
  const after = scrollTo(image, 5, pane, before, pointer);
  assert.deepEqual(imagePoint(image, 5, pane, after, pointer), before);
  // From Fit, whose image is centered in the pane, the point stays too.
  const fit = fitScale(image, pane);
  const middle = { x: 450, y: 200 };
  const fitted = imagePoint(image, fit, pane, { x: 0, y: 0 }, middle);
  assert.deepEqual(fitted, { x: 240, y: 60 });
  const zoomed = scrollTo(image, 4, pane, fitted, middle);
  assert.deepEqual(imagePoint(image, 4, pane, zoomed, middle), fitted);
  // At an edge the scroll stops at the image's end instead of passing it,
  // and over Fit's empty margin at its start.
  const corner = { x: 599, y: 399 };
  const end = imagePoint(image, 8, pane, { x: 1960, y: 560 }, corner);
  assert.deepEqual(scrollTo(image, 4, pane, end, corner), { x: 680, y: 80 });
  const margin = imagePoint(image, fit, pane, { x: 0, y: 0 }, { x: 0, y: 0 });
  assert.deepEqual(scrollTo(image, 4, pane, margin, { x: 0, y: 0 }), {
    x: 0,
    y: 0,
  });
  // A picture smaller than its pane doesn't scroll.
  assert.deepEqual(scrollTo(image, 1, pane, end, corner), { x: 0, y: 0 });
});

test("Compare's wheel zoom stays between the fit size and twice the list's top", () => {
  const notch = (deltaY: number) => ({ deltaY, deltaMode: 0 });
  // Fit starts from the fit size, and line scrolling counts as pixels.
  assert.equal(wheelZoom(0, 2, notch(-100)), 2.5);
  assert.equal(wheelZoom(0, 2, { deltaY: -2.5, deltaMode: 1 }), 2.5);
  assert.equal(wheelZoom(6.5, 2, notch(-100)), 8);
  // A large image zooms out to Fit; a small one to the smallest step.
  assert.equal(wheelZoom(0.2, 0.1, notch(500)), 0);
  assert.equal(wheelZoom(0, 0.1, notch(100)), 0);
  assert.equal(wheelZoom(0.3, 2, notch(500)), 0.25);
});

test("Compare's Zoom list shows a wheel zoom as its current choice", () => {
  assert.deepEqual(zoomChoices(0), [0, 0.25, 0.5, 1, 2, 4]);
  assert.deepEqual(zoomChoices(3.6), [0, 0.25, 0.5, 1, 2, 3.6, 4]);
  assert.deepEqual(zoomChoices(6), [0, 0.25, 0.5, 1, 2, 4, 6]);
  // A zoom that rounds to a step takes its place instead of repeating it.
  assert.deepEqual(zoomChoices(0.998), [0, 0.25, 0.5, 0.998, 2, 4]);
});
