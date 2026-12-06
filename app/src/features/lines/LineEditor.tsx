import {
  useEffect,
  useEffectEvent,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type Ref,
} from "react";
import { api } from "../../api/client";
import { messageOf } from "../../api/errors";
import type { LinePart, LinesRow } from "../../api/contracts";
import { useApplication } from "../../app/ApplicationProvider";
import { Button } from "../../ui/Button";
import {
  activeEntry,
  entryKey,
  lineEntry,
  moved,
  pasted,
  savedAtOnce,
  setActiveEntry,
  setLineEntry,
  stillMissing,
  tokens,
  updateDraft,
  watchEntries,
  type LineDraft,
  type Refusal,
} from "./lineEdit";
import { lineNote } from "./linesView";

/**
 * A line's translation where its file can be edited (LinesFiles `editable`):
 * the text, which a click turns into its editor, the mark of a line edited
 * by hand, and what a click on it said, such as why it can't be edited.
 */
/** A message's name box or nameplate, heading its text as the game holds
    it, codes and all. */
export function LineName({ text }: { text: string | null | undefined }) {
  return text ? <span className="lines-name">{text}</span> : null;
}

export function EditableText({
  projectId,
  row,
}: {
  projectId: string;
  row: LinesRow;
}) {
  const key = entryKey(projectId, row.id);
  const entry = useSyncExternalStore(watchEntries, () => lineEntry(key));
  const opening = useRef(false);
  if (entry?.kind === "draft")
    return (
      <Editor
        projectId={projectId}
        entry={key}
        draft={entry}
        handable={row.handable}
      />
    );
  const open = async () => {
    if (opening.current) return;
    opening.current = true;
    try {
      const editor = await api.lines.line(projectId, row.file, row.id);
      setLineEntry(
        key,
        editor.locked
          ? { kind: "note", text: editor.locked, failed: false }
          : {
              kind: "draft",
              editor,
              texts: Object.fromEntries(
                editor.parts.map((part) => [part.id, part.text]),
              ),
              refusal: null,
              saving: null,
              fresh: true,
            },
      );
    } catch (error) {
      setLineEntry(key, {
        kind: "note",
        text: `This line couldn’t be opened. ${messageOf(error)}`,
        failed: true,
      });
    } finally {
      opening.current = false;
    }
  };
  const left = row.reason !== null || row.translation === null;
  const note = lineNote(row);
  return (
    <span className="lines-text">
      <span
        role="button"
        tabIndex={0}
        className={left ? "lines-edit lines-reason" : "lines-edit"}
        onClick={() => {
          // A drag over the text selects it, as on every other line.
          if (getSelection()?.isCollapsed !== false) void open();
        }}
        onKeyDown={(event) => {
          if (event.key !== "Enter" && event.key !== " ") return;
          event.preventDefault();
          void open();
        }}
      >
        <LineName text={row.name?.translation} />
        {left ? (row.reason ?? "Not translated") : row.translation}
      </span>
      {note && <span className="lines-note">{note}</span>}
      {entry && (
        <span
          className={
            entry.failed ? "lines-note lines-note--failed" : "lines-note"
          }
          role={entry.failed ? "alert" : "status"}
        >
          {entry.text}
        </span>
      )}
    </span>
  );
}

/** A refusal while the edit it was given for still stands: one for codes a
 * text lacks stays until they are back, any other until the text changes. */
const standing = (refusal: Refusal | null, part: LinePart, text: string) =>
  refusal?.missing.length &&
  (refusal.part !== part.id || stillMissing(refusal, text, part.codes).length)
    ? refusal
    : null;

function Editor({
  projectId,
  entry: key,
  draft,
  handable,
}: {
  projectId: string;
  entry: string;
  draft: LineDraft;
  /** Whether the line can go to the coding assistant (LinesRow
   * `handable`). */
  handable: boolean;
}) {
  const { mark, settle } = useApplication();
  const main = useSyncExternalStore(watchEntries, activeEntry) === key;
  const boxes = useRef(new Map<string, BoxHandle>());
  const root = useRef<HTMLDivElement>(null);
  const { editor, texts, refusal, saving } = draft;

  const opened = useEffectEvent(() => {
    if (!draft.fresh) return;
    updateDraft(key, (now) => ({ ...now, fresh: false }));
    const first = editor.parts.find((part) => !part.name) ?? editor.parts[0];
    boxes.current.get(first.id)?.focus();
    root.current?.closest(".lines-line")?.scrollIntoView({ block: "nearest" });
  });
  useEffect(() => opened(), []);
  // A refusal shows whole when it comes, with the buttons under it; one
  // that was there when the line scrolled back into reach moves nothing.
  const told = useRef(refusal);
  useEffect(() => {
    if (refusal && refusal !== told.current)
      root.current
        ?.closest(".lines-line")
        ?.scrollIntoView({ block: "nearest" });
    told.current = refusal;
  }, [refusal]);

  const send = async (remove: boolean) => {
    if (saving) return;
    updateDraft(key, (now) => ({
      ...now,
      refusal: null,
      saving: { operation: null, remove, done: false },
    }));
    const since = mark();
    try {
      const result = await api.lines.save(
        projectId,
        editor.file,
        editor.id,
        remove
          ? []
          : editor.parts.map((part) => ({
              id: part.id,
              text: texts[part.id],
              loaded: part.loaded,
            })),
        remove,
      );
      if (result.problem)
        updateDraft(key, (now) => ({
          ...now,
          saving: null,
          refusal: {
            message: result.problem,
            missing: result.missing,
            part: result.part,
            text: (result.part && texts[result.part]) || "",
          },
        }));
      else if (!result.operation)
        // Saved at once, or nothing changed: it closes once its lines are
        // read again.
        savedAtOnce(key, result.saved);
      else {
        // The operation shows among the game's before the page follows it.
        await Promise.resolve(settle(since)).catch(() => undefined);
        updateDraft(key, (now) => ({
          ...now,
          saving: { operation: result.operation, remove, done: false },
        }));
      }
    } catch (error) {
      updateDraft(key, (now) => ({
        ...now,
        saving: null,
        refusal: {
          message: messageOf(error),
          missing: [],
          part: null,
          text: "",
        },
      }));
    }
  };

  // Hands the line to the coding assistant and copies its task; its row
  // then says it waits, and the panel above the list holds the task.
  const [handing, setHanding] = useState(false);
  const hand = async () => {
    if (saving || handing) return;
    setHanding(true);
    try {
      const result = await api.lines.hand(projectId, [
        { file: editor.file, line: editor.id },
      ]);
      await window.dazedtl.copyText(result.text);
      setLineEntry(key, null);
    } catch (error) {
      setHanding(false);
      updateDraft(key, (now) => ({
        ...now,
        refusal: {
          message: messageOf(error),
          missing: [],
          part: null,
          text: "",
        },
      }));
    }
  };

  const lacking = editor.parts.find((part) => part.id === refusal?.part);
  const missing =
    refusal && lacking
      ? stillMissing(refusal, texts[lacking.id], lacking.codes)
      : [];
  return (
    <div className="lines-text lines-editing" ref={root}>
      {editor.parts.map((part) => {
        const box = (
          <EditBox
            key={part.id}
            ref={(handle) => {
              if (handle) boxes.current.set(part.id, handle);
              else boxes.current.delete(part.id);
            }}
            part={part}
            text={texts[part.id]}
            label={part.name ? "Name" : "Translation"}
            invalid={refusal?.part === part.id}
            locked={saving !== null}
            onFocus={() => setActiveEntry(key)}
            onChange={(text) =>
              updateDraft(key, (now) =>
                now.texts[part.id] === text
                  ? now
                  : {
                      ...now,
                      texts: { ...now.texts, [part.id]: text },
                      refusal: standing(now.refusal, part, text),
                    },
              )
            }
          />
        );
        return part.name ? (
          <div className="lines-edit-name" key={part.id}>
            <span>Name</span>
            {box}
          </div>
        ) : (
          box
        );
      })}
      {editor.care && <span className="lines-note">{editor.care}</span>}
      {refusal && (
        <div className="feedback error lines-edit-refused" role="alert">
          <span>
            {refusal.message}
            {missing.length > 0 && (
              <>
                {" Put back:"}
                {missing.map((code, index) => (
                  <span key={`${index}:${code}`}>
                    {" "}
                    <button
                      type="button"
                      className="lines-chip"
                      // The text keeps its caret, where the code goes.
                      onMouseDown={(event) => event.preventDefault()}
                      onClick={() => boxes.current.get(lacking!.id)?.put(code)}
                    >
                      {code}
                    </button>
                  </span>
                ))}
              </>
            )}
          </span>
        </div>
      )}
      <div className="lines-edit-actions">
        {(!saving || !saving.remove) && (
          <Button
            variant={main || saving ? "primary" : "default"}
            pending={saving !== null}
            onClick={() => void send(false)}
          >
            Save
          </Button>
        )}
        {!saving && (
          <Button onClick={() => setLineEntry(key, null)}>Cancel</Button>
        )}
        {!saving && handable && (
          <Button pending={handing} onClick={() => void hand()}>
            Copy translation task
          </Button>
        )}
        {editor.edited && (!saving || saving.remove) && (
          <Button
            variant="quiet"
            className="lines-edit-remove"
            pending={saving !== null}
            onClick={() => void send(true)}
          >
            Remove my edit
          </Button>
        )}
      </div>
    </div>
  );
}

/** What a text's box holds, in order: words, the codes it must keep, what
 * a choice plugin reads around a choice, and a stand for an empty last row. */
type Piece =
  { kind: "text" | "code" | "fixed"; text: string } | { kind: "end" };

function pieces(text: string, part: LinePart): Piece[] {
  const found: Piece[] = [];
  if (part.before.trim())
    found.push({ kind: "fixed", text: part.before.trim() });
  for (const token of tokens(text, part.codes))
    found.push({ kind: token.code ? "code" : "text", text: token.text });
  if (!text || text.endsWith("\n")) found.push({ kind: "end" });
  if (part.after.trim()) found.push({ kind: "fixed", text: part.after.trim() });
  return found;
}

const isChip = (node: Node): node is HTMLElement =>
  node instanceof HTMLElement && node.dataset.code !== undefined;
const isFixed = (node: Node): node is HTMLElement =>
  node instanceof HTMLElement && node.dataset.fixed !== undefined;

/** Whether a line break element only gives the last row a place to stand. */
function standsIn(node: Node) {
  if (!(node instanceof HTMLBRElement)) return false;
  let next = node.nextSibling;
  while (next && isFixed(next)) next = next.nextSibling;
  return next === null;
}

/** How many characters of its text a node of a box holds. */
function size(node: Node) {
  if (node.nodeType === Node.TEXT_NODE) return node.nodeValue?.length ?? 0;
  if (isFixed(node)) return 0;
  if (isChip(node)) return node.dataset.code!.length;
  if (node instanceof HTMLBRElement) return standsIn(node) ? 0 : 1;
  return node.textContent?.length ?? 0;
}

/** The text a box holds, whatever the browser made of its nodes. */
function read(box: HTMLElement) {
  let text = "";
  for (const node of box.childNodes) {
    if (node.nodeType === Node.TEXT_NODE) text += node.nodeValue ?? "";
    else if (isFixed(node)) continue;
    else if (isChip(node)) text += node.dataset.code;
    else if (node instanceof HTMLBRElement) text += standsIn(node) ? "" : "\n";
    else text += node.textContent ?? "";
  }
  return text;
}

function drawn(box: HTMLElement, wanted: Piece[]) {
  const nodes = box.childNodes;
  return (
    nodes.length === wanted.length &&
    wanted.every((piece, index) => {
      const node = nodes[index];
      return piece.kind === "text"
        ? node.nodeType === Node.TEXT_NODE && node.nodeValue === piece.text
        : piece.kind === "code"
          ? isChip(node) &&
            node.dataset.code === piece.text &&
            node.textContent === piece.text
          : piece.kind === "fixed"
            ? isFixed(node) && node.textContent === piece.text
            : node instanceof HTMLBRElement;
    })
  );
}

function draw(box: HTMLElement, wanted: Piece[]) {
  box.replaceChildren(
    ...wanted.map((piece) => {
      if (piece.kind === "text") return document.createTextNode(piece.text);
      if (piece.kind === "end") return document.createElement("br");
      const chip = document.createElement("span");
      chip.className = "lines-chip";
      chip.contentEditable = "false";
      chip.textContent = piece.text;
      if (piece.kind === "fixed") chip.dataset.fixed = "";
      else {
        chip.dataset.code = piece.text;
        chip.draggable = true;
      }
      return chip;
    }),
  );
}

/** How far into a box's text the place (`node`, `offset`) is. */
function placeOf(box: HTMLElement, node: Node, offset: number) {
  let sum = 0;
  if (node === box) {
    for (let index = 0; index < offset; index++)
      sum += size(box.childNodes[index]);
    return sum;
  }
  let child = node;
  while (child.parentNode && child.parentNode !== box) child = child.parentNode;
  for (
    let before = child.previousSibling;
    before;
    before = before.previousSibling
  )
    sum += size(before);
  if (child === node && node.nodeType === Node.TEXT_NODE) return sum + offset;
  return sum + (offset ? size(child) : 0);
}

/** The place in a box `offset` characters into its text, never inside a
 * chip and never outside what a choice plugin reads around a choice. */
function pointAt(box: HTMLElement, offset: number): [Node, number] {
  let left = offset;
  const nodes = box.childNodes;
  for (let index = 0; index < nodes.length; index++) {
    const node = nodes[index];
    if (isFixed(node)) {
      if (index === 0) continue;
      return [box, index];
    }
    const length = size(node);
    if (node.nodeType === Node.TEXT_NODE) {
      if (left <= length) return [node, left];
    } else if (left < length || left === 0)
      return [box, left ? index + 1 : index];
    left -= length;
  }
  return [box, nodes.length];
}

/** Whether a place in a box is one the caret can't type at: inside a chip,
 * or outside what a choice plugin reads around a choice. */
function astray(box: HTMLElement, node: Node, offset: number) {
  const nodes = box.childNodes;
  if (node === box)
    return (
      nodes.length > 0 &&
      ((offset === 0 && isFixed(nodes[0])) ||
        (offset === nodes.length && isFixed(nodes[nodes.length - 1])))
    );
  let child = node;
  while (child.parentNode && child.parentNode !== box) child = child.parentNode;
  return isChip(child) || isFixed(child);
}

function selected(box: HTMLElement) {
  const selection = getSelection();
  if (!selection?.rangeCount) return null;
  const range = selection.getRangeAt(0);
  if (!box.contains(range.startContainer) || !box.contains(range.endContainer))
    return null;
  return {
    start: placeOf(box, range.startContainer, range.startOffset),
    end: placeOf(box, range.endContainer, range.endOffset),
  };
}

function select(box: HTMLElement, start: number, end = start) {
  const range = document.createRange();
  range.setStart(...pointAt(box, start));
  range.setEnd(...pointAt(box, end));
  const selection = getSelection();
  selection?.removeAllRanges();
  selection?.addRange(range);
}

type BoxHandle = {
  /** Takes the keyboard, with the caret after the text. */
  focus: () => void;
  /** Puts `text` at the caret, or after the text without one. */
  put: (text: string) => void;
};

// The chip a pointer is dragging, with its box and its place in the text.
let dragged: { box: HTMLElement; from: number; length: number } | null = null;

/** How far into a box's text the pointer of a drag is, when it is over it. */
function dropPlace(
  box: HTMLElement,
  event: { clientX: number; clientY: number },
) {
  const range = document.caretRangeFromPoint(event.clientX, event.clientY);
  return range && box.contains(range.startContainer)
    ? placeOf(box, range.startContainer, range.startOffset)
    : null;
}

/**
 * One text of a line as a field: words to type, and the codes the game
 * reads as chips, which move whole and can't be changed. The field keeps
 * the text itself: the browser edits it, and after each edit it is read
 * back and drawn again where its chips are no longer as they should be.
 * It decides nothing about line breaks beyond where the game's text may
 * hold one at all (LinePart `breaks`); the save does.
 */
function EditBox({
  part,
  text,
  label,
  invalid,
  locked,
  onChange,
  onFocus,
  ref,
}: {
  part: LinePart;
  text: string;
  label: string;
  invalid: boolean;
  locked: boolean;
  onChange: (text: string) => void;
  onFocus: () => void;
  ref: Ref<BoxHandle>;
}) {
  const box = useRef<HTMLDivElement>(null);
  // Text being composed, as Japanese is, is the browser's until entered.
  const composing = useRef(false);

  /** Draws `next` where the box shows anything else, with the caret at
   * `caret` or where it was. */
  const show = (next: string, caret?: number) => {
    const element = box.current!;
    const wanted = pieces(next, part);
    if (!drawn(element, wanted)) {
      const held =
        caret === undefined && document.activeElement === element
          ? selected(element)
          : null;
      draw(element, wanted);
      if (held) select(element, held.start, held.end);
    }
    if (caret !== undefined) select(element, caret);
  };
  useLayoutEffect(() => {
    if (!composing.current) show(text);
  });

  /** Puts `value` in place of what is selected. */
  const put = (value: string) => {
    const element = box.current!;
    const now = read(element);
    const at = selected(element) ?? { start: now.length, end: now.length };
    const next = now.slice(0, at.start) + value + now.slice(at.end);
    element.focus();
    show(next, at.start + value.length);
    onChange(next);
  };
  useImperativeHandle(ref, () => ({
    focus: () => {
      const element = box.current!;
      element.focus();
      select(element, read(element).length);
    },
    put,
  }));

  const typed = () => {
    const next = read(box.current!);
    show(next);
    onChange(next);
  };
  // Enter breaks the line only where the game's text may hold a break.
  const broken = useEffectEvent((event: InputEvent) => {
    if (
      event.inputType !== "insertParagraph" &&
      event.inputType !== "insertLineBreak"
    )
      return;
    event.preventDefault();
    if (part.breaks) put("\n");
  });
  useEffect(() => {
    const element = box.current!;
    element.addEventListener("beforeinput", broken);
    return () => element.removeEventListener("beforeinput", broken);
  }, []);
  // The caret keeps to the text: a click past what a choice plugin reads
  // around a choice, or into a code, lands beside it, where typing works.
  const strayed = useRef<unknown[]>([]);
  const kept = useEffectEvent(() => {
    const element = box.current;
    const selection = getSelection();
    if (!element || composing.current || document.activeElement !== element)
      return;
    const { anchorNode, anchorOffset, focusNode, focusOffset } =
      selection ?? {};
    if (
      !selection ||
      !anchorNode ||
      !focusNode ||
      !element.contains(anchorNode) ||
      !element.contains(focusNode) ||
      (!astray(element, anchorNode, anchorOffset!) &&
        !astray(element, focusNode, focusOffset!))
    ) {
      strayed.current = [];
      return;
    }
    // A place the browser won't leave is left to it.
    const places = [anchorNode, anchorOffset, focusNode, focusOffset];
    if (places.every((place, index) => place === strayed.current[index]))
      return;
    strayed.current = places;
    selection.setBaseAndExtent(
      ...pointAt(element, placeOf(element, anchorNode, anchorOffset!)),
      ...pointAt(element, placeOf(element, focusNode, focusOffset!)),
    );
  });
  useEffect(() => {
    document.addEventListener("selectionchange", kept);
    return () => document.removeEventListener("selectionchange", kept);
  }, []);

  return (
    <div
      ref={box}
      className={
        part.name ? "lines-edit-box lines-edit-box--name" : "lines-edit-box"
      }
      role="textbox"
      aria-label={label}
      aria-multiline={part.breaks}
      aria-invalid={invalid || undefined}
      aria-readonly={locked || undefined}
      contentEditable={locked ? false : "plaintext-only"}
      onFocus={onFocus}
      // A key pressed before the caret was put right types where it belongs.
      onKeyDown={kept}
      onInput={() => {
        if (!composing.current) typed();
      }}
      onCompositionStart={() => {
        composing.current = true;
      }}
      onCompositionEnd={() => {
        composing.current = false;
        typed();
      }}
      onPaste={(event) => {
        event.preventDefault();
        put(pasted(event.clipboardData.getData("text/plain")));
      }}
      onDragStart={(event) => {
        const element = event.currentTarget;
        const chip =
          event.target instanceof HTMLElement
            ? event.target.closest<HTMLElement>("[data-code]")
            : null;
        if (!chip || chip.parentNode !== element) return;
        dragged = {
          box: element,
          from: placeOf(
            element,
            element,
            [...element.childNodes].indexOf(chip),
          ),
          length: chip.dataset.code!.length,
        };
        event.dataTransfer.setData("text/plain", chip.dataset.code!);
        event.dataTransfer.effectAllowed = "move";
      }}
      onDragEnd={() => {
        dragged = null;
      }}
      onDragOver={(event) => {
        // A code drops anywhere in its own text and nowhere else, and the
        // caret shows where; the browser shows none for a drop the page takes.
        if (!dragged) return;
        event.preventDefault();
        const element = event.currentTarget;
        const to = dragged.box === element ? dropPlace(element, event) : null;
        event.dataTransfer.dropEffect = to === null ? "none" : "move";
        if (to !== null) select(element, to);
      }}
      onDrop={(event) => {
        // Text from elsewhere drops as the browser drops it, and is read.
        const chip = dragged;
        if (!chip) return;
        dragged = null;
        event.preventDefault();
        const element = event.currentTarget;
        const to = chip.box === element ? dropPlace(element, event) : null;
        if (to === null) return;
        const now = read(element);
        const next = moved(now, chip.from, chip.length, to);
        if (next === now) return;
        element.focus();
        show(next, to > chip.from ? to : to + chip.length);
        onChange(next);
      }}
    />
  );
}
