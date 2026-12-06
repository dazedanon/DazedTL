import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { ChevronDown } from "lucide-react";
import { api } from "../../api/client";
import { messageOf } from "../../api/errors";
import type {
  LinesFile,
  LinesFiles,
  LinesHanded,
  LinesRow,
  LinesRows,
  LinesWaiting,
  Project,
  TranslationMethod,
} from "../../api/contracts";
import { useApplication } from "../../app/ApplicationProvider";
import type { GuidedIntent } from "../guided/workspace/model";
import { RunStrip, guidedReview } from "../runs/RunStrip";
import { projectStrip } from "../runs/runsView";
import { useLanguages } from "../../app/LanguagesProvider";
import { flushDrafts } from "../../state/leaveGuards";
import { useAction } from "../../state/useAction";
import { useOnChange } from "../../state/useOnChange";
import { useRead } from "../../state/useRead";
import { useShownKey } from "../../state/useShownKey";
import { ActionRow } from "../../ui/ActionList";
import { ActionControl } from "../../ui/ActionControl";
import { Button } from "../../ui/Button";
import { displayLabels, displayMarks } from "../../ui/displayStatus";
import { unavailableReason } from "../../ui/displayText";
import { Message } from "../../ui/Feedback";
import { FileName } from "../../ui/FileName";
import { Menu, MenuItem } from "../../ui/Menu";
import { Notice } from "../../ui/Notice";
import {
  PageBody,
  PageHeader,
  PageLayout,
  PageMessages,
} from "../../ui/PageLayout";
import { SegmentedControl } from "../../ui/SegmentedControl";
import { StatusIcon } from "../../ui/StatusIcon";
import { StatusMark } from "../../ui/StatusMark";
import { StatusPanel } from "../../ui/StatusPanel";
import { VirtualList } from "../../ui/VirtualList";
import { operating } from "../translation/launchLooks";
import { EditableText, LineName } from "./LineEditor";
import {
  closeSaved,
  entryChanges,
  savesDone,
  settleSaves,
  watchEntries,
} from "./lineEdit";
import {
  fileItems,
  fileList,
  foundFiles,
  lineItems,
  lineNote,
  linesInputs,
  noLines,
  shownFile,
  type FileItem,
  type LineItem,
} from "./linesView";

type Scope = "file" | "all";
type Filter = "all" | "untranslated" | "edited";

const fileKey = (item: FileItem) => item.key;
const lineKey = (item: LineItem) => item.key;

/** `value` once it has stayed the same for `delay` ms, so typing asks once. */
function useSettled<T>(value: T, delay: number) {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), delay);
    return () => clearTimeout(timer);
  }, [value, delay]);
  return settled;
}

/**
 * Lines: every line of the game's text beside its translation, read by
 * file. It reads when it shows and when the game's observed state says its
 * lines changed, never on a timer, and hidden it keeps its file and place.
 */
export default function Lines({
  project,
  visible,
  show,
  openTranslation,
  openGuided,
}: {
  project: Project;
  /** Whether the page shows; hidden, it keeps its place and reads nothing. */
  visible: boolean;
  /** A file another page asked to show; each new request opens it again. */
  show?: { file: string };
  openTranslation: () => void;
  /** Opens a Guided run's review, which its strip's actions ask for. */
  openGuided: (intent: GuidedIntent) => void;
}) {
  const { snapshot } = useApplication();
  const languages = useLanguages();
  const guided =
    snapshot?.guided?.projectId === project.id ? snapshot.guided : null;
  const strip = projectStrip(project, snapshot);
  const missing = project.available === false;
  const shown = visible && !missing;
  // Showing again reads again, which covers work done on other pages, and
  // so does a save that needed no operation of the game's.
  const [visits, setVisits] = useState(0);
  useOnChange(shown, (now) => {
    if (now) setVisits((count) => count + 1);
  });
  const saves = useSyncExternalStore(watchEntries, savesDone);

  // A large game's files are counted over several reads, each asked for by
  // the one before it while the page shows, so no read holds the backend.
  const [counting, setCounting] = useState(0);
  const filesRead = useRead(
    useShownKey(
      shown,
      JSON.stringify([
        project.id,
        visits,
        saves,
        counting,
        linesInputs(snapshot, project.id),
      ]),
    ),
    () => api.lines.files(project.id),
  );
  const [listing, setListing] = useState<LinesFiles>();
  useOnChange(filesRead.value, (value) => {
    if (!value) return;
    setListing(value);
    if (value.more) setCounting((count) => count + 1);
  });
  const files = listing?.files;

  const [chosen, setChosen] = useState<string | null>(null);
  const open: LinesFile | null =
    files?.find((file) => file.name === chosen) ?? files?.[0] ?? null;
  const [fileQuery, setFileQuery] = useState("");
  const [query, setQuery] = useState("");
  const [scope, setScope] = useState<Scope>("file");
  const [filter, setFilter] = useState<Filter>("all");
  // The type of line shown, kept from file to file; null shows every type.
  const [lineType, setLineType] = useState<string | null>(null);
  const [pickerOpen, setPickerOpen] = useState(false);
  // What to scroll into view once listed, and the line a search opened.
  const [reveal, setReveal] = useState<{ file?: string; line?: string }>({});
  const [marked, setMarked] = useState<string | null>(null);

  const asked = useSettled(query, 200).trim();
  const across = scope === "all";
  const untranslated = filter === "untranslated";
  // Only a game whose lines can be edited has lines edited by hand.
  const edited = filter === "edited" && !!listing?.editable;
  const target = across ? null : (open?.name ?? null);
  const wanted = across
    ? !!asked || untranslated || edited || !!lineType
    : target !== null;
  const request = JSON.stringify([
    target,
    asked,
    untranslated,
    edited,
    lineType,
  ]);
  const reading = JSON.stringify([
    project.id,
    visits,
    saves,
    request,
    linesInputs(snapshot, project.id, target),
  ]);
  // A search of a large game's files comes over several reads, each asked
  // for by the one before it while the page shows.
  const [left, setLeft] = useState<{ reading: string; after: string }>();
  const after = left?.reading === reading ? left.after : null;
  const rowsRead = useRead(
    useShownKey(shown && wanted, JSON.stringify([reading, after])),
    () =>
      api.lines.rows(
        project.id,
        target,
        asked,
        untranslated,
        edited,
        lineType,
        after,
      ),
  );
  // The last lines read stay up while the same list reads again, so a
  // refresh or a narrower search never blanks it.
  const [kept, setKept] = useState<{
    target: string | null;
    reading: string;
    rows: LinesRows;
  }>();
  useOnChange(rowsRead.value, (value) => {
    if (!value) return;
    setKept((last) => ({
      target,
      reading,
      rows:
        after !== null && last?.reading === reading
          ? { ...value, rows: [...last.rows.rows, ...value.rows] }
          : value,
    }));
    if (value.next !== null) setLeft({ reading, after: value.next });
  });
  const rows = wanted && kept?.target === target ? kept.rows : undefined;
  // A save started in a line's editor ends in the game's operations, and
  // its editor closes once the lines are read again with the saved text.
  const edits = useSyncExternalStore(watchEntries, entryChanges);
  const operations = guided?.operations;
  const listedFile = kept?.target ?? null;
  useEffect(() => {
    if (operations) settleSaves(project.id, operations, listedFile);
  }, [project.id, operations, listedFile, edits]);
  useEffect(() => closeSaved(project.id), [project.id, kept]);
  const lines = useMemo(
    () => lineItems(rows?.rows ?? [], across),
    [rows, across],
  );
  const listed = useMemo(
    () => fileItems(foundFiles(files ?? [], fileQuery)),
    [files, fileQuery],
  );

  const search = useRef<HTMLInputElement>(null);
  const openFile = (name: string, line?: string) => {
    setChosen(name);
    setPickerOpen(false);
    setMarked(line ?? null);
    if (line) {
      // A found line opens in its file, whole, at its place.
      setScope("file");
      setQuery("");
      setReveal({ file: `file:${name}`, line });
    } else setReveal({});
  };
  // A request opens its file whole once the page shows, since a hidden
  // list has no layout to scroll to it.
  const [answered, setAnswered] = useState<object>();
  if (visible && show && answered !== show) {
    setAnswered(show);
    openFile(show.file);
    setScope("file");
    setQuery("");
    setReveal({ file: `file:${show.file}` });
  }
  const fileRevealed = useCallback(
    () => setReveal(({ line }) => ({ line })),
    [],
  );
  const lineRevealed = useCallback(
    () => setReveal(({ file }) => ({ file })),
    [],
  );

  const failure =
    filesRead.error === undefined ? "" : messageOf(filesRead.error);
  const rowsFailure =
    rowsRead.error === undefined ? "" : messageOf(rowsRead.error);
  const status = open && shownFile(open, guided, languages.source);
  // The types the menu offers: an opened file's own, with their lines, and
  // across files every type the game's method lists.
  const types = across
    ? (listing?.types ?? []).map((type) => ({ type, lines: null }))
    : (rows?.types ?? []);
  const found = rows?.rows.length ?? 0;
  // The lines the list shows that are not translated and can go to the
  // assistant, once the list is whole.
  const handable = useMemo(
    () =>
      listing?.editable && rows && rows.next === null
        ? rows.rows.filter(
            (row) =>
              row.handable && (row.reason !== null || row.translation === null),
          )
        : [],
    [listing?.editable, rows],
  );
  const handOver = handable.length > 0 && (
    <HandLines projectId={project.id} lines={handable} />
  );

  // It scrolls with the page body, so in a short window the panes below it
  // keep their height.
  const waiting = (
    <>
      {listing?.handed && (
        <HandedLines
          projectId={project.id}
          handed={listing.handed}
          method={project.method}
        />
      )}
      {!!listing?.waiting?.lines && (
        <WaitingEdits
          projectId={project.id}
          waiting={listing.waiting}
          busy={operating(
            snapshot?.translation?.projectId === project.id
              ? snapshot.translation.jobs
              : [],
          )}
        />
      )}
    </>
  );

  return (
    <PageLayout variant="editor" className="lines-page" aria-label="Lines">
      <PageHeader
        title="Lines"
        description="Every line of this game’s text and its translation."
        status={
          strip && (
            <RunStrip
              projectId={project.id}
              strip={strip}
              review={guidedReview(openGuided)}
            />
          )
        }
      />
      {missing ? (
        // As the other pages say it; Find game folder is on the Project page.
        <PageMessages>
          <Message message={unavailableReason(project)} />
        </PageMessages>
      ) : !listing ? (
        <PageBody>
          {failure ? (
            <Notice tone="warning">
              <span>Lines couldn’t be read. {failure}</span>
              <Button onClick={filesRead.retry}>Try again</Button>
            </Notice>
          ) : (
            <p className="muted" role="status">
              Reading this game’s lines…
            </p>
          )}
        </PageBody>
      ) : !open ? (
        <PageBody>
          {waiting}
          <Notice>
            <span>
              {listing.lacks === "file"
                ? "This game has no text file loaded yet. Its lines show here once you load one."
                : listing.lacks === "organize"
                  ? project.method
                    ? "Your assistant hasn’t organized this game’s text yet. Its lines show here once it has."
                    : "This game has no lines yet. Choose how to translate it, and its lines show here once its text is read."
                  : "This game has no text to translate."}
            </span>
            {listing.lacks && (
              <Button onClick={openTranslation}>Open Translation</Button>
            )}
          </Notice>
        </PageBody>
      ) : (
        <PageBody className="lines-body">
          {waiting}
          <div className="lines-panes">
            {pickerOpen && (
              <div
                className="lines-files-backdrop"
                onClick={() => setPickerOpen(false)}
              />
            )}
            <aside
              className="lines-files"
              aria-label="Files"
              data-open={pickerOpen}
              onKeyDown={(event) => {
                if (event.key === "Escape") setPickerOpen(false);
              }}
            >
              <input
                type="search"
                ref={search}
                aria-label="Find a file"
                placeholder="Find a file…"
                value={fileQuery}
                onChange={(event) => setFileQuery(event.target.value)}
              />
              {listing.more && (
                <p className="muted lines-counting" role="status">
                  Counting translated lines…
                </p>
              )}
              <VirtualList
                items={listed}
                itemKey={fileKey}
                label="Files"
                focusKey={reveal.file}
                onFocusReady={fileRevealed}
                empty={
                  <p className="muted lines-empty">No file has that name.</p>
                }
              >
                {(item) =>
                  item.kind === "section" ? (
                    <div className="lines-section">{item.text}</div>
                  ) : (
                    <FileRow
                      file={item.file}
                      shown={shownFile(item.file, guided, languages.source)}
                      open={!across && item.file.name === open.name}
                      onOpen={() => openFile(item.file.name)}
                    />
                  )
                }
              </VirtualList>
            </aside>
            <section className="lines-view" aria-label="Lines">
              <div className="lines-head">
                {across ? (
                  <h2>All files</h2>
                ) : (
                  <>
                    <h2 className="lines-title">
                      <FileName name={open.name} />
                      {open.title && (
                        <span className="muted">{open.title}</span>
                      )}
                    </h2>
                    <Button
                      className="lines-picker"
                      aria-haspopup="true"
                      aria-expanded={pickerOpen}
                      title="Choose a file"
                      onClick={() => {
                        setPickerOpen(!pickerOpen);
                        requestAnimationFrame(() => search.current?.focus());
                      }}
                    >
                      <FileName name={open.name} />
                      {open.title && (
                        <span className="muted">{open.title}</span>
                      )}
                      <ChevronDown size={16} aria-hidden="true" />
                    </Button>
                  </>
                )}
                {across ? (
                  <>
                    <span className="muted" role="status">
                      {!rows
                        ? ""
                        : rows.more
                          ? `First ${found.toLocaleString()} lines found. Narrow the search to see the rest.`
                          : `${found.toLocaleString()} ${found === 1 ? "line" : "lines"} found${rows.next === null ? "" : ` so far. Searched ${((files?.length ?? 0) - rows.left).toLocaleString()} of ${(files?.length ?? 0).toLocaleString()} files…`}`}
                    </span>
                    {handOver}
                  </>
                ) : (
                  status && (
                    <>
                      {status.state && (
                        <span title={status.detail || undefined}>
                          <StatusMark state={status.state} size={14} />
                        </span>
                      )}
                      <span
                        className="muted"
                        title={
                          rows?.code
                            ? `Lines of game code that Other event text translates: ${rows.code.translated.toLocaleString()} of ${rows.code.lines.toLocaleString()} translated`
                            : undefined
                        }
                      >
                        {status.summary}
                        {rows?.code &&
                          ` · ${rows.code.translated.toLocaleString()} of ${rows.code.lines.toLocaleString()} code lines`}
                      </span>
                      {handOver}
                    </>
                  )
                )}
              </div>
              {!across && rows?.reasons && (
                <p className="muted lines-left">{rows.reasons}</p>
              )}
              <div className="lines-toolbar">
                <input
                  type="search"
                  aria-label="Search lines"
                  placeholder="Search lines…"
                  value={query}
                  onChange={(event) => {
                    setQuery(event.target.value);
                    setMarked(null);
                  }}
                />
                {(types.length > 1 || lineType) && (
                  <TypeMenu
                    types={types}
                    chosen={lineType}
                    onChoose={setLineType}
                  />
                )}
                <SegmentedControl
                  label="Search in"
                  value={scope}
                  options={[
                    { value: "file", label: "This file" },
                    { value: "all", label: "All files" },
                  ]}
                  onChange={setScope}
                />
                <SegmentedControl
                  label="Lines shown"
                  value={filter}
                  options={[
                    { value: "all", label: "All" },
                    { value: "untranslated", label: "Not translated" },
                    ...(listing.editable
                      ? [{ value: "edited" as const, label: "Edited by you" }]
                      : []),
                  ]}
                  onChange={setFilter}
                />
              </div>
              {rowsFailure && (
                <Notice tone="warning">
                  <span>These lines couldn’t be read. {rowsFailure}</span>
                  <Button onClick={rowsRead.retry}>Try again</Button>
                </Notice>
              )}
              <div className="lines-columns" aria-hidden="true">
                <span />
                <span>{languages.source}</span>
                <span>{languages.target}</span>
              </div>
              <VirtualList
                // Another file or search starts at its top; the same one read
                // again keeps its place.
                key={request}
                items={lines}
                itemKey={lineKey}
                label={across ? "Lines found" : `Lines of ${open.name}`}
                focusKey={reveal.line}
                onFocusReady={lineRevealed}
                empty={
                  <p className="muted lines-empty" role="status">
                    {!wanted
                      ? "Type a word to search every file."
                      : !rows || rows.next !== null
                        ? rowsFailure
                          ? ""
                          : across
                            ? "Searching…"
                            : "Reading lines…"
                        : noLines({
                            across,
                            asked,
                            untranslated,
                            edited,
                            type: lineType,
                          })}
                  </p>
                }
              >
                {(item) =>
                  item.kind === "file" ? (
                    <FoundFile
                      file={files?.find((file) => file.name === item.file)}
                      name={item.file}
                      onOpen={() => openFile(item.file, item.first)}
                    />
                  ) : item.kind === "scene" ? (
                    <div className="lines-scene">{item.text}</div>
                  ) : across ? (
                    <button
                      type="button"
                      className="lines-line"
                      title="Open this line in its file"
                      onClick={() => openFile(item.row.file, item.row.id)}
                    >
                      <LineCells item={item} sourceTag={languages.sourceTag} />
                    </button>
                  ) : (
                    <div
                      className="lines-line"
                      data-marked={item.row.id === marked || undefined}
                      title={
                        item.row.family
                          ? "Other event text translates this line."
                          : undefined
                      }
                    >
                      <LineCells
                        item={item}
                        sourceTag={languages.sourceTag}
                        editIn={
                          // Game code reads its own lines; they stay as
                          // Other event text writes them.
                          listing.editable && !item.row.family
                            ? project.id
                            : undefined
                        }
                      />
                    </div>
                  )
                }
              </VirtualList>
            </section>
          </div>
        </PageBody>
      )}
    </PageLayout>
  );
}

/** The Type menu: every type of line, or one, with the lines of each an
 * opened file holds. A type chosen that the file lacks stays listed. */
function TypeMenu({
  types,
  chosen,
  onChoose,
}: {
  types: readonly { type: string; lines: number | null }[];
  chosen: string | null;
  onChoose: (type: string | null) => void;
}) {
  const listed =
    chosen && !types.some((item) => item.type === chosen)
      ? [...types, { type: chosen, lines: types[0]?.lines === null ? null : 0 }]
      : types;
  const total = listed.every((item) => item.lines !== null)
    ? listed.reduce((sum, item) => sum + (item.lines ?? 0), 0)
    : null;
  return (
    <Menu
      label="Type of line"
      align="start"
      className="lines-type"
      data-chosen={chosen !== null || undefined}
      title="Show one type of line"
      trigger={
        <>
          <span>{chosen ?? "All types"}</span>
          <ChevronDown size={16} aria-hidden="true" />
        </>
      }
    >
      {[{ type: null, lines: total }, ...listed].map((item) => (
        <MenuItem
          key={item.type ?? ""}
          className="lines-type-item"
          current={item.type === chosen}
          onSelect={() => onChoose(item.type)}
        >
          <span>{item.type ?? "All types"}</span>{" "}
          {item.lines !== null && (
            <span className="muted">{item.lines.toLocaleString()}</span>
          )}
        </MenuItem>
      ))}
    </Menu>
  );
}

/** Hands the lines the list shows as not translated to the coding
 * assistant and copies its task. */
function HandLines({
  projectId,
  lines,
}: {
  projectId: string;
  lines: readonly LinesRow[];
}) {
  const action = useAction();
  const count = lines.length;
  return (
    <ActionControl
      className="lines-hand"
      inline
      label={`Copy task for ${count.toLocaleString()} ${count === 1 ? "line" : "lines"}`}
      pending={action.busy}
      pendingText="Copying…"
      error={action.error}
      notice={action.notice}
      onClick={() =>
        void action.run(async () => {
          const result = await api.lines.hand(
            projectId,
            lines.map((row) => ({ file: row.file, line: row.id })),
          );
          await window.dazedtl.copyText(result.text);
          if (result.left)
            action.succeed(`Task copied. Left out: ${result.left}`);
        }, "Task copied.")
      }
    />
  );
}

/** What a hand-over's assistant saves each line as, by the game's method. */
const savedAs: Record<TranslationMethod, string> = {
  guided: "DazedTL saves each one into the game",
  len: "DazedTL saves each one as your edit",
  manual: "DazedTL saves each one for your export",
};

/**
 * The lines handed to the coding assistant from Lines while any waits for
 * it: the task to copy again, and Cancel, which takes back the lines not
 * saved yet.
 */
function HandedLines({
  projectId,
  handed,
  method,
}: {
  projectId: string;
  handed: LinesHanded;
  method: TranslationMethod | null | undefined;
}) {
  const action = useAction();
  const one = handed.lines === 1;
  const count = `${handed.lines.toLocaleString()} ${one ? "line" : "lines"}`;
  const feedback = (key: string) => ({
    pending: action.busy && action.key === key,
    error: action.key === key ? action.error : "",
    notice: action.key === key ? action.notice : "",
  });
  return (
    <StatusPanel
      className="assistant-task lines-handed"
      title="Lines for your assistant"
      state="waiting"
      progress={`${handed.saved.toLocaleString()} of ${handed.lines.toLocaleString()} saved`}
      description={`Paste the copied task into your coding assistant. It translates ${one ? "this line" : "these lines"} with the game’s glossary, Style & quirks, Game context and skills, each line’s speaker and the lines before it, and ${savedAs[method ?? "guided"]}.`}
    >
      <ActionRow
        title={`${count}, in ${fileList(handed.files)}`}
        description="Your assistant’s own plan does the work; no API key is used."
      >
        <ActionControl
          label="Copy task"
          disabled={action.busy}
          pendingText="Copying…"
          {...feedback("copy")}
          onClick={() =>
            void action.run(
              async () => {
                const result = await api.lines.copy(projectId);
                await window.dazedtl.copyText(result.text);
              },
              "Task copied.",
              "copy",
            )
          }
        />
        <ActionControl
          label="Cancel"
          disabled={action.busy}
          pendingText="Cancelling…"
          {...feedback("cancel")}
          onClick={() =>
            void action.run(() => api.lines.cancel(projectId), "", "cancel")
          }
        />
      </ActionRow>
    </StatusPanel>
  );
}

/**
 * An Assistant-led game's lines saved by hand that the game doesn't hold
 * yet, which its assistant writes in once its prompt is pasted again.
 */
function WaitingEdits({
  projectId,
  waiting,
  busy,
}: {
  projectId: string;
  waiting: LinesWaiting;
  /** Whether an operation changing the game holds the prompt. */
  busy: boolean;
}) {
  const action = useAction();
  const one = waiting.lines === 1;
  const count = `${waiting.lines.toLocaleString()} ${one ? "line" : "lines"}`;
  return (
    <StatusPanel
      className="assistant-task lines-waiting"
      title="Edits for your assistant"
      state="waiting"
      progress={count}
      description={`Saved, not in the game yet: DazedTL can’t write ${one ? "this line" : "these lines"} into the game’s files itself. Copy the prompt to resume, and your assistant writes ${one ? "it" : "them"} in.`}
    >
      <ActionRow
        title={`${count}, in ${fileList(waiting.files)}`}
        description={`Your assistant writes ${one ? "it" : "them"} with its other work, then checks the game.`}
      >
        <ActionControl
          variant="primary"
          label="Copy prompt to resume"
          disabled={busy || action.busy}
          pending={action.busy}
          pendingText="Copying…"
          error={action.error}
          notice={action.notice}
          onClick={() =>
            void action.run(async () => {
              await flushDrafts();
              const result = await api.translation.prepare(projectId);
              await window.dazedtl.copyText(result.handoff);
            }, "Prompt copied. Paste it into your coding assistant to resume.")
          }
        />
      </ActionRow>
    </StatusPanel>
  );
}

function FileRow({
  file,
  shown,
  open,
  onOpen,
}: {
  file: LinesFile;
  shown: ReturnType<typeof shownFile>;
  open: boolean;
  onOpen: () => void;
}) {
  const label = shown.state && displayLabels[shown.state];
  return (
    <button
      type="button"
      className="lines-file"
      aria-current={open ? "true" : undefined}
      onClick={onOpen}
    >
      <span className="lines-file-name">
        <FileName name={file.name} />
        {file.title && <small>{file.title}</small>}
      </span>
      <span className="lines-file-count" title={shown.countTitle || undefined}>
        {shown.count}
      </span>
      <span
        className="lines-file-state"
        title={
          label
            ? shown.detail
              ? `${label}: ${shown.detail}`
              : label
            : undefined
        }
      >
        {shown.state && label && (
          <StatusIcon
            status={displayMarks[shown.state]}
            label={label}
            size={14}
          />
        )}
      </span>
    </button>
  );
}

/** A file's heading over its found lines, which opens the file there. */
function FoundFile({
  file,
  name,
  onOpen,
}: {
  file: LinesFile | undefined;
  name: string;
  onOpen: () => void;
}) {
  return (
    <button
      type="button"
      className="lines-found-file"
      title="Open this file"
      onClick={onOpen}
    >
      <FileName name={name} />
      {file?.title && <span className="muted">{file.title}</span>}
    </button>
  );
}

function LineCells({
  item,
  sourceTag,
  editIn,
}: {
  item: Extract<LineItem, { kind: "line" }>;
  sourceTag: string | null;
  /** The project whose line this is, where a click edits its translation. */
  editIn?: string;
}) {
  const { row } = item;
  const note = lineNote(row);
  return (
    <>
      <span
        className="lines-speaker"
        title={
          (row.family ? `${row.family}: ${row.label}` : row.label) || undefined
        }
      >
        {row.label}
      </span>
      <span className="lines-text" lang={sourceTag ?? undefined}>
        <LineName text={row.name?.source} />
        {row.source}
      </span>
      {editIn ? (
        <EditableText projectId={editIn} row={row} />
      ) : row.reason !== null || row.translation === null ? (
        // Why the line is not translated, in place of a translation.
        <span className="lines-text lines-reason">
          <LineName text={row.name?.translation} />
          {row.reason ?? "Not translated"}
          {note && <span className="lines-note">{note}</span>}
        </span>
      ) : (
        <span className="lines-text">
          <LineName text={row.name?.translation} />
          {row.translation}
          {note && <span className="lines-note">{note}</span>}
        </span>
      )}
    </>
  );
}
