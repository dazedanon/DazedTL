/** Zoom and pan arithmetic for images shown side by side in scrolling panes. */

export interface Size {
  width: number;
  height: number;
}

export interface Point {
  x: number;
  y: number;
}

/** Fit, then the Zoom list's fixed scales. */
const steps = [0, 0.25, 0.5, 1, 2, 4];
/** The wheel stops at twice the list's largest step. */
const largest = 8;
/** How much one wheel notch, 100 pixels of scrolling, zooms. */
const notch = 1.25;

/** The scale Fit draws an image at: whole, as large as its pane allows. */
export const fitScale = (image: Size, pane: Size) =>
  Math.min(pane.width / image.width, pane.height / image.height);

/** The Zoom list's choices for a zoom, 0 being Fit: the fixed steps, with a
 * wheel zoom's value in its place among them, or in place of the step it
 * shows as. */
export const zoomChoices = (zoom: number) => {
  const label = zoomLabel(zoom);
  if (steps.some((step) => zoomLabel(step) === label))
    return steps.map((step) => (zoomLabel(step) === label ? zoom : step));
  return [...steps, zoom].sort((a, b) => a - b);
};

export const zoomLabel = (zoom: number) =>
  zoom ? `${Math.round(zoom * 100)}%` : "Fit";

/** The zoom a wheel turn moves to from `zoom`, which is Fit at `fit`: up to
 * the largest zoom, and down to the fit size or the smallest step, whichever
 * is smaller, where reaching the fit size gives Fit. */
export const wheelZoom = (
  zoom: number,
  fit: number,
  turn: { deltaY: number; deltaMode: number },
) => {
  // Lines and pages, which some mice and systems scroll by, as pixels.
  const pixels = turn.deltaY * [1, 40, 800][turn.deltaMode];
  const next = (zoom || fit) * notch ** (-pixels / 100);
  const smallest = Math.min(fit, steps[1]);
  if (next <= smallest) return smallest === fit ? 0 : smallest;
  return Math.min(next, largest);
};

/** Along one axis, where an image starts in its pane's scrolled content:
 * centered while it is smaller than the pane, at the start once larger. */
const start = (pane: number, image: number) => Math.max(0, (pane - image) / 2);

/** The image point, in the image's own pixels, under a point of a pane
 * that shows it at `scale` scrolled to `scroll`. */
export const imagePoint = (
  image: Size,
  scale: number,
  pane: Size,
  scroll: Point,
  pointer: Point,
): Point => ({
  x: (scroll.x + pointer.x - start(pane.width, image.width * scale)) / scale,
  y: (scroll.y + pointer.y - start(pane.height, image.height * scale)) / scale,
});

/** The scroll offsets that put an image point back under a point of the
 * pane once the image shows at `scale`, kept within the scrollable range. */
export const scrollTo = (
  image: Size,
  scale: number,
  pane: Size,
  point: Point,
  pointer: Point,
): Point => {
  const axis = (at: number, under: number, size: number, length: number) => {
    const shown = size * scale;
    const offset = at * scale + start(length, shown) - under;
    return Math.min(Math.max(offset, 0), Math.max(shown - length, 0));
  };
  return {
    x: axis(point.x, pointer.x, image.width, pane.width),
    y: axis(point.y, pointer.y, image.height, pane.height),
  };
};
