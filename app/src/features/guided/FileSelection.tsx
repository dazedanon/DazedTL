import {
  useCallback,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { ArrowDown, ArrowUp, ChevronDown } from "lucide-react";
import type { GuidedFile, GuidedState } from "../../api/contracts";
import { Button } from "../../ui/Button";
import type { DisplayState } from "../../ui/displayStatus";
import { Menu, MenuItem } from "../../ui/Menu";
import { StatusMark } from "../../ui/StatusMark";
import { VirtualList } from "../../ui/VirtualList";
import {
  fileGroup,
  filterFiles,
  orderFiles,
  selectMatching,
  sortFiles,
  stateCounts,
  type FileGroup,
} from "./selection";
import {
  focusItem,
  selectItem,
  selectionGesture,
  type Modifiers,
} from "../../ui/selection";
import { SegmentedControl } from "../../ui/SegmentedControl";

const groups = [
  ["all", "All files"],
  ["database", "Database"],
  ["maps", "Maps"],
  ["common", "Other events"],
] as const;
/** What a count of each group's files reads as, singular and plural. */
const groupNouns: Record<string, readonly [string, string]> = {
  database: ["database file", "database files"],
  maps: ["map", "maps"],
  common: ["other event file", "other event files"],
};
const groupCount = (group: string, count: number) =>
  `${count} ${groupNouns[group][count === 1 ? 0 : 1]}`;
const keyOf = (file: GuidedFile) => file.name;

/** A column of the inline list, after the file's name. */
export type FileColumn = {
  key: string;
  label: string;
  title?: string;
  className?: string;
  /** Where a file comes when the list sorts by this column, lowest first on
   * the first click; files without one come last. A column without it
   * doesn't sort. */
  rank?: (file: GuidedFile) => number | undefined;
  /** How the first and second click order the list, such as "highest
   * first" and "lowest first". */
  orders?: readonly [string, string];
  cell: (file: GuidedFile) => ReactNode;
};

export function FileSelection({
  state,
  selected,
  change,
  disabled,
  inline,
  actions,
}: {
  state: GuidedState;
  selected: string[];
  change: (names: string[]) => void;
  disabled: boolean;
  actions?: ReactNode;
  inline?: {
    columns: readonly FileColumn[];
    /** What follows a file's name, such as a link to its lines. */
    after?: (file: GuidedFile) => ReactNode;
    /** Each file's state, which the list can show one of. */
    status?: (file: GuidedFile) => DisplayState;
  };
}) {
  const [query, setQuery] = useState("");
  const [group, setGroup] = useState<FileGroup>("all");
  const [selectedOnly, setSelectedOnly] = useState(false);
  const [changedOnly, setChangedOnly] = useState(false);
  const [status, setStatus] = useState<DisplayState | null>(null);
  const [sort, setSort] = useState({ key: "file", reversed: false });
  const [notice, setNotice] = useState("");
  const [focusName, setFocusName] = useState<string | null>(null);
  const anchor = useRef<string | null>(null);
  // Whether focus moves for a key, which draws its ring, or for a click.
  const keyed = useRef(false);
  const search = useRef<HTMLInputElement>(null);
  const files = useMemo(() => sortFiles(state.files), [state.files]);
  const selection = useMemo(() => new Set(selected), [selected]);
  const changed = useMemo(
    () => new Set(state.sourceStatus.changed),
    [state.sourceStatus.changed],
  );
  const matches = useMemo(
    () =>
      filterFiles(files, group, query).filter(
        (file) => !changedOnly || changed.has(file.name),
      ),
    [files, group, query, changedOnly, changed],
  );
  const stateOf = inline?.status;
  const sorted = inline?.columns.find((column) => column.key === sort.key);
  // The files the search and the status shown match, in name order.
  const shownStatus = useMemo(
    () =>
      status && stateOf
        ? matches.filter((file) => stateOf(file) === status)
        : matches,
    [matches, status, stateOf],
  );
  const visible = useMemo(() => {
    const shown = shownStatus.filter(
      (file) => !selectedOnly || selection.has(file.name),
    );
    return sorted?.rank
      ? orderFiles(shown, sorted.rank, sort.reversed)
      : sort.reversed
        ? shown.reverse()
        : shown;
  }, [shownStatus, selectedOnly, selection, sorted, sort.reversed]);
  const states = useMemo(
    () => (stateOf ? stateCounts(files.map(stateOf)) : []),
    [files, stateOf],
  );
  const filtered = !!query || !!status;
  const heading = (
    key: string,
    label: string,
    orders: readonly [string, string],
    title?: string,
    className?: string,
  ) => {
    const current = sort.key === key;
    const next = current && !sort.reversed ? orders[1] : orders[0];
    return (
      <button
        key={key}
        type="button"
        className={`file-browser-sort${className ? ` ${className}` : ""}`}
        data-sorted={current || undefined}
        aria-label={`Sort by ${label.toLowerCase()}, ${next}`}
        title={title ? `${title}\nSort ${next}` : `Sort ${next}`}
        onClick={() => {
          setSort({ key, reversed: current && !sort.reversed });
          resetFilter();
        }}
      >
        <span>{label}</span>
        {current &&
          (sort.reversed ? (
            <ArrowDown size={12} aria-hidden="true" />
          ) : (
            <ArrowUp size={12} aria-hidden="true" />
          ))}
      </button>
    );
  };
  const names = useMemo(() => visible.map(keyOf), [visible]);
  const matchedSelection = shownStatus.filter((file) =>
    selection.has(file.name),
  ).length;
  const selectedChanges = selected.filter((name) => changed.has(name)).length;
  const hidden = selected.length - matchedSelection;
  const counts = groups
    .slice(1)
    .map(([value]) => ({
      group: value,
      count: files.filter(
        (file) => fileGroup(file) === value && selection.has(file.name),
      ).length,
    }))
    .filter((item) => item.count > 0);
  const resetFilter = () => {
    anchor.current = null;
    setFocusName(null);
    setNotice("");
  };
  const apply = (next: string[], message = "") => {
    if (disabled) return;
    change(next);
    setNotice(message);
  };
  const focus = useCallback((row: HTMLElement) => {
    const input = row.querySelector<HTMLInputElement>("input");
    if (input) focusItem(input, keyed.current ? "key" : "pointer");
    setFocusName(null);
  }, []);
  const choose = (name: string, event: Modifiers, checkbox = false) => {
    if (disabled) return;
    const operation = selectionGesture(event, checkbox);
    const next = selectItem(selected, names, name, operation, anchor.current);
    anchor.current = next.anchor;
    apply(
      next.selected,
      operation === "range"
        ? "Selected this range."
        : operation === "add-range"
          ? "Added this range to your selection."
          : "",
    );
    const target =
      selectedOnly && !next.selected.includes(name)
        ? names.find((item) => next.selected.includes(item))
        : name;
    if (target) setFocusName(target);
    else search.current?.focus();
  };
  const bulk = (add: boolean) => {
    apply(
      selectMatching(selected, names, add),
      `${add ? "Selected" : "Cleared"} ${add ? names.length : visible.filter((file) => selection.has(file.name)).length} matching files. Other groups are unchanged.`,
    );
    anchor.current = null;
  };
  const keyDown = (event: KeyboardEvent, index: number) => {
    keyed.current = true;
    const additive = event.ctrlKey || event.metaKey;
    if (additive && event.key.toLowerCase() === "a") {
      event.preventDefault();
      bulk(true);
      return;
    }
    if (event.key === " ") {
      event.preventDefault();
      choose(names[index], event, true);
      return;
    }
    if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const next =
      event.key === "Home"
        ? 0
        : event.key === "End"
          ? names.length - 1
          : Math.min(
              names.length - 1,
              Math.max(0, index + (event.key === "ArrowDown" ? 1 : -1)),
            );
    if (additive && !event.shiftKey) setFocusName(names[next]);
    else choose(names[next], event);
  };
  return (
    <div className={`file-browser${inline ? " file-browser-inline" : ""}`}>
      <div className="file-browser-search">
        <input
          ref={search}
          aria-label="Search game files"
          value={query}
          placeholder={
            inline
              ? "Search files…"
              : "Search filename, map name, or ID range (10–25)…"
          }
          title="Search filename, map name, or ID range (10–25)"
          onChange={(event) => {
            setQuery(event.target.value);
            resetFilter();
          }}
        />
        {inline && states.length > 0 && (
          <Menu
            label="Status shown"
            align="start"
            className="file-browser-status"
            data-chosen={status !== null || undefined}
            title="Show files of one status"
            trigger={
              <>
                {status ? (
                  <StatusMark state={status} />
                ) : (
                  <span>All statuses</span>
                )}
                <ChevronDown size={16} aria-hidden="true" />
              </>
            }
          >
            <MenuItem
              className="file-browser-status-item"
              current={status === null}
              onSelect={() => {
                setStatus(null);
                resetFilter();
              }}
            >
              <span>All statuses</span>
              <span className="muted">{files.length.toLocaleString()}</span>
            </MenuItem>
            {states.map((item) => (
              <MenuItem
                key={item.state}
                className="file-browser-status-item"
                current={item.state === status}
                onSelect={() => {
                  setStatus(item.state);
                  resetFilter();
                }}
              >
                <StatusMark state={item.state} />
                <span className="muted">{item.count.toLocaleString()}</span>
              </MenuItem>
            ))}
          </Menu>
        )}
        <Button
          aria-pressed={selectedOnly}
          onClick={() => {
            setSelectedOnly(!selectedOnly);
            resetFilter();
          }}
        >
          Selected only
        </Button>
      </div>
      {!inline && (
        <div className="file-browser-groups">
          <SegmentedControl
            label="File groups"
            value={group}
            onChange={(value) => {
              setGroup(value);
              resetFilter();
            }}
            options={groups.map(([value, label]) => ({
              value,
              label: (
                <>
                  {label}
                  <span>
                    {value === "all"
                      ? files.length
                      : files.filter((file) => fileGroup(file) === value)
                          .length}
                  </span>
                </>
              ),
            }))}
          />
        </div>
      )}
      <div className="file-browser-toolbar">
        <span>
          {inline
            ? `${visible.length} ${visible.length === 1 ? "file" : "files"}`
            : `${visible.length} ${visible.length === 1 ? "match" : "matches"}`}
          {inline &&
            hidden > 0 &&
            ` · ${hidden} selected outside this ${query && !status ? "search" : "filter"}`}
        </span>
        <div className="actions">
          <Button
            variant="quiet"
            disabled={
              disabled ||
              !visible.length ||
              visible.every((file) => selection.has(file.name))
            }
            onClick={() => bulk(true)}
          >
            Select {inline && !filtered ? "all" : "matching"}
          </Button>
          <Button
            variant="quiet"
            disabled={
              disabled || !visible.some((file) => selection.has(file.name))
            }
            onClick={() => bulk(false)}
          >
            Clear {inline && !filtered ? "all" : "matching"}
          </Button>
        </div>
        {actions && <div className="file-browser-file-actions">{actions}</div>}
      </div>
      <div className="file-browser-heading" aria-hidden={!inline}>
        <span />
        {inline ? (
          <>
            {heading("file", "File", ["A to Z", "Z to A"])}
            {inline.columns.map((column) =>
              column.rank ? (
                heading(
                  column.key,
                  column.label,
                  column.orders ?? ["ascending", "descending"],
                  column.title,
                  column.className,
                )
              ) : (
                <span
                  key={column.key}
                  className={column.className}
                  title={column.title}
                >
                  {column.label}
                </span>
              ),
            )}
          </>
        ) : (
          <>
            <span>File</span>
            <span>Map / contents</span>
            <span>Source</span>
          </>
        )}
      </div>
      <VirtualList
        key={`${group}:${query}:${selectedOnly}:${changedOnly}:${status}:${sort.key}:${sort.reversed}`}
        items={visible}
        itemKey={keyOf}
        label="Files to include in this pass"
        focusKey={focusName}
        onFocusReady={focus}
        empty={
          <div className="file-browser-empty">
            <strong>
              {files.length
                ? "No files match these filters."
                : "No supported files are available."}
            </strong>
            <p>
              {files.length
                ? "Your selection is retained."
                : "Prepare the game’s JSON data first."}
            </p>
            {!!files.length && (
              <Button
                variant="quiet"
                onClick={() => {
                  setGroup("all");
                  setQuery("");
                  setSelectedOnly(false);
                  setChangedOnly(false);
                  setStatus(null);
                  resetFilter();
                }}
              >
                Clear filters
              </Button>
            )}
          </div>
        }
      >
        {(file, index) => (
          <div
            className="file-browser-row"
            data-selected={selection.has(file.name)}
            onMouseDown={(event) => {
              if (event.shiftKey) event.preventDefault();
            }}
            onClick={(event) => {
              keyed.current = false;
              choose(file.name, event);
            }}
            onKeyDown={(event) => keyDown(event, index)}
          >
            <input
              type="checkbox"
              aria-label={`Include ${file.name}${file.title ? ": " + file.title : ""}`}
              disabled={disabled}
              checked={selection.has(file.name)}
              onClick={(event) => event.stopPropagation()}
              onChange={(event) => {
                keyed.current = false;
                choose(file.name, event.nativeEvent as MouseEvent, true);
              }}
            />
            <span
              className="file-browser-name"
              title={
                inline && file.title ? `${file.name}\n${file.title}` : file.name
              }
            >
              {inline ? (
                <span className="file-browser-name-line">
                  <span className="file-browser-name-text">{file.name}</span>
                  {inline.after?.(file)}
                </span>
              ) : (
                file.name
              )}
              {inline && file.title && <small>{file.title}</small>}
            </span>
            {inline ? (
              inline.columns.map((column) => column.cell(file))
            ) : (
              <>
                <span className="file-browser-title">
                  {file.title ||
                    (file.group === "database"
                      ? "Names & interface"
                      : "Dialogue & choices")}
                </span>
                <span
                  className={
                    changed.has(file.name) ? "file-browser-changed" : "muted"
                  }
                >
                  {changed.has(file.name) ? "Changed" : "Unchanged"}
                </span>
              </>
            )}
          </div>
        )}
      </VirtualList>
      {!inline && (
        <div className="file-browser-selection" aria-live="polite">
          <div>
            {/* One kind of file reads "3 maps selected"; a mix breaks down below. */}
            <strong>
              {counts.length === 1
                ? `${groupCount(counts[0].group, counts[0].count)} selected`
                : `${selected.length} selected`}
            </strong>
            {hidden > 0 && (
              <span className="muted"> · {hidden} outside this filter</span>
            )}
            {counts.length > 1 && (
              <span className="file-browser-counts">
                {counts
                  .map((item) => groupCount(item.group, item.count))
                  .join(" · ")}
              </span>
            )}
          </div>
          <div className="actions">
            <Button
              variant="quiet"
              disabled={disabled || !selected.length}
              onClick={() => {
                apply([], "Selection cleared.");
                anchor.current = null;
              }}
            >
              Clear selection
            </Button>
          </div>
          {!!selectedChanges && (
            <p className="file-browser-source-warning">
              {selectedChanges} selected{" "}
              {selectedChanges === 1 ? "source has" : "sources have"} changed.{" "}
              <Button
                variant="quiet"
                onClick={() => {
                  setGroup("all");
                  setQuery("");
                  setSelectedOnly(true);
                  setChangedOnly(true);
                  resetFilter();
                }}
              >
                Show changed sources
              </Button>
            </p>
          )}
          {changedOnly && (
            <Button
              variant="quiet"
              onClick={() => {
                setChangedOnly(false);
                resetFilter();
              }}
            >
              Show all source states
            </Button>
          )}
          {notice && <p role="status">{notice}</p>}
        </div>
      )}
      {inline && notice && (
        <span className="sr-only" role="status">
          {notice}
        </span>
      )}
    </div>
  );
}
