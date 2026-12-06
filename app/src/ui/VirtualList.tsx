import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { measured, rowOffsets, rowsShown, unmeasured } from "./virtualRows";

/** Variable-height rows keep enlarged text and wrapped paths fully readable.
 * Only the rows in view are drawn, and a row's height is known once it is. */
export function VirtualList<T>({
  items,
  itemKey,
  children,
  label,
  focusKey,
  onFocusReady,
  empty,
}: {
  items: T[];
  itemKey: (item: T) => string;
  children: (item: T, index: number) => ReactNode;
  label: string;
  focusKey?: string | null;
  onFocusReady?: (row: HTMLElement) => void;
  empty: ReactNode;
}) {
  const viewport = useRef<HTMLDivElement>(null);
  const rows = useRef(new Map<string, HTMLDivElement>());
  const [view, setView] = useState({
    top: 0,
    height: 400,
    estimate: 44,
    width: 0,
  });
  // Row heights are only valid for the width and font size they were measured at.
  const layout = `${view.width}:${view.estimate}`;
  const [drawn, setDrawn] = useState(unmeasured);
  const { heights, estimate } = drawn.layout === layout ? drawn : unmeasured;
  const keys = useMemo(() => items.map(itemKey), [items, itemKey]);
  const measuredOffsets = useMemo(
    () => rowOffsets(keys, heights, estimate ?? view.estimate),
    [keys, heights, estimate, view.estimate],
  );
  // While the scroll bar is held, the list keeps the length and the row
  // positions it was grabbed with, and takes up the rows measured meanwhile
  // on release. The browser drops a thumb drag's next move each time the
  // list's length changes, so a list that grew as its rows were first drawn
  // fell behind the pointer.
  const [grabbed, setGrabbed] = useState<{
    keys: string[];
    layout: string;
    offsets: number[];
  } | null>(null);
  // A screen that draws again while held hands over the same rows anew.
  const held = useMemo(
    () =>
      grabbed !== null &&
      grabbed.layout === layout &&
      grabbed.keys.length === keys.length &&
      grabbed.keys.every((key, index) => key === keys[index]),
    [grabbed, keys, layout],
  );
  const offsets = held ? grabbed!.offsets : measuredOffsets;
  const length = offsets[offsets.length - 1];
  const { start, end } = rowsShown(offsets, view.top, view.height);
  // Rows are drawn at their own height, measured or not, so beside the list's
  // end they are placed from it and the last row shows whole.
  const fromEnd = end === items.length && start > 0;
  // The row at the viewport's top edge as the scroll bar is let go, and how
  // far the list is scrolled into it.
  const released = useRef<{ key: string; inside: number } | null>(null);

  useLayoutEffect(() => {
    const element = viewport.current!;
    const observe = () => {
      // A hidden list has no size: it keeps its layout, and with it its
      // length and its place, for when it shows again.
      if (!element.clientWidth && !element.clientHeight) return;
      const style = getComputedStyle(element);
      const estimate = Math.max(32, parseFloat(style.fontSize) * 1.6 + 16);
      setView({
        top: element.scrollTop,
        height: element.clientHeight,
        estimate,
        width: element.clientWidth,
      });
    };
    const observer = new ResizeObserver(observe);
    observer.observe(element);
    observe();
    return () => observer.disconnect();
  }, []);
  useLayoutEffect(() => {
    const observer = new ResizeObserver((entries) => {
      const rows = entries.map(
        (entry) =>
          [
            (entry.target as HTMLElement).dataset.virtualKey!,
            entry.borderBoxSize[0]?.blockSize ||
              entry.target.getBoundingClientRect().height,
          ] as const,
      );
      setDrawn((previous) => measured(previous, layout, rows));
    });
    for (const row of rows.current.values()) observer.observe(row);
    return () => observer.disconnect();
  }, [start, end, keys, layout]);
  useLayoutEffect(() => {
    if (!focusKey) return;
    const index = keys.indexOf(focusKey);
    if (index < 0) return;
    const element = viewport.current!;
    if (
      offsets[index] < element.scrollTop ||
      offsets[index + 1] - offsets[index] > element.clientHeight
    )
      element.scrollTop = offsets[index];
    else if (offsets[index + 1] > element.scrollTop + element.clientHeight)
      element.scrollTop = offsets[index + 1] - element.clientHeight;
    setView((previous) =>
      previous.top === element.scrollTop
        ? previous
        : { ...previous, top: element.scrollTop },
    );
    const row = rows.current.get(focusKey);
    // Let wrapped rows preceding the target settle before releasing the focus
    // request; otherwise their measurements can move the new focus offscreen.
    if (row && keys.slice(start, index + 1).every((key) => heights.has(key)))
      onFocusReady?.(row);
  }, [focusKey, keys, heights, offsets, start, end, onFocusReady]);
  useEffect(() => {
    if (!grabbed) return;
    const release = () => {
      const element = viewport.current;
      // A list whose rows or layout changed while held has let go already.
      if (element && held) {
        const edge = element.getBoundingClientRect().top;
        let bottom = Infinity;
        for (const [key, row] of rows.current) {
          const box = row.getBoundingClientRect();
          if (box.bottom > edge && box.bottom < bottom) {
            bottom = box.bottom;
            released.current = { key, inside: edge - box.top };
          }
        }
      }
      setGrabbed(null);
    };
    // The page hears no move while the scroll bar is dragged, so a move with
    // no button down is a release it never heard of, as outside the window.
    const moved = (event: PointerEvent) => {
      if (!event.buttons) release();
    };
    const events = ["pointerup", "pointercancel", "blur"];
    for (const event of events) addEventListener(event, release);
    addEventListener("pointermove", moved);
    return () => {
      for (const event of events) removeEventListener(event, release);
      removeEventListener("pointermove", moved);
    };
  }, [grabbed, held]);
  useLayoutEffect(() => {
    // The rows measured while the scroll bar was held move the ones after
    // them; the row at the top stays where the user left it.
    const row = released.current;
    if (!row || held) return;
    released.current = null;
    const index = keys.indexOf(row.key);
    if (index < 0) return;
    const element = viewport.current!;
    element.scrollTop = offsets[index] + row.inside;
    setView((previous) =>
      previous.top === element.scrollTop
        ? previous
        : { ...previous, top: element.scrollTop },
    );
  }, [held, keys, offsets]);
  useLayoutEffect(() => {
    const element = viewport.current!;
    const maximum = Math.max(0, length - element.clientHeight);
    if (element.scrollTop > maximum) {
      element.scrollTop = maximum;
      setView((previous) => ({ ...previous, top: element.scrollTop }));
    }
  }, [length]);
  return (
    <div
      className="virtual-list"
      ref={viewport}
      role="list"
      aria-label={label}
      onScroll={(event) => {
        const top = event.currentTarget.scrollTop;
        setView((previous) => ({ ...previous, top }));
      }}
      onPointerDown={(event) => {
        // A press on the scroll bar lands on the list itself, not on a row.
        if (event.target === event.currentTarget)
          setGrabbed({ keys, layout, offsets });
      }}
    >
      {!items.length ? (
        empty
      ) : (
        <div
          className="virtual-list-length"
          role="presentation"
          style={{ height: length }}
        >
          <div
            className="virtual-list-rows"
            role="presentation"
            style={fromEnd ? { bottom: 0 } : { top: offsets[start] }}
          >
            {items.slice(start, end).map((item, index) => (
              <div
                key={keys[start + index]}
                role="listitem"
                aria-posinset={start + index + 1}
                aria-setsize={items.length}
                data-virtual-key={keys[start + index]}
                ref={(element) => {
                  if (element) rows.current.set(keys[start + index], element);
                  else rows.current.delete(keys[start + index]);
                }}
              >
                {children(item, start + index)}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
