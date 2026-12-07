import { type CSSProperties, useLayoutEffect, useState } from "react";
import {
  type Point,
  type Size,
  fitScale,
  imagePoint,
  scrollTo,
  wheelZoom,
} from "./panZoom";

/** Where each pane was last moved to by another's scroll, so the scroll
 * event that move causes isn't sent back: a pane with less to scroll would
 * otherwise pull the one being scrolled back to its own end. */
const followed = new WeakMap<HTMLElement, Point>();

/** Keep side-by-side panes on the same region as one is scrolled. */
export const syncScroll = (
  source: HTMLElement,
  panes: Iterable<HTMLElement | null>,
) => {
  const moved = followed.get(source);
  followed.delete(source);
  if (moved?.x === source.scrollLeft && moved.y === source.scrollTop) return;
  for (const pane of panes)
    if (
      pane &&
      pane !== source &&
      (pane.scrollLeft !== source.scrollLeft ||
        pane.scrollTop !== source.scrollTop)
    ) {
      const was = { x: pane.scrollLeft, y: pane.scrollTop };
      pane.scrollLeft = source.scrollLeft;
      pane.scrollTop = source.scrollTop;
      // A pane already at its end doesn't move, and sends no scroll event.
      if (pane.scrollLeft !== was.x || pane.scrollTop !== was.y)
        followed.set(pane, { x: pane.scrollLeft, y: pane.scrollTop });
    }
};

const sizeOf = (pane: HTMLElement): Size => ({
  width: pane.clientWidth,
  height: pane.clientHeight,
});

/** Panes that each show an image and zoom and scroll as one: the wheel
 * zooms at the pointer, dragging moves the picture, and scrolling one
 * scrolls the others. */
class LinkedPanes {
  private panes: (HTMLElement | null)[] = [];
  private images: readonly (Size | null)[] = [];
  /** The zoom the panes show, 0 being Fit. */
  private shown = 0;
  /** The zoom last asked for, which the panes show once React renders it. */
  private wanted = 0;
  /** The image point to keep under a pane's point once the zoom shows. */
  private anchor: { index: number; point: Point; pointer: Point } | null = null;
  private drag: {
    id: number;
    x: number;
    y: number;
    left: number;
    top: number;
  } | null = null;
  private refs = new Map<number, (element: HTMLElement | null) => () => void>();

  constructor(private setZoom: (zoom: number) => void) {}

  /** Zoom to `zoom`, keeping what is under `pointer` of pane `index` there;
   * the pane's center when no pointer is given. */
  zoomAt(zoom: number, index: number, pointer?: Point) {
    if (zoom === this.wanted) return;
    const pane = this.panes[index],
      image = this.images[index];
    if (pane && image) {
      const at = pointer ?? {
        x: pane.clientWidth / 2,
        y: pane.clientHeight / 2,
      };
      // The panes still show the last rendered zoom, however many turns
      // have asked for others since.
      this.anchor = {
        index,
        pointer: at,
        point: imagePoint(
          image,
          this.scale(this.shown, index),
          sizeOf(pane),
          { x: pane.scrollLeft, y: pane.scrollTop },
          at,
        ),
      };
    }
    this.wanted = zoom;
    this.setZoom(zoom);
  }

  /** After each render: scroll the panes to a new zoom's anchor, and mark
   * what can be dragged, which a loaded or replaced image changes too. */
  rendered(zoom: number, images: readonly (Size | null)[]) {
    this.images = images;
    if (zoom !== this.shown) {
      this.shown = zoom;
      const anchor = this.anchor;
      this.anchor = null;
      const pane = anchor && this.panes[anchor.index],
        image = anchor && images[anchor.index];
      if (anchor && pane && image) {
        const at = scrollTo(
          image,
          this.scale(zoom, anchor.index),
          sizeOf(pane),
          anchor.point,
          anchor.pointer,
        );
        for (const each of this.panes)
          if (each) {
            each.scrollLeft = at.x;
            each.scrollTop = at.y;
          }
      }
    }
    this.refresh();
  }

  /** Mark the panes whose picture is larger than they are as draggable. */
  private refresh() {
    for (const pane of this.panes) {
      if (!pane || pane.dataset.pan === "grabbing") continue;
      if (
        pane.scrollWidth > pane.clientWidth ||
        pane.scrollHeight > pane.clientHeight
      )
        pane.dataset.pan = "grab";
      else delete pane.dataset.pan;
    }
  }

  /** The ref of pane `index`, which listens to it while it is mounted. */
  ref(index: number) {
    let ref = this.refs.get(index);
    if (!ref) {
      ref = (element) => this.attach(index, element);
      this.refs.set(index, ref);
    }
    return ref;
  }

  private scale(zoom: number, index: number) {
    const pane = this.panes[index],
      image = this.images[index];
    return zoom || (pane && image ? fitScale(image, sizeOf(pane)) : 1);
  }

  private attach(index: number, pane: HTMLElement | null) {
    if (!pane) return () => {};
    this.panes[index] = pane;
    const inside = (event: MouseEvent): Point => {
      const box = pane.getBoundingClientRect();
      return {
        x: event.clientX - box.left - pane.clientLeft,
        y: event.clientY - box.top - pane.clientTop,
      };
    };
    const wheel = (event: WheelEvent) => {
      const image = this.images[index];
      if (!image || !event.deltaY) return;
      event.preventDefault();
      const fit = fitScale(image, sizeOf(pane));
      this.zoomAt(wheelZoom(this.wanted, fit, event), index, inside(event));
    };
    const down = (event: PointerEvent) => {
      const at = inside(event);
      // A press on a scrollbar drags the scrollbar.
      const onPicture = at.x < pane.clientWidth && at.y < pane.clientHeight;
      if (event.button !== 0 || !pane.dataset.pan || !onPicture) return;
      event.preventDefault();
      pane.setPointerCapture(event.pointerId);
      this.drag = {
        id: event.pointerId,
        x: event.clientX,
        y: event.clientY,
        left: pane.scrollLeft,
        top: pane.scrollTop,
      };
      pane.dataset.pan = "grabbing";
    };
    const move = (event: PointerEvent) => {
      const drag = this.drag;
      if (drag?.id !== event.pointerId) return;
      pane.scrollLeft = drag.left - (event.clientX - drag.x);
      pane.scrollTop = drag.top - (event.clientY - drag.y);
    };
    const up = (event: PointerEvent) => {
      if (this.drag?.id !== event.pointerId) return;
      this.drag = null;
      delete pane.dataset.pan;
      this.refresh();
    };
    const scroll = () => syncScroll(pane, this.panes);
    // A dragged image would start the browser's own drag and drop.
    const dragStart = (event: DragEvent) => event.preventDefault();
    const resize = new ResizeObserver(() => this.refresh());
    resize.observe(pane);
    const removers = [() => resize.disconnect()];
    const on = <K extends keyof HTMLElementEventMap>(
      type: K,
      listener: (event: HTMLElementEventMap[K]) => void,
      options?: AddEventListenerOptions,
    ) => {
      pane.addEventListener(type, listener, options);
      removers.push(() => pane.removeEventListener(type, listener));
    };
    on("wheel", wheel, { passive: false });
    on("pointerdown", down);
    on("pointermove", move);
    on("pointerup", up);
    on("pointercancel", up);
    on("scroll", scroll);
    on("dragstart", dragStart);
    return () => {
      for (const remove of removers) remove();
      if (this.panes[index] === pane) this.panes[index] = null;
    };
  }
}

/** Zoom for images shown side by side, each in a scrolling pane, 0 being
 * Fit: give `pane(index)` as each pane's ref and `imageStyle(index)` as its
 * image's style, in the order of `images`, the sizes the images are drawn
 * at, null while one loads. */
export function useLinkedZoom(images: readonly (Size | null)[]) {
  const [zoom, setZoom] = useState(0);
  const [linked] = useState(() => new LinkedPanes(setZoom));
  useLayoutEffect(() => linked.rendered(zoom, images));
  return {
    zoom,
    /** Zoom to a choice from the Zoom list, about the panes' centers. */
    choose: (next: number) => linked.zoomAt(next, 0),
    pane: (index: number) => linked.ref(index),
    imageStyle: (index: number): CSSProperties => {
      const image = images[index];
      return zoom && image
        ? { width: image.width * zoom, height: image.height * zoom }
        : { width: "100%", height: "100%" };
    },
  };
}
