import {
  createContext,
  useContext,
  useId,
  useLayoutEffect,
  useRef,
  type ComponentProps,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
} from "react";
import { Button } from "./Button";
import { placeOnOpen, placePopover } from "./popoverPlacement";
import { useRefocus } from "./useRefocus";

const MenuContext = createContext<{
  close: () => void;
  /** Arms the list to refocus if this item's row leaves it. */
  refocus: (item: HTMLElement | null) => void;
}>({ close: () => {}, refocus: () => {} });

/** Centers the current item, such as the chosen model, in a long open list. */
const revealCurrent = (popup: HTMLElement | null) => {
  const item = popup?.querySelector<HTMLElement>(
    "[role=menuitem][aria-current]",
  );
  if (popup && item)
    popup.scrollTop =
      item.offsetTop - (popup.clientHeight - item.offsetHeight) / 2;
};

/**
 * The list of actions a menu shows in the top layer: it closes on a choice,
 * Escape or a click elsewhere, arrow keys move between its items, and it
 * focuses its search, current or first item as it opens.
 */
function MenuPopup({
  label,
  popup,
  place,
  onOpen,
  onClose,
  children,
  ...props
}: {
  label: string;
  popup: RefObject<HTMLDivElement | null>;
  place: () => void;
  onOpen?: () => void;
  /** Runs after the list closes, before focus returns where it was. */
  onClose: () => void;
  children: ReactNode;
} & Pick<ComponentProps<"div">, "id">) {
  const items = () => [
    ...(popup.current?.querySelectorAll<HTMLButtonElement>(
      "[role=menuitem]:not(:disabled)",
    ) || []),
  ];
  const refocus = useRefocus(items);
  const search = () =>
    popup.current?.querySelector<HTMLInputElement>("[data-menu-search]");
  const keys = (event: KeyboardEvent) => {
    const all = items();
    // Typing stays in the search field; Down moves into its matches and Up
    // from the first match returns to it.
    if (document.activeElement === search()) {
      if (event.key !== "ArrowDown" || !all.length) return;
      event.preventDefault();
      all[0].focus();
      return;
    }
    const index = all.indexOf(document.activeElement as HTMLButtonElement);
    if (event.key === "ArrowUp" && index === 0 && search()) {
      event.preventDefault();
      search()!.focus();
      return;
    }
    const next =
      event.key === "ArrowDown"
        ? (index + 1) % all.length
        : event.key === "ArrowUp"
          ? (index - 1 + all.length) % all.length
          : event.key === "Home"
            ? 0
            : event.key === "End"
              ? all.length - 1
              : null;
    if (next === null || !all.length) return;
    event.preventDefault();
    all[next].focus();
  };
  return (
    <MenuContext.Provider
      value={{ close: () => popup.current?.hidePopover(), refocus }}
    >
      <div
        {...props}
        ref={popup}
        popover="auto"
        role="menu"
        aria-label={label}
        className="menu-list"
        onKeyDown={keys}
        onBeforeToggle={(event) => placeOnOpen(event, place)}
        onToggle={(event) => {
          if (event.newState !== "open") {
            refocus(null);
            onClose();
            return;
          }
          onOpen?.();
          revealCurrent(popup.current);
          // onOpen may reset a filter, which renders after this event.
          requestAnimationFrame(() => revealCurrent(popup.current));
          (
            search() ||
            items().find((item) => item.hasAttribute("aria-current")) ||
            items()[0]
          )?.focus({ preventScroll: true });
        }}
      >
        {children}
      </div>
    </MenuContext.Provider>
  );
}

/** Whether focus is lost or still in the closed list, so it may return. */
const focusLeftIn = (popup: HTMLElement | null) =>
  document.activeElement === document.body ||
  !!popup?.contains(document.activeElement);

/** A button that opens a list of actions, as MenuPopup says. */
export function Menu({
  trigger,
  label,
  align = "end",
  onOpen,
  children,
  ...button
}: Omit<ComponentProps<typeof Button>, "children" | "popoverTarget"> & {
  trigger: ReactNode;
  /** Names the list for assistive technology. */
  label: string;
  align?: "start" | "end";
  /** Loads items that are only needed while the list is open. */
  onOpen?: () => void;
  children: ReactNode;
}) {
  const id = useId();
  const anchor = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  return (
    <>
      <Button {...button} ref={anchor} popoverTarget={id} aria-haspopup="menu">
        {trigger}
      </Button>
      <MenuPopup
        id={id}
        label={label}
        popup={list}
        place={() => {
          if (list.current && anchor.current)
            placePopover(list.current, anchor.current, { align, fit: true });
        }}
        onOpen={() => {
          anchor.current?.setAttribute("aria-expanded", "true");
          onOpen?.();
        }}
        onClose={() => {
          anchor.current?.setAttribute("aria-expanded", "false");
          // Return focus to the trigger unless a choice moved it elsewhere.
          if (focusLeftIn(list.current))
            anchor.current?.focus({ preventScroll: true });
        }}
      >
        {children}
      </MenuPopup>
    </>
  );
}

/**
 * A list of actions opened at a point, such as by a right-click, while `at`
 * is set; `onClose` clears it. Focus returns to where it was before.
 * `held` says the button that opened it is still down: Linux opens context
 * menus on the press, and a list shown then would take the release outside
 * it for a click elsewhere and close, so it shows once the button is up.
 */
export function ContextMenu({
  at,
  label,
  onClose,
  children,
}: {
  at: { x: number; y: number; held?: boolean } | null;
  label: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const list = useRef<HTMLDivElement>(null);
  const before = useRef<HTMLElement | null>(null);
  // While a list waits for its button's release, the close of the one the
  // press dismissed must not clear it.
  const waiting = useRef(false);
  useLayoutEffect(() => {
    const popup = list.current;
    if (!at || !popup) return;
    before.current = document.activeElement as HTMLElement | null;
    // A second right-click moves the open list to its point.
    if (popup.matches(":popover-open")) popup.hidePopover();
    if (!at.held) {
      popup.showPopover();
      return;
    }
    waiting.current = true;
    let timer = 0;
    // The release's own events end before the list shows.
    const release = () => {
      timer = window.setTimeout(() => {
        waiting.current = false;
        popup.showPopover();
      });
    };
    window.addEventListener("pointerup", release, { once: true });
    return () => {
      waiting.current = false;
      window.removeEventListener("pointerup", release);
      window.clearTimeout(timer);
    };
  }, [at]);
  return (
    <MenuPopup
      label={label}
      popup={list}
      place={() => {
        if (list.current && at)
          placePopover(
            list.current,
            { getBoundingClientRect: () => new DOMRect(at.x, at.y, 0, 0) },
            { gap: 0, fit: true },
          );
      }}
      onClose={() => {
        if (waiting.current) return;
        if (focusLeftIn(list.current))
          before.current?.focus({ preventScroll: true });
        onClose();
      }}
    >
      {at && children}
    </MenuPopup>
  );
}

export function MenuItem({
  onSelect,
  current = false,
  keepOpen = false,
  description,
  children,
  ...button
}: Omit<ComponentProps<"button">, "onClick" | "role"> & {
  onSelect: () => void;
  /** A line under the item: what it does, or why it is unavailable. */
  description?: ReactNode;
  /** Marks the item that matches the present state, such as the open project. */
  current?: boolean;
  /** Leaves the list open, such as for an item that removes its own row;
      focus then moves to the item taking its place. */
  keepOpen?: boolean;
}) {
  const { close, refocus } = useContext(MenuContext);
  const node = useRef<HTMLButtonElement>(null);
  // Items that load after the list opens, such as models, reveal themselves.
  useLayoutEffect(() => {
    if (current) revealCurrent(node.current?.closest(":popover-open") ?? null);
  }, [current]);
  return (
    <button
      type="button"
      {...button}
      ref={node}
      role="menuitem"
      aria-current={current || undefined}
      className={`menu-item ${description ? "menu-item--described" : ""} ${button.className || ""}`}
      onClick={(event) => {
        if (keepOpen) refocus(event.currentTarget);
        else close();
        onSelect();
      }}
    >
      {description ? (
        <>
          <span>{children}</span>
          <small className="menu-item-description">{description}</small>
        </>
      ) : (
        children
      )}
    </button>
  );
}

/** Filters a long menu's items; the menu focuses it when opened, including
    when items load after opening. Enter submits the typed value when the
    menu accepts one. */
export function MenuSearch({
  value,
  onChange,
  label,
  placeholder = "Search…",
  onSubmit,
}: {
  value: string;
  onChange: (value: string) => void;
  label: string;
  placeholder?: string;
  onSubmit?: () => void;
}) {
  const { close } = useContext(MenuContext);
  const input = useRef<HTMLInputElement>(null);
  useLayoutEffect(() => {
    if (input.current?.closest(":popover-open")) input.current.focus();
  }, []);
  return (
    <input
      ref={input}
      type="search"
      data-menu-search
      className="menu-search"
      aria-label={label}
      placeholder={placeholder}
      value={value}
      onChange={(event) => onChange(event.target.value)}
      onKeyDown={(event) => {
        if (event.key !== "Enter" || !onSubmit || !value.trim()) return;
        event.preventDefault();
        close();
        onSubmit();
      }}
    />
  );
}

export const MenuSeparator = () => (
  <div className="menu-separator" role="separator" />
);
