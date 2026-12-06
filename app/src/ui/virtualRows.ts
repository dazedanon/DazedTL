/** Row geometry of a [VirtualList](VirtualList.tsx), which draws only the rows
 * in view: how tall the rows it has not drawn are taken to be, where each row
 * starts, and which rows a viewport shows. */

export type Measured = {
  /** The width and font size the heights were measured at. */
  layout: string;
  heights: ReadonlyMap<string, number>;
  /** The height of a row not drawn yet: the average of the first rows drawn,
   * and null until then. It stays as first set, so the rows above a viewport
   * keep their place while others are measured. */
  estimate: number | null;
};

export const unmeasured: Measured = {
  layout: "",
  heights: new Map(),
  estimate: null,
};

/** `previous` with the heights of the rows just drawn, as [key, height]; the
 * same object when they change nothing. Heights measured at another layout
 * are dropped. */
export function measured(
  previous: Measured,
  layout: string,
  drawn: Iterable<readonly [string, number]>,
): Measured {
  const current = previous.layout === layout ? previous : unmeasured;
  let heights: Map<string, number> | undefined;
  for (const [key, height] of drawn)
    if (height && current.heights.get(key) !== height)
      (heights ??= new Map(current.heights)).set(key, height);
  if (!heights) return previous;
  let estimate = current.estimate;
  if (estimate === null) {
    estimate = 0;
    for (const height of heights.values()) estimate += height / heights.size;
  }
  return { layout, heights, estimate };
}

/** Where each row starts, then where the last one ends: the list's length.
 * A row without a measured height is `estimate` tall. */
export function rowOffsets(
  keys: readonly string[],
  heights: ReadonlyMap<string, number>,
  estimate: number,
): number[] {
  const offsets = [0];
  for (const key of keys)
    offsets.push(offsets[offsets.length - 1] + (heights.get(key) || estimate));
  return offsets;
}

/** The rows to draw for a viewport `height` tall scrolled to `top`, with a
 * few spare ones either side: from `start` up to, not including, `end`. */
export function rowsShown(
  offsets: readonly number[],
  top: number,
  height: number,
): { start: number; end: number } {
  const count = offsets.length - 1;
  let start = 0;
  while (start < count && offsets[start + 1] < top) start++;
  let end = start;
  while (end < count && offsets[end] < top + height) end++;
  return { start: Math.max(0, start - 6), end: Math.min(count, end + 6) };
}
