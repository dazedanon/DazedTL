import { PathText } from "../../ui/PathText";
import { useLanguages } from "../../app/LanguagesProvider";
import { FileName } from "../../ui/FileName";
import {
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from "react";
import {
  ChevronDown,
  Eye,
  Image as ImageIcon,
  MessageSquareText,
  MoreHorizontal,
  Search,
} from "lucide-react";
import { displayMarks, imageDisplay } from "../../ui/displayStatus";
import { plural } from "../../ui/displayText";
import { StatusIcon } from "../../ui/StatusIcon";
import { imagesApi } from "../../api/images";
import { messageOf } from "../../api/errors";
import type {
  ImageActionResult,
  ImageAsset,
  ImageDraft,
  ImageForeignWork,
  ImageManagerState,
  ImagePreview,
} from "../../api/contracts";
import { useAction } from "../../state/useAction";
import { useDraft } from "../../state/useDraft";
import { Button } from "../../ui/Button";
import { ContextMenu, Menu, MenuItem, MenuSeparator } from "../../ui/Menu";
import { ActionBar } from "../../ui/ActionBar";
import { ActionControl } from "../../ui/ActionControl";
import { FeedbackOwners, useOwnedFeedback } from "../../ui/FeedbackOwners";
import { ActionSlot } from "../../ui/ActionSlot";
import { DialogBody, DialogHeader } from "../../ui/Dialog";
import { Modal } from "../../ui/Modal";
import { Message } from "../../ui/Feedback";
import { ForeignWork } from "../../ui/ForeignWork";
import {
  boxedTiles,
  draftChanges,
  gridStep,
  imageDraft,
  imageSkipNote,
  imageStatus,
  rebaseImageDraft,
  sameImages,
  virtualRows,
} from "./imageSelection";
import {
  focusItem,
  selectionGesture,
  selectItem,
  type Modifiers,
} from "../../ui/selection";
import { useImageGrid } from "./useImageGrid";
import { aroundScreen, ThumbnailQueue, useThumbnail } from "./thumbnails";
import { ImageCompare } from "./ImageCompare";
import { ImageViewer } from "./ImageViewer";
import { ImageApply } from "./ImageApply";
import { ImageFolders } from "./ImageFolders";
import { useObserved } from "../../state/useObserved";
import { useOnChange } from "../../state/useOnChange";
import { useRead } from "../../state/useRead";
import { AssistantTask, type AssistantTaskState } from "../../ui/AssistantTask";
import { SegmentedControl } from "../../ui/SegmentedControl";
import { StepProgress } from "../../ui/StepProgress";
import { imageFlow, imageSteps, type ImageStep } from "./imageFlow";
import { useHandoff } from "../assistant/useAssistantTasks";

/** How often a waiting task's report is looked for. */
const REPORT_CHECK_MS = 5000;

export interface ImageManagerProps {
  projectId: string;
  onOpenEditor: (assetIds: string[]) => void;
  observed?: ImageManagerState | null;
  /** Image work this game folder holds for another project. */
  foreign?: ImageForeignWork;
  /**
   * Replaces Apply to game with the host's own review, such as Guided's
   * pending changes, of the list's translated images.
   */
  applyControl?: (apply: {
    ready: number;
    primary: boolean;
    blocked: boolean;
    /** Why nothing in the list can be applied yet; empty once one can. */
    reason: string;
  }) => ReactNode;
  /** The host page's footer slot, which this manager's ActionBar fills. */
  footer: {
    target: HTMLElement | null;
    back?: ReactNode;
    next: (variant: "primary" | "quiet") => ReactNode;
  };
}

export function ImageManager(props: ImageManagerProps) {
  // A revisit starts from the observed state; only a missing one is read.
  const own =
    props.observed?.projectId === props.projectId ? props.observed : null;
  const [start, setStart] = useState(own);
  if (own && start?.projectId !== props.projectId) setStart(own);
  // The choice made for saved work stays settled until the snapshot shows it.
  const [settled, setSettled] = useState({ binding: "", notice: "" });
  const foreign =
    props.foreign && props.foreign.binding !== settled.binding
      ? props.foreign
      : undefined;
  const observed = start?.projectId === props.projectId ? start : null;
  const loaded = useRead(observed || foreign ? null : props.projectId, () =>
    imagesApi.state(props.projectId),
  );
  const initial = observed || loaded.value;
  const error = loaded.error === undefined ? "" : messageOf(loaded.error);
  const hostFooter = (
    <ActionSlot target={props.footer.target}>
      <ActionBar
        feedback={
          <div className="image-footer-context">{props.footer.back}</div>
        }
      >
        {props.footer.next("quiet")}
      </ActionBar>
    </ActionSlot>
  );
  if (foreign)
    return (
      <section className="image-manager">
        {hostFooter}
        <ForeignImages
          projectId={props.projectId}
          work={foreign}
          onSettled={(reply) => {
            setStart(reply.state);
            setSettled({
              binding: foreign.binding,
              notice: reply.message || "",
            });
          }}
        />
      </section>
    );
  if (!initial || initial.projectId !== props.projectId)
    return (
      <section className="image-manager image-manager-loading">
        {hostFooter}
        <Message message={error} />
        <p role="status">
          {error
            ? "Image Manager could not load."
            : "Loading saved image work…"}
        </p>
        {error && <Button onClick={loaded.retry}>Retry</Button>}
      </section>
    );
  return (
    <FeedbackOwners>
      <Manager
        key={props.projectId}
        {...props}
        initial={initial}
        notice={settled.notice}
      />
    </FeedbackOwners>
  );
}

/** Image work another project saved here, and the two ways on. */
function ForeignImages({
  projectId,
  work,
  onSettled,
}: {
  projectId: string;
  work: ImageForeignWork;
  onSettled: (reply: ImageActionResult) => void;
}) {
  const action = useAction();
  const choose = async (choice: "adopt" | "start_over") => {
    const result = await action.run(
      () =>
        choice === "adopt"
          ? imagesApi.adopt(projectId, work.binding)
          : imagesApi.startOver(projectId, work.binding),
      "",
      choice,
    );
    if (result.ok) onSettled(result.value);
  };
  const feedback = (key: string) => ({
    pending: action.busy && action.key === key,
    error: action.key === key ? action.error : "",
  });
  return (
    <ForeignWork
      title="Image work from another project"
      work={work}
      counts={[
        [work.examined, "images examined"],
        [work.edited, "edited"],
        [work.applied, "applied"],
      ]}
      kept={["findings", "selected and edited images", "reviews"]}
      noun="images"
      next="Copy image tasks again to continue them: tasks copied in the other project aren't accepted here."
      left={`Edited copies are kept and found again by the next scan.${work.applied ? " Applied images stay in the game but can't be restored or added to patch ZIPs here." : ""}`}
      adopt={
        <ActionControl
          label="Use saved progress"
          variant={work.blocked ? "default" : "primary"}
          disabled={action.busy || !!work.blocked}
          {...feedback("adopt")}
          onClick={() => choose("adopt")}
        />
      }
      startOver={
        <ActionControl
          label="Start over"
          disabled={action.busy}
          {...feedback("start_over")}
          onClick={() => choose("start_over")}
        />
      }
    />
  );
}

function Tile({
  asset,
  selected,
  highlighted,
  size,
  queue,
  note,
  onPick,
  onMenu,
  onKeyDown,
  onCompare,
}: {
  asset: ImageAsset;
  /** Ticked: in the list to translate. */
  selected: boolean;
  /** Among the images the right-click menu acts on. */
  highlighted: boolean;
  size: number;
  queue: ThumbnailQueue;
  /** The image's revision note, until a report answers it. */
  note: string;
  /** Highlights the image with the click's modifiers; `checkbox` ticks it. */
  onPick: (event: Modifiers, checkbox?: boolean) => void;
  /** Opens the right-click menu at a point, `held` while its button is down. */
  onMenu: (at: { x: number; y: number; held: boolean }) => void;
  onKeyDown: (event: KeyboardEvent) => void;
  onCompare: () => void;
}) {
  const { target } = useLanguages();
  const pixels = useThumbnail(queue, asset, size);
  const display = imageDisplay(asset, selected);
  // Of the images not started, recommended ones and editable copies are the
  // ones to work on next, so their mark takes the accent.
  const next =
    display === "not_started" &&
    (asset.classification === "recommended" || asset.editable);
  // Keys continue from the image last clicked, Shift-clicked ones included.
  const focus = (event: ReactMouseEvent<HTMLElement>) => {
    const input = event.currentTarget.querySelector("input");
    if (input) focusItem(input, "pointer");
  };
  // A click anywhere on the tile highlights the image as a file manager
  // does, and its checkbox ticks it and takes the keyboard from there; only
  // the eye opens Compare.
  return (
    <article
      className="image-tile"
      data-selected={selected}
      data-highlighted={highlighted}
      data-state={asset.state}
      onMouseDown={(event) => {
        if (event.shiftKey) event.preventDefault();
      }}
      onClick={(event) => {
        focus(event);
        onPick(event);
      }}
      onContextMenu={(event) => {
        event.preventDefault();
        focus(event);
        onMenu({
          x: event.clientX,
          y: event.clientY,
          held: event.buttons !== 0,
        });
      }}
      onKeyDown={onKeyDown}
    >
      <label
        className="image-tile-select"
        onClick={(event) => {
          event.stopPropagation();
          focus(event);
        }}
      >
        <input
          aria-label={`Select ${asset.filename}`}
          type="checkbox"
          checked={selected}
          onChange={(event) => onPick(event.nativeEvent as MouseEvent, true)}
        />
      </label>
      <div
        className="image-tile-preview"
        // Encryption is supported throughout; it is noted, not marked, since a
        // game encrypts all of its images or none.
        title={[
          asset.path,
          `${imageStatus(asset, selected, target)}${asset.encrypted ? " · Encrypted" : ""}`,
          imageSkipNote(asset, selected),
        ]
          .filter(Boolean)
          .join("\n")}
      >
        {pixels ? (
          <img
            src={pixels.url}
            alt=""
            width={pixels.width}
            height={pixels.height}
          />
        ) : (
          <ImageIcon size={24} aria-hidden="true" />
        )}
        <span
          className="image-tile-status"
          role="img"
          data-next={next || undefined}
          aria-label={imageStatus(asset, selected, target)}
        >
          <StatusIcon status={displayMarks[display]} size={14} />
        </span>
        {note && (
          <span
            className="image-tile-note"
            role="img"
            aria-label="Revision note"
            title={`Revision note: ${note}`}
          >
            <MessageSquareText size={14} aria-hidden="true" />
          </span>
        )}
      </div>
      <div className="image-tile-footer">
        <FileName
          className="image-tile-name"
          name={asset.filename}
          title={asset.path}
        />
        <Button
          variant="quiet"
          className="image-tile-compare"
          aria-label={`Compare ${asset.filename}`}
          title={`Compare ${asset.filename}`}
          onKeyDown={(event) => event.stopPropagation()}
          onClick={(event) => {
            event.stopPropagation();
            onCompare();
          }}
        >
          <Eye size={14} aria-hidden="true" />
        </Button>
      </div>
    </article>
  );
}

function Manager({
  projectId,
  onOpenEditor,
  initial,
  observed,
  applyControl,
  footer: host,
  notice,
}: ImageManagerProps & {
  initial: ImageManagerState;
  /** What the choice made for another project's saved work did. */
  notice: string;
}) {
  const [listRevision, setListRevision] = useState(0);
  const [compare, setCompare] = useState<ImageAsset | null>(null);
  const [preview, setPreview] = useState<ImagePreview | null>(null);
  const [folderDialog, setFolderDialog] = useState(false);
  const [imageRoot, setImageRoot] = useState(initial.profile.imageRoot || "");
  const action = useAction();
  const draft = useDraft<ImageDraft>("images:" + projectId, {
    autosave: true,
    initial: { saved: imageDraft(initial) },
    report: action.report,
    // Saved choices leave the grid as it is; useImageGrid recounts the
    // selected images its filters hide.
    persist: async (value) => {
      const saved = images.latest();
      const changes = draftChanges(imageDraft(saved), value);
      if (Object.keys(changes).length)
        images.set(await imagesApi.update(projectId, saved.revision, changes));
    },
  });
  const images = useObserved(
    observed?.projectId === projectId ? observed : null,
    initial,
    {
      hold: draft.dirty || action.busy,
      // Unsaved choices keep their revision; progress and folders stay live.
      merge: (current, next) => ({
        ...current,
        counts: next.counts,
        job: next.job,
        folders: next.folders,
        warnings: next.warnings,
      }),
      onAdopt: (next, previous) => {
        if (next.revision !== previous.revision)
          draft.session.adopt(imageDraft(next));
      },
    },
  );
  const state = images.value;
  const editingTask = useHandoff("image_editing");
  const discoveryTask = useHandoff("image_discovery");
  // A dismissed task no longer waits for its report, and a task copied again
  // waits for a newer one.
  const flow = imageFlow(state, {
    investigation:
      (state.discovery.status === "awaiting_results" &&
        !discoveryTask.dismissed) ||
      discoveryTask.waiting,
    translation:
      (state.editing.status === "awaiting_results" && !editingTask.dismissed) ||
      editingTask.waiting,
  });
  // A step's result stays with the step it leads to, such as Restore
  // originals' with Apply: a notice from a step that has passed is not shown
  // under the grid. An empty step takes the step once the result is in.
  const [actedIn, setActedIn] = useState<ImageStep | "">(flow.step);
  if (actedIn === "" && !action.busy) setActedIn(flow.step);
  // Inventory and report changes reload the visible page and comparison.
  useOnChange(
    JSON.stringify([
      state.inventoryRevision,
      state.observationRevision,
      state.counts.indexed,
      state.editing.lastReport,
      state.discovery.lastReport,
    ]),
    () => setListRevision((value) => value + 1),
  );
  const value = draft.value || imageDraft(state);
  const reportCompare = useEffectEvent((error: unknown) =>
    action.report(error, "compare"),
  );
  useEffect(() => {
    if (!value.view.currentImage) return;
    let alive = true;
    void imagesApi
      .list(
        projectId,
        { asset_id: value.view.currentImage, limit: 1 },
        () => alive,
      )
      .then((result) => {
        if (alive && result.items[0]) setCompare(result.items[0]);
      })
      .catch((error: unknown) => {
        if (alive) reportCompare(error);
      });
    return () => {
      alive = false;
    };
  }, [projectId, value.view.currentImage, listRevision]);
  const selection = useMemo(() => new Set(value.selection), [value.selection]);
  const queue = useMemo(
    () =>
      new ThumbnailQueue((asset, size, current) =>
        imagesApi.pixels(
          projectId,
          asset.id,
          asset.candidateHash ? "candidate" : "source",
          size,
          current,
        ),
      ),
    [projectId],
  );
  useEffect(() => () => queue.dispose(), [queue]);
  const viewport = useRef<HTMLDivElement>(null);
  const [dimensions, setDimensions] = useState({ width: 1000, height: 600 });
  const [scroll, setScroll] = useState(value.view.scroll);
  const savedScroll = useEffectEvent(() => value.view.scroll);
  useLayoutEffect(() => {
    const element = viewport.current;
    if (!element) return;
    element.scrollTop = savedScroll();
    const observer = new ResizeObserver(([entry]) =>
      setDimensions({
        width: entry.contentRect.width,
        height: entry.contentRect.height,
      }),
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const columns = Math.max(
    1,
    Math.floor((dimensions.width - 16) / (value.view.tileSize + 8)),
  );
  const rowHeight = Math.round(value.view.tileSize * 0.68) + 32;
  // Thumbnails match the screen's pixel density, with room for columns that
  // stretch past the chosen size; steps of 16 keep cached sizes shared.
  const thumbnailSize =
    Math.ceil((value.view.tileSize * devicePixelRatio * 1.25) / 16) * 16;
  const [total, setTotal] = useState(state.counts.indexed);
  const range = virtualRows(
    total,
    columns,
    rowHeight,
    scroll,
    dimensions.height,
  );
  // The images whose revision notes are saved, which the Notes view lists.
  const savedNotes = useMemo(
    () =>
      Object.keys(state.notes || {})
        .sort()
        .join("\n"),
    [state.notes],
  );
  const grid = useImageGrid(
    projectId,
    value.view,
    state.inventoryRevision,
    listRevision,
    state.selection,
    flow.applied,
    savedNotes,
    range.start,
    range.end,
  );
  useOnChange(grid.total, setTotal);
  // Thumbnails near the screen load while nothing on screen waits, nearest
  // first, so scrolling and the viewer find them ready.
  // The plan moves a screen at a time rather than on every row scrolled.
  const screen = Math.max(range.end - range.start, 1);
  const planFrom = Math.floor(range.start / screen) * screen;
  const planned = useMemo(
    () => aroundScreen(grid.listed, planFrom, planFrom + screen),
    [grid.listed, planFrom, screen],
  );
  useEffect(
    () => queue.prefetch(planned, thumbnailSize),
    [queue, planned, thumbnailSize],
  );
  // Shift ranges start from the last image clicked without Shift in this view.
  const view = JSON.stringify([
    value.view.query,
    value.view.status,
    value.view.folder,
    value.view.showSelected,
  ]);
  const anchor = useRef<{ id: string; index: number; view: string }>(null);
  const picks = useRef(0);
  const [pickNotice, setPickNotice] = useState("");
  // The viewer shows the image last clicked or moved to. A drawn tile hands
  // over its image; otherwise, and after each reload, it is read by its id.
  const viewedId = value.view.viewedImage || "";
  const [viewed, setViewed] = useState<{
    id: string;
    revision: number;
    asset: ImageAsset | null;
  }>();
  useEffect(() => {
    if (
      !viewedId ||
      (viewed?.id === viewedId && viewed.revision === listRevision)
    )
      return;
    let alive = true;
    void imagesApi
      .list(projectId, { asset_id: viewedId, limit: 1 }, () => alive)
      .then(
        (result) => {
          if (alive)
            setViewed({
              id: viewedId,
              revision: listRevision,
              asset: result.items[0] ?? null,
            });
        },
        // The grid's own reads report a failing list.
        () => {},
      );
    return () => {
      alive = false;
    };
  }, [projectId, viewedId, listRevision, viewed]);
  const viewedAsset =
    (viewedId &&
      (grid.items.find(({ asset }) => asset.id === viewedId)?.asset ??
        (viewed?.id === viewedId ? viewed.asset : null))) ||
    null;
  const showInViewer = (index: number, id: string) => {
    const asset = grid.items.find((item) => item.index === index)?.asset;
    if (asset?.id === id) setViewed({ id, revision: listRevision, asset });
  };
  // The highlight is what the right-click menu acts on, apart from the
  // ticks that make the list to translate. It belongs to the view it was
  // made in.
  const [highlight, setHighlight] = useState<readonly string[]>([]);
  const highlighted = useMemo(() => new Set(highlight), [highlight]);
  useOnChange(view, () => setHighlight([]));
  /**
   * A click previews its image and highlights it, Ctrl/Cmd adds or removes
   * one, and Shift highlights the run from the image last clicked. Only the
   * tick box and Space tick or untick, Shift on them ticking the run, so
   * looking at or highlighting images never changes the list to translate.
   */
  const pick = (index: number, event: Modifiers, checkbox = false) => {
    const gesture = checkbox
      ? event.shiftKey
        ? "add-range"
        : "toggle"
      : selectionGesture(event);
    const from =
      anchor.current?.view === view &&
      (gesture === "range" || gesture === "add-range")
        ? anchor.current
        : null;
    const first = Math.min(index, from?.index ?? index);
    const ticket = ++picks.current;
    const finish = (ids: string[]) => {
      const target = ids[index - first];
      if (ticket !== picks.current || !target) return;
      const start = from && ids.includes(from.id) ? from.id : null;
      anchor.current = start ? from : { id: target, index, view };
      showInViewer(index, target);
      const chosen = (current: readonly string[]) =>
        selectItem(current, ids, target, gesture, start).selected;
      if (!checkbox) setHighlight(chosen);
      draft.session.edit((current) => ({
        ...current,
        ...(checkbox && { selection: chosen(current.selection) }),
        view: { ...current.view, viewedImage: target },
      }));
      setPickNotice(
        checkbox && start ? "Ticked these images to translate." : "",
      );
    };
    const ids = grid.ids(first, Math.max(index, from?.index ?? index));
    if (Array.isArray(ids)) finish(ids);
    else
      void ids.then(finish, (error: unknown) => {
        if (ticket === picks.current) action.report(error, "select-range");
      });
  };
  const highlights = useRef(0);
  /** Highlights the images of `runs`, after those of `base`, reading the
   * ids of tiles not drawn. */
  const highlightRuns = (
    runs: { first: number; last: number }[],
    base: readonly string[] = [],
  ) => {
    const ticket = ++highlights.current;
    const first = runs[0]?.first ?? 0;
    const last = runs.at(-1)?.last ?? -1;
    const finish = (ids: string[]) => {
      if (ticket !== highlights.current) return;
      setHighlight([
        ...new Set([
          ...base,
          ...runs.flatMap((run) =>
            ids.slice(run.first - first, run.last - first + 1),
          ),
        ]),
      ]);
    };
    if (last < first) return finish([]);
    const ids = grid.ids(first, last);
    if (Array.isArray(ids)) finish(ids);
    else
      void ids.then(finish, (error: unknown) => {
        if (ticket === highlights.current) action.report(error, "select-range");
      });
  };
  // A drag from the space around the tiles draws a box that highlights the
  // images it touches, after the highlight it started with when Ctrl/Cmd is
  // held; a click there without a drag clears the highlight.
  const [box, setBox] = useState<{
    left: number;
    top: number;
    width: number;
    height: number;
  } | null>(null);
  const boxDrag = useRef<{
    x: number;
    y: number;
    clientX: number;
    clientY: number;
    base: readonly string[];
    moved: boolean;
  }>(null);
  const gridSpace = () =>
    viewport.current?.querySelector<HTMLElement>(".image-grid-space") ?? null;
  const dragBox = (clientX: number, clientY: number) => {
    const drag = boxDrag.current;
    const space = gridSpace();
    if (!drag || !space) return;
    drag.clientX = clientX;
    drag.clientY = clientY;
    const rect = space.getBoundingClientRect();
    const x = clientX - rect.left;
    const y = clientY - rect.top;
    if (!drag.moved && Math.hypot(x - drag.x, y - drag.y) < 4) return;
    drag.moved = true;
    const clamp = (value: number, most: number) =>
      Math.max(0, Math.min(value, most));
    const left = clamp(Math.min(x, drag.x), space.clientWidth);
    const right = clamp(Math.max(x, drag.x), space.clientWidth);
    const top = clamp(Math.min(y, drag.y), space.clientHeight);
    const bottom = clamp(Math.max(y, drag.y), space.clientHeight);
    setBox({ left, top, width: right - left, height: bottom - top });
    const tiles = space.querySelector(".image-grid");
    highlightRuns(
      boxedTiles(
        { left, top, right, bottom },
        {
          total: grid.total,
          columns,
          rowHeight,
          width: space.clientWidth,
          gap: tiles ? parseFloat(getComputedStyle(tiles).columnGap) || 0 : 0,
        },
      ),
      drag.base,
    );
  };
  const startBox = (event: ReactPointerEvent<HTMLDivElement>) => {
    const element = event.currentTarget;
    const target = event.target as HTMLElement;
    const rect = element.getBoundingClientRect();
    const space = gridSpace();
    if (
      event.button !== 0 ||
      !space ||
      grid.standIn ||
      target.closest(".image-tile, button, a, input") ||
      // The scrollbars are the viewport's own.
      event.clientX >= rect.left + element.clientLeft + element.clientWidth ||
      event.clientY >= rect.top + element.clientTop + element.clientHeight
    )
      return;
    event.preventDefault();
    element.focus({ preventScroll: true });
    element.setPointerCapture(event.pointerId);
    const origin = space.getBoundingClientRect();
    boxDrag.current = {
      x: event.clientX - origin.left,
      y: event.clientY - origin.top,
      clientX: event.clientX,
      clientY: event.clientY,
      base: event.ctrlKey || event.metaKey ? highlight : [],
      moved: false,
    };
  };
  const moveBox = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (!boxDrag.current) return;
    // Past the top or bottom edge the grid scrolls toward the pointer.
    const element = event.currentTarget;
    const rect = element.getBoundingClientRect();
    if (event.clientY < rect.top)
      element.scrollTop -= Math.min(40, rect.top - event.clientY);
    else if (event.clientY > rect.bottom)
      element.scrollTop += Math.min(40, event.clientY - rect.bottom);
    dragBox(event.clientX, event.clientY);
  };
  const endBox = () => {
    const drag = boxDrag.current;
    if (!drag) return;
    boxDrag.current = null;
    setBox(null);
    if (!drag.moved && !drag.base.length) {
      ++highlights.current;
      setHighlight([]);
    }
  };
  const [menu, setMenu] = useState<{
    at: { x: number; y: number; held?: boolean };
    ids: readonly string[];
  } | null>(null);
  /** Opens the right-click menu for the highlight. As in a file manager, an
   * image outside it is highlighted alone first. */
  const openMenu = (
    index: number,
    at: { x: number; y: number; held?: boolean },
  ) => {
    const id = grid.items.find((item) => item.index === index)?.asset.id;
    if (!id) return;
    if (highlighted.has(id)) {
      setMenu({ at, ids: highlight });
      return;
    }
    ++highlights.current;
    setHighlight([id]);
    anchor.current = { id, index, view };
    showInViewer(index, id);
    changeView({ viewedImage: id });
    setMenu({ at, ids: [id] });
  };
  const tickImages = (ids: readonly string[], tick: boolean) => {
    const chosen = new Set(ids);
    draft.session.edit((current) => ({
      ...current,
      selection: tick
        ? [...new Set([...current.selection, ...ids])]
        : current.selection.filter((id) => !chosen.has(id)),
    }));
  };
  const [revising, setRevising] = useState<{
    ids: readonly string[];
    text: string;
  } | null>(null);
  // A key can move to a tile that is not drawn yet; it takes focus on arrival.
  const pendingFocus = useRef<{ index: number; view: string }>(null);
  const focusTile = (index: number) => {
    const element = viewport.current;
    if (!element) return;
    const space = element.querySelector<HTMLElement>(".image-grid-space");
    const top =
      (space?.offsetTop ?? 0) + Math.floor(index / columns) * rowHeight;
    if (top < element.scrollTop) element.scrollTop = top;
    else if (top + rowHeight > element.scrollTop + element.clientHeight)
      element.scrollTop = top + rowHeight - element.clientHeight;
    const input = element.querySelector<HTMLInputElement>(
      `[data-tile-index="${index}"] input`,
    );
    if (input) focusItem(input, "key");
    pendingFocus.current = input ? null : { index, view };
  };
  const tileKeyDown = (event: KeyboardEvent, index: number) => {
    const additive = event.ctrlKey || event.metaKey;
    if (additive && event.key.toLowerCase() === "a") {
      event.preventDefault();
      highlightRuns([{ first: 0, last: grid.total - 1 }]);
      return;
    }
    if (
      event.key === "ContextMenu" ||
      (event.shiftKey && event.key === "F10")
    ) {
      event.preventDefault();
      const box = (event.target as HTMLElement).getBoundingClientRect();
      openMenu(index, { x: box.left, y: box.bottom });
      return;
    }
    if (event.key === " ") {
      event.preventDefault();
      pick(index, event, true);
      return;
    }
    const next = gridStep(event.key, index, columns, grid.total);
    if (next === null) return;
    event.preventDefault();
    focusTile(next);
    // Arrows move the preview and highlight; Shift highlights the images
    // they pass.
    pick(
      next,
      event.shiftKey
        ? event
        : { shiftKey: false, ctrlKey: false, metaKey: false },
    );
  };
  const changeView = (patch: Partial<ImageDraft["view"]>, reset = false) => {
    if (reset) {
      setScroll(0);
      if (viewport.current) viewport.current.scrollTop = 0;
    }
    draft.session.edit((current) => ({
      ...current,
      view: { ...current.view, ...patch, ...(reset ? { scroll: 0 } : {}) },
    }));
  };
  // Edits made while a reply is on its way keep applying on top of it.
  const rebase = (
    before: ImageDraft,
    current: ImageDraft,
    result: { saved: ImageDraft },
  ) => rebaseImageDraft(before, current, result.saved);
  const perform = async (
    name: string,
    options: Record<string, unknown> = {},
    notice = "",
  ) => {
    setActedIn(flow.step);
    // Only a task that reached the clipboard says it was copied.
    let copied = false;
    let message = "";
    const result = await action.run(
      async () => {
        await draft.session.commit(async () => {
          const reply: ImageActionResult = await imagesApi.action(
            projectId,
            name,
            options,
          );
          images.set(reply.state);
          setListRevision((value) => value + 1);
          message = reply.message || "";
          if (reply.text) {
            await window.dazedtl.copyText(reply.text);
            copied = true;
          }
          if (reply.preview) setPreview(reply.preview);
          if (name === "apply" || name === "restore") setPreview(null);
          return { saved: imageDraft(reply.state) };
        }, rebase);
      },
      notice,
      name,
    );
    if (result.ok) setActedIn("");
    if (result.ok && copied)
      action.succeed(
        `Copied. Paste it into your coding assistant.${message ? ` ${message}` : ""}`,
        name,
      );
    else if (result.ok && message) action.succeed(message, name);
  };
  // A project's first visit indexes its images once. What opened the
  // manager, such as setting earlier work aside, reports as its result.
  const opened = useEffectEvent(() => {
    if (
      state.profile.supported &&
      !state.inventoryRevision &&
      !state.counts.indexed &&
      !state.job
    )
      void perform("scan", {}, notice);
    else if (notice) action.succeed(notice, "opened");
  });
  const initialScan = useRef(false);
  useEffect(() => {
    if (initialScan.current) return;
    initialScan.current = true;
    opened();
  }, []);
  const saveFolder = () =>
    action.run(
      async () => {
        await draft.session.commit(async () => {
          images.set(
            await imagesApi.update(projectId, images.latest().revision, {
              imageRoot: imageRoot.trim(),
            }),
          );
          const reply = await imagesApi.action(projectId, "scan");
          images.set(reply.state);
          setListRevision((value) => value + 1);
          setFolderDialog(false);
          return { saved: imageDraft(reply.state) };
        });
      },
      "Image folder saved. Indexing loose images.",
      "image-folder",
    );
  // Select ticks or unticks every image the view shows.
  const tickShown = (mode: "add" | "remove") =>
    void perform("select_matching", {
      query: value.view.query,
      filter: value.view.status,
      folder: value.view.folder,
      selected_only: value.view.showSelected,
      mode,
    });
  const openCompare = (asset: ImageAsset) => {
    setCompare(asset);
    changeView({ currentImage: asset.id });
    action.clear();
  };
  const counts = state.counts;
  const hidden = grid.hidden ?? 0;
  const folderSearch = !!value.view.folder && !!value.view.query.trim();
  // The footer's counts come from the saved list, so only an unsaved tick
  // holds its actions; a scroll, filter or preview saves without a word.
  const listSaving =
    draft.dirty && !sameImages(value.selection, state.selection);
  // A failed save waits for Retry instead of saving.
  const saveFailed = !!action.error && draft.dirty;
  const selectedBlocked = listSaving ? 0 : counts.selectedBlocked || 0;
  const jobRunning =
    !!state.job &&
    ["pending", "running", "stopping"].includes(state.job.status);
  const waiting = flow.waiting.investigation || flow.waiting.translation;
  // While a copied task waits, its report is looked for every few seconds,
  // so results arrive even while DazedTL keeps the focus. A report's
  // recommendations change the saved choices, so the reply replaces the
  // draft the ticks and views read.
  const pickUp = useEffectEvent(async () => {
    if (action.busy || draft.dirty) return;
    try {
      await draft.session.commit(async () => {
        const reply = (await imagesApi.action(projectId, "pickup")).state;
        images.set(reply);
        return { saved: imageDraft(reply) };
      }, rebase);
    } catch {
      // Returning to the window checks again; a rejected report shows on the
      // task panel.
    }
  });
  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(() => void pickUp(), REPORT_CHECK_MS);
    return () => clearInterval(timer);
  }, [waiting]);
  const copiedAt =
    (flow.waiting.translation && state.editing.copiedAt) ||
    (flow.waiting.investigation && state.discovery.copiedAt) ||
    "";
  // A report found on returning to the window and rejected says why first.
  const rejected = state.editing.rejected || state.discovery.rejected || "";
  const imageCount = (count: number) => plural(count, "image");
  const cardState: AssistantTaskState = rejected
    ? "blocked"
    : waiting
      ? "waiting"
      : flow.step === "choose"
        ? "needs_review"
        : flow.step === "apply"
          ? flow.ready
            ? "ready"
            : "needs_review"
          : flow.step === "done"
            ? counts.applied
              ? "applied"
              : "done"
            : "not_started";
  const description = rejected
    ? rejected
    : flow.step === "investigate"
      ? flow.waiting.investigation
        ? `${
            state.discovery.scope === "all"
              ? "Your assistant is examining every image again. Its recommendations replace your list as it saves them."
              : "Your assistant is examining the images. The ones it recommends are ticked to translate as it saves them."
          } Choose images myself stops it and keeps what it found.`
        : "Your assistant examines the game's images and recommends the ones with text players read. To skip it, tick the images to translate yourself."
      : flow.step === "choose"
        ? flow.listed
          ? `${imageCount(flow.listed)} to translate. Untick any to leave out, or tick other images to add them.`
          : "Tick the images to translate, then copy the translation task."
        : flow.step === "translate"
          ? flow.waiting.translation
            ? `Your assistant is translating ${imageCount(flow.translating)}. Results appear on ${flow.translating === 1 ? "it" : "them"} as it saves them.`
            : `${imageCount(flow.untranslated)} in your list ${flow.untranslated === 1 ? "isn't" : "aren't"} translated yet. Copy the translation task to continue.`
          : flow.step === "apply"
            ? `${flow.ready ? `${imageCount(flow.ready)} translated. ` : ""}Look ${flow.ready + flow.review === 1 ? "it" : "them"} over, Compare shows before and after, and tell your assistant about anything to redo.`
            : counts.applied
              ? `${imageCount(counts.applied)} ${counts.applied === 1 ? "is" : "are"} in the game. ${
                  flow.untranslated > 0
                    ? `${flow.untranslated.toLocaleString()} more ${flow.untranslated === 1 ? "image in your list isn't" : "images in your list aren't"} translated; copy the translation task to translate ${flow.untranslated === 1 ? "it" : "them"} too.`
                    : counts.applied === 1
                      ? "Later tasks skip it unless the game's image changes."
                      : "Later tasks skip them unless the game's images change."
                }`
              : counts.recommended || counts.uncertain
                ? "Nothing is ticked to translate. Tick images to translate them."
                : "Your assistant found no image text to translate.";
  const reportIssues = [
    ...(state.discovery.errors || []),
    ...(state.editing.errors || []),
    ...state.warnings,
  ];
  // Revision notes save with the list, so they survive closing Compare,
  // leaving Images and restarting; a report that answers one removes it.
  const notes = value.notes;
  // The noted images the list holds, as the revision task sends them.
  const noted = counts.noted;
  // A note is with the assistant while the task that sent it waits and the
  // note is as it sent it.
  const sentAt = (id: string) => {
    const note = state.notes?.[id];
    return note?.sentIn === state.editing.requestId && note?.text === notes[id]
      ? note?.sentAt
      : undefined;
  };
  const writeNotes = (ids: readonly string[], text: string) => {
    const chosen = new Set(ids);
    draft.session.edit((current) => ({
      ...current,
      notes: Object.fromEntries([
        ...Object.entries(current.notes).filter(([key]) => !chosen.has(key)),
        ...(text ? ids.map((id) => [id, text]) : []),
      ]),
    }));
  };
  const writeNote = (id: string, text: string) => writeNotes([id], text);
  const activeCompare =
    compare &&
    (grid.items.find(({ asset }) => asset.id === compare.id)?.asset || compare);
  const owned = useOwnedFeedback(action.key);
  const step = (key: string, pendingText: string) => ({
    feedbackKey: key,
    pending: action.busy && action.key === key,
    pendingText,
    error: action.key === key ? action.error : "",
    notice: action.key === key ? action.notice : "",
    onClick: () => void perform(key),
  });
  const busy = action.busy || jobRunning;
  // The grid's views, from the list to translate to every image. Applied
  // images stay ticked, so the steps still count them, but leave the list's
  // view for Applied.
  const views = {
    list: { showSelected: true, status: "not_applied" },
    backgroundLettering: {
      showSelected: false,
      status: "background_lettering",
    },
    uncertain: { showSelected: false, status: "uncertain" },
    ready: { showSelected: false, status: "ready" },
    applied: { showSelected: false, status: "applied" },
    noted: { showSelected: false, status: "noted" },
    all: { showSelected: false, status: "all" },
  } as const;
  type GridView = keyof typeof views | "";
  const shown: GridView = value.view.showSelected
    ? value.view.status === "not_applied"
      ? "list"
      : ""
    : (
        [
          "backgroundLettering",
          "uncertain",
          "ready",
          "applied",
          "noted",
          "all",
        ] as const
      ).find((key) => views[key].status === value.view.status) || "";
  // An empty list view, unless a folder or search hides its images, has
  // nothing left to translate, and an empty Notes view no notes waiting.
  const unfiltered = !value.view.folder && !value.view.query.trim();
  const listDone = shown === "list" && unfiltered;
  const notesDone = shown === "noted" && unfiltered;
  // Before the assistant examined the images, an empty list waits for the
  // investigation, and once the user stopped it, for their ticks, rather than
  // having nothing left.
  const unexamined = listDone && flow.unexamined;
  const unticked = listDone && flow.unticked;
  // Which views show follows the whole game, so the switch keeps its shape;
  // their numbers follow the folder and search, as the grid does.
  const scoped = grid.views;
  const viewOptions: {
    value: Exclude<GridView, "">;
    label: string;
    /** The whole game's count, the most a folder or search leaves. */
    whole: number;
  }[] = [
    {
      value: "list",
      // The user's own ticks are not recommendations; once the assistant
      // examined images, the list holds its recommendations.
      label: counts.examined ? "Recommended" : "To translate",
      whole: flow.listed - flow.applied,
    },
    // Found and left out like sound effects, but easy to tick from here.
    {
      value: "backgroundLettering",
      label: "Background lettering",
      whole: counts.backgroundLettering,
    },
    { value: "uncertain", label: "Unsure", whole: counts.uncertain },
    { value: "ready", label: "Translated", whole: counts.ready },
    { value: "applied", label: "Applied", whole: counts.applied },
    { value: "noted", label: "Notes", whole: noted },
    { value: "all", label: "All images", whole: counts.indexed },
  ];
  const editText = () =>
    void action.run(
      async () => {
        await draft.session.flush();
        // The editor works on editable copies; images in the list without
        // one get it first, as the translation task does.
        const listed = async () => {
          const rows: ImageAsset[] = [];
          for (let offset = 0, total = 1; offset < total; offset += 500) {
            const page = await imagesApi.list(projectId, {
              selected_only: true,
              offset,
              limit: 500,
            });
            total = page.total;
            rows.push(...page.items);
          }
          return rows;
        };
        let rows = await listed();
        const missing = rows.filter((row) => !row.editable);
        if (missing.length) {
          const reply = await imagesApi.action(projectId, "prepare", {
            asset_ids: missing.map((row) => row.id),
          });
          images.set(reply.state);
          rows = await listed();
        }
        const editable = rows.filter((row) => row.editable);
        if (!editable.length)
          throw new Error("These images can't be edited; Blocked lists why.");
        onOpenEditor(editable.map((row) => row.id));
      },
      "",
      "edit_text",
    );
  const moreMenu = (
    <Menu
      trigger={
        <>
          <MoreHorizontal size={16} aria-hidden="true" />
          More
        </>
      }
      label="Image tools and recovery"
      aria-label="Image tools and recovery"
      disabled={action.busy}
    >
      {flow.step !== "investigate" && !!counts.notExamined && (
        <MenuItem
          disabled={jobRunning}
          onSelect={() =>
            void perform("discovery_task", { scope: "remaining" })
          }
        >
          Investigate the {imageCount(counts.notExamined)} not examined
        </MenuItem>
      )}
      {flow.step !== "investigate" && !!counts.examined && (
        <MenuItem
          disabled={jobRunning}
          onSelect={() => void perform("discovery_task", { scope: "all" })}
        >
          Investigate all images again
        </MenuItem>
      )}
      <MenuItem disabled={!value.selection.length} onSelect={editText}>
        Edit text…
      </MenuItem>
      <MenuItem onSelect={() => perform("scan")}>Scan for new images</MenuItem>
      {state.profile.id === "generic" && (
        <MenuItem
          onSelect={() => {
            setImageRoot(state.profile.imageRoot || "");
            setFolderDialog(true);
          }}
        >
          Choose image folder…
        </MenuItem>
      )}
      <MenuSeparator />
      <MenuItem
        disabled={!flow.applied}
        onSelect={() => perform("preview_restore")}
      >
        Restore originals…
      </MenuItem>
    </Menu>
  );
  // An edited copy waiting for review, such as after Restore originals,
  // is translated but not yet ready.
  const applyReason = flow.ready
    ? ""
    : flow.review
      ? `Compare the edited ${flow.review === 1 ? "copy" : "copies"}, then mark ${flow.review === 1 ? "it" : "them"} reviewed.`
      : "No image in your list is translated yet.";
  // One button leads: the current step's, or Continue once Images is done.
  const translating =
    flow.step === "choose" ||
    flow.step === "translate" ||
    ((flow.step === "apply" || flow.step === "done") && flow.untranslated > 0);
  const footer = (
    <ActionBar
      feedback={
        <div className="image-footer-context">
          {host.back}
          {listSaving && !saveFailed && <span>Saving choices…</span>}
          {!!selectedBlocked && (
            <Button
              variant="link"
              onClick={() =>
                changeView({ status: "blocked", showSelected: true }, true)
              }
            >
              {selectedBlocked.toLocaleString()} blocked
            </Button>
          )}
        </div>
      }
    >
      {moreMenu}
      {flow.stoppable && (
        <ActionControl
          label="Choose images myself"
          disabled={busy}
          {...step("stop_investigation", "Stopping…")}
        />
      )}
      {flow.step === "investigate" && (
        <ActionControl
          label="Copy investigation task"
          variant={flow.waiting.investigation ? "default" : "primary"}
          disabled={busy || !counts.indexed}
          disabledReason={counts.indexed ? "" : "Index the images first."}
          {...step("discovery_task", "Copying…")}
          // While a task waits, copying it again hands out the same task.
          onClick={() =>
            void perform("discovery_task", {
              scope: flow.waiting.investigation
                ? state.discovery.scope || "remaining"
                : "remaining",
            })
          }
        />
      )}
      {translating && (
        <ActionControl
          label={`Copy translation task${flow.toTranslate ? ` (${flow.toTranslate.toLocaleString()})` : ""}`}
          variant={
            flow.step === "choose" ||
            (flow.step === "translate" && !flow.waiting.translation)
              ? "primary"
              : "default"
          }
          disabled={busy || listSaving || !flow.toTranslate}
          disabledReason={
            flow.toTranslate
              ? ""
              : !flow.listed
                ? "Tick the images to translate first."
                : counts.selectedSkipped
                  ? "The translation skipped every image left in your list. Open one in Compare images to mark it reviewed or copy a revision task for it."
                  : "Every image in your list is already in the game."
          }
          {...step("edit_task", "Copying…")}
        />
      )}
      {noted > 0 && (
        <ActionControl
          label={`Copy revision task (${noted.toLocaleString()})`}
          disabled={busy}
          {...step("revision_task", "Copying…")}
          // Every image with a note waiting, in one task.
          onClick={() => void perform("revision_task", { noted: true })}
        />
      )}
      {(flow.ready > 0 || flow.step === "apply") &&
        (applyControl ? (
          applyControl({
            ready: flow.ready,
            primary: flow.step === "apply",
            blocked: busy || listSaving,
            reason: applyReason,
          })
        ) : (
          <ActionControl
            label={`Apply to game${flow.ready ? ` (${flow.ready.toLocaleString()})` : ""}`}
            variant={flow.step === "apply" ? "primary" : "default"}
            disabled={busy || listSaving || !flow.ready}
            disabledReason={applyReason}
            {...step("preview_apply", "Preparing review…")}
            onClick={() => void perform("preview_apply", { ready_only: true })}
          />
        ))}
      {host.next(flow.step === "done" ? "primary" : "quiet")}
    </ActionBar>
  );
  return (
    <section className="image-manager" aria-label="Image Manager">
      {!state.profile.supported && (
        <div className="image-profile-issue">
          <span>
            {state.profile.reason ||
              "Choose a folder containing loose images. Archive extraction is not available in Image Manager."}
          </span>
          <Button
            onClick={() => {
              setImageRoot(state.profile.imageRoot || "");
              setFolderDialog(true);
            }}
          >
            Choose image folder
          </Button>
        </div>
      )}
      {/* The preview fills a column beside the task, toolbar and grid. */}
      <div className="image-manager-body">
        <div className="image-manager-work">
          <AssistantTask
            title="Image translation"
            state={cardState}
            progress={
              waiting && copiedAt
                ? `since ${new Date(copiedAt).toLocaleTimeString([], {
                    hour: "2-digit",
                    minute: "2-digit",
                  })}`
                : undefined
            }
            description={description}
          >
            <StepProgress
              label="Image translation steps"
              steps={imageSteps.map((item) =>
                // One the user stopped to choose the images is left
                // unfinished, and Investigate is done only once images were
                // examined.
                item.id === "investigate" && flow.step !== "investigate"
                  ? flow.stopped
                    ? { ...item, state: "started" as const }
                    : !flow.investigated
                      ? { ...item, state: "next" as const }
                      : item
                  : item,
              )}
              current={
                flow.step === "done"
                  ? imageSteps.length
                  : imageSteps.findIndex((item) => item.id === flow.step)
              }
            />
            {!!flow.review && (
              <Button
                variant="link"
                className="image-task-note"
                onClick={() =>
                  changeView(
                    { status: "needs_review", showSelected: true },
                    true,
                  )
                }
              >
                {imageCount(flow.review)} {flow.review === 1 ? "needs" : "need"}{" "}
                review
              </Button>
            )}
            {noted > 0 && (
              <Button
                variant="link"
                className="image-task-note"
                // Every noted image, whichever folder or search is open.
                onClick={() =>
                  changeView({ ...views.noted, folder: "", query: "" }, true)
                }
              >
                {noted === 1
                  ? "1 image has a revision note"
                  : `${imageCount(noted)} have revision notes`}
              </Button>
            )}
          </AssistantTask>
          <div className="image-browser-toolbar">
            <div className="image-search">
              <Search size={16} aria-hidden="true" />
              <input
                type="search"
                aria-label="Search images"
                placeholder="Search filenames or paths…"
                maxLength={200}
                value={value.view.query}
                onChange={(event) =>
                  changeView({ query: event.target.value }, true)
                }
              />
            </div>
            <Menu
              trigger={
                <>
                  Select
                  <ChevronDown size={14} aria-hidden="true" />
                </>
              }
              label="Tick images"
              align="start"
              disabled={action.busy}
            >
              <MenuItem onSelect={() => tickShown("add")}>
                Tick all shown ({grid.total.toLocaleString()})
              </MenuItem>
              <MenuItem
                disabled={!value.selection.length}
                onSelect={() => tickShown("remove")}
              >
                Untick all shown
              </MenuItem>
            </Menu>
            <label className="image-size-label">
              Size
              <input
                aria-label="Thumbnail size"
                type="range"
                min={80}
                max={176}
                step={8}
                value={value.view.tileSize}
                onChange={(event) =>
                  changeView({ tileSize: Number(event.target.value) })
                }
              />
            </label>
            <SegmentedControl
              label="Show images"
              className="image-views"
              value={shown}
              options={viewOptions
                .filter(
                  (option) =>
                    option.whole > 0 ||
                    option.value === "all" ||
                    option.value === shown,
                )
                .map((option) => ({
                  value: option.value,
                  label: (
                    <>
                      {option.label}
                      {/* The whole game's count holds the width, so the tabs
                      stay put while folders and searches change counts. */}
                      <span
                        className="image-view-count"
                        data-room={Math.max(
                          option.whole,
                          scoped?.[option.value] ?? 0,
                        ).toLocaleString()}
                      >
                        <span>
                          {(
                            scoped?.[option.value] ?? option.whole
                          ).toLocaleString()}
                        </span>
                      </span>
                    </>
                  ),
                }))}
              onChange={(next) => next && changeView(views[next], true)}
            />
          </div>
          {jobRunning && (
            <div className="image-index-progress" role="status">
              <span>{state.job?.message || "Indexing images…"}</span>
              {state.job?.progress && (
                <progress
                  value={state.job.progress.current}
                  max={state.job.progress.total || 1}
                />
              )}
              <Button
                disabled={action.busy}
                onClick={() => perform("stop_scan")}
              >
                Stop indexing
              </Button>
            </div>
          )}
          <div className="image-browser">
            <ImageFolders
              folders={state.folders}
              indexed={counts.indexed}
              folder={value.view.folder}
              // A folder shows all of its images, as its count says.
              onChoose={(folder) =>
                changeView({ folder, showSelected: false, status: "all" }, true)
              }
            />
            <div
              className="image-grid-viewport"
              ref={viewport}
              onScroll={(event) => {
                const next = event.currentTarget.scrollTop;
                setScroll(next);
                changeView({ scroll: next });
                const drag = boxDrag.current;
                if (drag) dragBox(drag.clientX, drag.clientY);
              }}
              onPointerDown={startBox}
              onPointerMove={moveBox}
              onPointerUp={endBox}
              onPointerCancel={endBox}
              aria-label="Image thumbnails"
              tabIndex={0}
            >
              <Message message={grid.error} />
              {!grid.total && !grid.loading ? (
                <div className="image-grid-empty">
                  <ImageIcon size={30} />
                  <h3>
                    {!counts.indexed
                      ? "No images indexed"
                      : folderSearch
                        ? "No matches in this folder"
                        : unexamined
                          ? counts.examined
                            ? "Some images not examined yet"
                            : "Not examined yet"
                          : unticked
                            ? "No images ticked yet"
                            : listDone
                              ? "Nothing left to translate"
                              : notesDone
                                ? "No revision notes waiting"
                                : "No matching images"}
                  </h3>
                  {/* A search inside a folder looks only there, which the grid
                  alone does not show. */}
                  {(!counts.indexed ||
                    folderSearch ||
                    unexamined ||
                    unticked ||
                    notesDone ||
                    hidden > 0) && (
                    <p>
                      {!counts.indexed
                        ? "Index the image library to begin discovery or choose images yourself."
                        : folderSearch
                          ? `The search looks only in ${value.view.folder}.`
                          : unexamined
                            ? flow.waiting.investigation
                              ? "Your assistant's recommendations appear here as it saves them."
                              : "Your assistant recommends the images to translate once it examines them."
                            : unticked
                              ? "Tick the images to translate in All images."
                              : notesDone
                                ? "A note written in Compare images waits here until your assistant's report answers it."
                                : `${hidden.toLocaleString()} ${hidden === 1 ? "image in your list is" : "images in your list are"} outside this view.`}
                    </p>
                  )}
                  {/* The task's own step offers the investigation. */}
                  {!unexamined && (
                    <Button
                      onClick={() =>
                        !counts.indexed
                          ? perform("scan")
                          : folderSearch
                            ? changeView({ folder: "" }, true)
                            : changeView(
                                {
                                  query: "",
                                  status: "all",
                                  folder: "",
                                  showSelected: false,
                                },
                                true,
                              )
                      }
                    >
                      {!counts.indexed
                        ? "Index images"
                        : folderSearch
                          ? "Search all folders"
                          : listDone || notesDone
                            ? "Show all images"
                            : "Clear filters"}
                    </Button>
                  )}
                </div>
              ) : (
                <div
                  className="image-grid-space"
                  style={{ height: range.height }}
                >
                  {box && (
                    <div
                      className="image-grid-box"
                      aria-hidden="true"
                      style={box}
                    />
                  )}
                  <div
                    className="image-grid"
                    inert={grid.standIn}
                    style={{
                      transform: `translateY(${range.top}px)`,
                      gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
                      gridAutoRows: rowHeight,
                    }}
                  >
                    {grid.items.map(({ asset, index }) => (
                      <div
                        key={asset.id}
                        data-tile-index={index}
                        ref={(cell) => {
                          const target = pendingFocus.current;
                          if (cell && target?.index === index) {
                            pendingFocus.current = null;
                            const input = cell.querySelector("input");
                            if (input && target.view === view)
                              focusItem(input, "key");
                          }
                        }}
                        style={{
                          minWidth: 0,
                          display: "flex",
                          gridRow:
                            Math.floor((index - range.start) / columns) + 1,
                          gridColumn: ((index - range.start) % columns) + 1,
                        }}
                      >
                        <Tile
                          asset={asset}
                          selected={selection.has(asset.id)}
                          highlighted={highlighted.has(asset.id)}
                          size={thumbnailSize}
                          queue={queue}
                          note={notes[asset.id] || ""}
                          onPick={(event, checkbox) =>
                            pick(index, event, checkbox)
                          }
                          onMenu={(at) => openMenu(index, at)}
                          onKeyDown={(event) => tileKeyDown(event, index)}
                          onCompare={() => openCompare(asset)}
                        />
                      </div>
                    ))}
                  </div>
                </div>
              )}
              {grid.loading && (
                <span className="image-grid-loading" role="status">
                  Loading visible images…
                </span>
              )}
              <span className="sr-only" role="status">
                {pickNotice}
              </span>
            </div>
          </div>
          {/* Other results sit between the images and the footer. */}
          <div className="image-action-feedback">
            <Message
              message={owned ? "" : action.error}
              onDismiss={action.clear}
            />
            {saveFailed && (
              <Button
                pending={action.busy}
                onClick={() =>
                  action.run(
                    async () => {
                      // A list changed since, such as by a report's new
                      // ticks, keeps them; the unsaved edits replay on top.
                      const before = imageDraft(images.latest());
                      const saved = await imagesApi.state(projectId);
                      images.set(saved);
                      draft.session.edit((current) =>
                        rebaseImageDraft(before, current, imageDraft(saved)),
                      );
                      await draft.session.flush();
                    },
                    "Choices saved.",
                    "retry-save",
                  )
                }
              >
                Retry saving choices
              </Button>
            )}
            {action.notice && !owned && actedIn === flow.step && (
              <span role="status">{action.notice}</span>
            )}
            {!!reportIssues.length && (
              <details>
                <summary>
                  {reportIssues.length.toLocaleString()} image{" "}
                  {reportIssues.length === 1 ? "issue" : "issues"}
                </summary>
                {reportIssues.slice(0, 50).map((warning, index) => (
                  <p key={index}>{warning}</p>
                ))}
                {reportIssues.length > 50 && (
                  <Button
                    onClick={() =>
                      void action.run(
                        () => window.dazedtl.copyText(reportIssues.join("\n")),
                        "Issue list copied.",
                        "copy-issues",
                      )
                    }
                  >
                    Copy all {reportIssues.length} issues
                  </Button>
                )}
              </details>
            )}
          </div>
        </div>
        <ImageViewer
          projectId={projectId}
          asset={viewedAsset}
          listed={!!viewedAsset && selection.has(viewedAsset.id)}
          queue={queue}
          thumbnailSize={thumbnailSize}
          note={(viewedAsset && notes[viewedAsset.id]) || ""}
          onCompare={openCompare}
        />
      </div>
      <ActionSlot target={host.target}>{footer}</ActionSlot>
      {activeCompare && (
        <ImageCompare
          projectId={projectId}
          asset={activeCompare}
          listed={selection.has(activeCompare.id)}
          note={notes[activeCompare.id] || ""}
          sentAt={sentAt(activeCompare.id)}
          onNote={(text) => writeNote(activeCompare.id, text)}
          busy={action.busy}
          error={action.error}
          notice={action.notice}
          onDismiss={() => {
            setCompare(null);
            changeView({ currentImage: "" });
            action.clear();
          }}
          onAction={perform}
        />
      )}
      {preview && (
        <ImageApply
          preview={preview}
          selected={value.selection.length}
          busy={action.busy}
          error={action.error}
          onDismiss={() => {
            setPreview(null);
            action.clear();
          }}
          onConfirm={() => {
            void perform(
              preview.action.includes("restore") ? "restore" : "apply",
              { token: preview.token },
              preview.action.includes("restore")
                ? "Original images restored."
                : "Reviewed images applied.",
            );
          }}
        />
      )}
      <ContextMenu
        at={menu?.at ?? null}
        label="Highlighted images"
        onClose={() => setMenu(null)}
      >
        {menu && (
          <>
            <MenuItem onSelect={() => tickImages(menu.ids, true)}>
              Tick {imageCount(menu.ids.length)}
            </MenuItem>
            <MenuItem onSelect={() => tickImages(menu.ids, false)}>
              Untick {imageCount(menu.ids.length)}
            </MenuItem>
            <MenuSeparator />
            <MenuItem
              disabled={busy}
              description={`Unticks ${menu.ids.length === 1 ? "it and marks it" : "them and marks them"} Excluded, so later investigations leave ${menu.ids.length === 1 ? "it" : "them"} out.`}
              onSelect={() =>
                void perform("decline", { asset_ids: [...menu.ids] })
              }
            >
              Don't translate
            </MenuItem>
            <MenuItem
              onSelect={() => {
                const texts = new Set(menu.ids.map((id) => notes[id] || ""));
                setRevising({
                  ids: menu.ids,
                  text: texts.size === 1 ? [...texts][0] : "",
                });
              }}
            >
              Revise with a note…
            </MenuItem>
            <MenuItem
              disabled={busy}
              onSelect={() =>
                void perform("discovery_task", {
                  scope: "selected",
                  asset_ids: [...menu.ids],
                })
              }
            >
              Investigate again
            </MenuItem>
          </>
        )}
      </ContextMenu>
      {revising && (
        <Modal
          label={`Revise ${imageCount(revising.ids.length)}`}
          size="sm"
          onDismiss={() => setRevising(null)}
        >
          <DialogHeader
            title={`Revise ${imageCount(revising.ids.length)}`}
            description={`Your assistant gets this note with ${revising.ids.length === 1 ? "the image" : "each image"} when you copy the revision task.`}
          />
          <DialogBody className="image-apply-body">
            <label>
              Revision note
              <textarea
                aria-label="Revision note"
                // The dialog opens to write the note.
                autoFocus
                rows={4}
                maxLength={4000}
                value={revising.text}
                onChange={(event) =>
                  setRevising({ ...revising, text: event.target.value })
                }
              />
            </label>
          </DialogBody>
          <ActionBar feedback={null}>
            <Button onClick={() => setRevising(null)}>Cancel</Button>
            <Button
              variant="primary"
              disabled={!revising.text.trim()}
              onClick={() => {
                writeNotes(revising.ids, revising.text.trim());
                setRevising(null);
              }}
            >
              Save note
            </Button>
          </ActionBar>
        </Modal>
      )}
      {folderDialog && (
        <Modal
          label="Choose loose image folder"
          size="md"
          className="image-apply-modal"
          dismissible={!action.busy}
          onDismiss={() => {
            setFolderDialog(false);
            action.clear();
          }}
        >
          <DialogHeader
            title="Choose loose image folder"
            description="Enter a folder relative to this game's root. Loose PNG, BMP, JPEG, still GIF and KiriKiri TLG images are supported; archives must be extracted separately."
          />
          <DialogBody className="image-apply-body">
            <label>
              Image folder
              <input
                aria-label="Loose image folder"
                value={imageRoot}
                onChange={(event) => setImageRoot(event.target.value)}
                maxLength={2000}
                placeholder="assets/images"
              />
            </label>
            <p className="muted">
              Game root: <PathText path={state.source} wrap />
            </p>
          </DialogBody>
          <ActionBar feedback={<Message message={action.error} />}>
            <Button
              disabled={action.busy}
              onClick={() => {
                setFolderDialog(false);
                action.clear();
              }}
            >
              Cancel
            </Button>
            <Button
              variant="primary"
              disabled={!imageRoot.trim() || jobRunning}
              pending={action.busy && action.key === "image-folder"}
              onClick={saveFolder}
            >
              Save &amp; index images
            </Button>
          </ActionBar>
        </Modal>
      )}
    </section>
  );
}
