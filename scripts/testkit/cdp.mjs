// Drives a running DazedTL window over the DevTools protocol, as the live
// test and test scenarios do: clicks controls by accessible name with real
// mouse input, types as keyboard input, calls the backend as the interface
// does, and takes screenshots.
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";

export const message = (error) =>
  error instanceof Error ? error.message : String(error);

/**
 * Polls `check` every `interval` milliseconds until it returns a truthy
 * value.
 */
export async function until(
  description,
  check,
  timeout = 30_000,
  interval = 250,
) {
  const deadline = Date.now() + timeout;
  let last;
  for (;;) {
    try {
      const value = await check();
      if (value) return value;
    } catch (error) {
      last = error;
    }
    if (Date.now() > deadline)
      throw new Error(
        `Timed out after ${timeout / 1000}s waiting for ${description}.` +
          (last ? ` Last error: ${message(last)}` : ""),
      );
    await delay(interval);
  }
}

/** The protocol version the interface of the install at `root` speaks. */
export const protocolVersion = (root) =>
  JSON.parse(
    fs.readFileSync(
      path.join(root, "backend/dazedtl/api/protocol.json"),
      "utf8",
    ),
  ).version;

export class Page {
  /**
   * Connects to the window of the install at `root`, or with `node`, to its
   * Electron main process. Another app on the same port, such as another
   * session's, is never driven.
   * @param {number} port
   * @param {{ root: string, node?: boolean }} options
   */
  static async connect(port, { root, node = false }) {
    // Chromium and Node may spell the same file URL differently.
    const spelling = (url) => {
      const value = decodeURI(url);
      return process.platform === "win32" ? value.toLowerCase() : value;
    };
    // The window names the page by its real path, past any linked folder
    // such as a worktree's .runtime shared with the main checkout.
    const own = spelling(
      pathToFileURL(
        path.join(fs.realpathSync.native(root), "app/dist/index.html"),
      ).href,
    );
    const target = await until(
      "DazedTL to accept DevTools connections",
      async () => {
        const targets = await (
          await fetch(`http://127.0.0.1:${port}/json/list`)
        ).json();
        // The main process's inspector lists no pages; its port is the one
        // the app reported taking (see debugArgs in app.mjs).
        if (node) return targets.find((item) => item.type === "node");
        const pages = targets.filter((item) => item.type === "page");
        if (pages.length && !pages.some((item) => spelling(item.url) === own))
          throw new Error(
            `Port ${port} serves another app (${pages.map((item) => item.url).join(", ")}).`,
          );
        return pages.find((item) => spelling(item.url) === own);
      },
      60_000,
    );
    const socket = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
      socket.addEventListener("open", resolve, { once: true });
      socket.addEventListener(
        "error",
        () => reject(new Error("DevTools connection failed.")),
        { once: true },
      );
    });
    return new Page(socket, protocolVersion(root));
  }

  constructor(socket, protocol) {
    this.socket = socket;
    this.protocol = protocol;
    this.serial = 0;
    this.pending = new Map();
    socket.addEventListener("message", (event) => {
      const reply = JSON.parse(String(event.data));
      const task = this.pending.get(reply.id);
      if (!task) return;
      this.pending.delete(reply.id);
      if (reply.error)
        task.reject(new Error(`${task.method}: ${reply.error.message}`));
      else task.resolve(reply.result);
    });
    socket.addEventListener("close", () => {
      for (const task of this.pending.values())
        task.reject(new Error("The window closed."));
      this.pending.clear();
    });
  }

  /** Sends a DevTools command; with `timeout`, fails with `late` when the
   * reply takes longer. */
  send(method, params = {}, { timeout = 0, late = "" } = {}) {
    const id = ++this.serial;
    return new Promise((resolve, reject) => {
      const timer =
        timeout &&
        setTimeout(() => {
          this.pending.delete(id);
          reject(new Error(late || `${method} got no reply in time.`));
        }, timeout);
      const settle = (done) => (value) => {
        clearTimeout(timer);
        done(value);
      };
      this.pending.set(id, {
        method,
        resolve: settle(resolve),
        reject: settle(reject),
      });
      this.socket.send(JSON.stringify({ id, method, params }));
    });
  }

  async evaluate(expression) {
    const { result, exceptionDetails } = await this.send("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });
    if (exceptionDetails)
      throw new Error(
        exceptionDetails.exception?.description || exceptionDetails.text,
      );
    return result.value;
  }

  /** Saves a PNG of the window to `file`. */
  async shot(file) {
    // A screenshot waits for the window's next frame, which never comes
    // while the window can't paint, such as under a lock screen.
    const { data } = await this.send(
      "Page.captureScreenshot",
      { format: "png" },
      {
        timeout: 30_000,
        late: "The window drew no frame to capture within 30 s, as when a lock screen covers the display; start a virtual compositor with --no-lockscreen.",
      },
    );
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, Buffer.from(data, "base64"));
  }

  /** Calls the backend through the window, as the interface does. */
  async call(method, params = {}) {
    const reply = await this.evaluate(
      `window.dazedtl.call(${JSON.stringify(this.protocol)}, ${JSON.stringify(method)}, ${JSON.stringify(params)})`,
    );
    if (!reply.ok) throw new Error(`${method}: ${reply.error.message}`);
    return reply.value;
  }

  text() {
    return this.evaluate("document.body.innerText");
  }

  waitText(text, timeout = 60_000) {
    return until(
      `"${text}" to show`,
      async () => (await this.text()).includes(text),
      timeout,
    );
  }

  /** Waits until the app runs no operation, such as Apply's follow-up work. */
  idle(timeout = 5 * 60_000) {
    return until(
      "the app to finish its work",
      async () => !(await this.call("workspace_snapshot")).application.running,
      timeout,
    );
  }

  /**
   * The center of the enabled control whose accessible name matches, when it
   * shows uncovered, stays put and stays enabled for two frames, after
   * scrolling it into view; otherwise null. A menu draws before it moves
   * beside its button.
   * @param {string | RegExp} name
   */
  locate(name) {
    const pattern =
      typeof name === "string"
        ? `^${name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}$`
        : name.source;
    return this.evaluate(`(async () => {
      const pattern = new RegExp(${JSON.stringify(pattern)});
      const label = (element) =>
        (element.getAttribute("aria-label") || element.textContent).replace(/\\s+/g, " ").trim();
      // :disabled also matches a control inside a disabled fieldset, which
      // ignores clicks while its own disabled property stays false; a label
      // clicks its control, and an inert page ignores every click.
      const enabled = (element) =>
        !element.matches(":disabled") &&
        !element.control?.matches(":disabled") &&
        !element.closest("[inert]") &&
        element.getAttribute("aria-disabled") !== "true";
      const found = [
        ...document.querySelectorAll("button, a, label, input[type=checkbox], [role=button], [role=tab], [role=radio], [role=option], [role=menuitem]"),
      ].find(
        (element) =>
          element.getClientRects().length &&
          pattern.test(label(element)) &&
          enabled(element),
      );
      if (!found) return null;
      found.scrollIntoView({ block: "center" });
      const center = () => {
        const box = found.getBoundingClientRect();
        return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
      };
      const { x, y } = center();
      // A window that draws no frames waits a moment instead.
      const frame = () =>
        new Promise((resolve) => {
          requestAnimationFrame(resolve);
          setTimeout(resolve, 100);
        });
      await frame();
      await frame();
      const now = center();
      if (now.x !== x || now.y !== y || !enabled(found)) return null;
      const top = document.elementFromPoint(x, y);
      return top && (top === found || found.contains(top)) ? { x, y } : null;
    })()`);
  }

  /**
   * Clicks the enabled control whose accessible name matches, with mouse input
   * at its center, so a covered or disabled control fails as it would for a user.
   * @param {string | RegExp} name
   */
  async click(name, timeout = 60_000) {
    const at = await until(
      `an enabled "${name}" control`,
      () => this.locate(name),
      timeout,
    );
    for (const type of ["mousePressed", "mouseReleased"])
      await this.send("Input.dispatchMouseEvent", {
        type,
        x: at.x,
        y: at.y,
        button: "left",
        clickCount: 1,
      });
  }

  /** Types into a field as keyboard input. */
  async type(selector, text) {
    await until(`${selector} to show`, () =>
      this.evaluate(
        `!!document.querySelector(${JSON.stringify(selector)})?.getClientRects().length`,
      ),
    );
    await this.evaluate(
      `document.querySelector(${JSON.stringify(selector)}).focus()`,
    );
    await this.send("Input.insertText", { text });
  }

  /**
   * Waits until the window has taken the size the app gives it, through the
   * app's main process at inspector port `inspect`. A window manager
   * maximizes a window a moment after it shows, so a click aimed before
   * that lands where a control was; Linux without the testkit's own compositor
   * (DAZEDTL_TEST_MANAGED_WINDOW), as under Xvfb, has no window manager
   * to wait for.
   * @param {{ root: string, inspect: number }} options
   */
  async settle({ root, inspect }) {
    const main = await Page.connect(inspect, { root, node: true });
    try {
      await until("the window to take its full size", async () => {
        const bounds = await main.evaluate(`(() => {
          const window = process.mainModule.require("electron").BrowserWindow.getAllWindows()[0];
          const managed = process.platform !== "linux" || !!process.env.DAZEDTL_TEST_MANAGED_WINDOW;
          return window && (!managed || window.isMaximized()) ? window.getContentBounds() : null;
        })()`);
        if (!bounds) return false;
        const [width, height] = await this.evaluate(
          "[innerWidth, innerHeight]",
        );
        return width === bounds.width && height === bounds.height;
      });
    } finally {
      main.close();
    }
  }

  /**
   * Restores the window from maximized and sizes it to `width` by `height`
   * pixels, frame included, as a user dragging its edge would, through the
   * app's main process at inspector port `inspect`; the app's minimum size
   * (app/electron/window-size.cjs) stops a smaller one, and a larger one
   * than the screen's work area is refused. Resolves with the
   * page's size once it has taken the window's.
   * @param {number} width
   * @param {number} height
   * @param {{ root: string, inspect: number }} options
   */
  async resize(width, height, { root, inspect }) {
    const main = await Page.connect(inspect, { root, node: true });
    const window = `process.mainModule.require("electron").BrowserWindow.getAllWindows()[0]`;
    try {
      // The window manager holds a window inside its screen's work area, so
      // a larger size would never come.
      const area = await main.evaluate(`(() => {
        const { screen } = process.mainModule.require("electron");
        const { width, height } = screen.getDisplayMatching(${window}.getBounds()).workArea;
        return { width, height };
      })()`);
      if (width > area.width || height > area.height)
        throw new Error(
          `The screen's work area is ${area.width}x${area.height}, so the window can't be ${width}x${height}.`,
        );
      // A window manager restores a window a moment after it is asked, and
      // a size set before that gives way to the restored one.
      await main.evaluate(`${window}.unmaximize()`);
      await until("the window to leave its maximized size", () =>
        main.evaluate(`!${window}.isMaximized()`),
      );
      // A window manager may keep room for its own frame and stop short of
      // the size asked; once the size holds still that long, it won't come.
      const stall = 2000;
      let held = { size: "", since: Date.now() };
      const reached = await until(
        "the window to take its new size",
        async () => {
          const bounds = await main.evaluate(`(() => {
          const window = ${window};
          const [minWidth, minHeight] = window.getMinimumSize();
          const wanted = [Math.max(${width}, minWidth), Math.max(${height}, minHeight)];
          const [width, height] = window.getSize();
          if (width !== wanted[0] || height !== wanted[1]) {
            window.setSize(...wanted);
            return { held: width + "x" + height };
          }
          return window.getContentBounds();
        })()`);
          if (bounds.held) {
            if (bounds.held !== held.size)
              held = { size: bounds.held, since: Date.now() };
            return Date.now() - held.since >= stall ? bounds : false;
          }
          const [innerWidth, innerHeight] = await this.evaluate(
            "[innerWidth, innerHeight]",
          );
          return innerWidth === bounds.width && innerHeight === bounds.height
            ? { width: innerWidth, height: innerHeight }
            : false;
        },
      );
      if (reached.held)
        throw new Error(
          `The window manager holds the window at ${reached.held}, short of ${width}x${height}; give a size it allows.`,
        );
      return reached;
    } finally {
      main.close();
    }
  }

  close() {
    this.socket.close();
  }
}
