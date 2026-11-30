// A private virtual display on Linux, so a test app's windows stay off the
// developer's desktop: a virtual KWin with Xwayland in its own session bus.
// Several sessions may start one at a time, so the display is the one whose
// X lock and Xwayland belong to this KWin's process group, never just a new
// socket. The display keeps its own files in a folder of its own, so the
// user's are never touched, and the app it shows keeps its environment.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import crypto from "node:crypto";
import { until } from "./cdp.mjs";
import { groupOf, spawnGroup, stopGroup } from "./group.mjs";

const sockets = "/tmp/.X11-unix";
const displays = () =>
  new Set(
    fs
      .readdirSync(sockets)
      .filter((name) => /^X\d+$/.test(name))
      .map((name) => name.slice(1)),
  );

/** Process groups of every X server run by `program`, by display number. */
function servers(program) {
  const found = new Map();
  for (const pid of fs.readdirSync("/proc")) {
    if (!/^\d+$/.test(pid)) continue;
    try {
      const args = fs.readFileSync(`/proc/${pid}/cmdline`, "utf8").split("\0");
      if (path.basename(args[0] || "") !== program) continue;
      const display = args.find((arg) => /^:\d+$/.test(arg));
      if (display) found.set(display.slice(1), groupOf(pid));
    } catch {
      // Exited, or another user's process.
    }
  }
  return found;
}

/** The process group of the server that locked display `number`, if any. */
function lockGroup(number) {
  try {
    return groupOf(
      Number(fs.readFileSync(`/tmp/.X${number}-lock`, "utf8").trim()),
    );
  } catch {
    return null; // Not locked yet, or its server exited.
  }
}

/**
 * The display `DISPLAY` names when an Xvfb serves it, as under xvfb-run on
 * CI; never a desktop's own display, which a test window would draw on.
 */
export function virtualDisplay() {
  const number = /^:(\d+)(\.\d+)?$/.exec(process.env.DISPLAY || "")?.[1];
  return number && servers("Xvfb").has(number)
    ? { env: { DISPLAY: `:${number}` } }
    : null;
}

/**
 * A name for a private display that no other run shares: KWin locks
 * /run/user/<uid>/<name>.lock, so the work folder's last part alone, which two
 * runs may have in common, is not enough.
 */
export function displayName(/** @type {string} */ work) {
  const part = path
    .basename(work)
    .replace(/[^\w.-]+/g, "_")
    .slice(0, 24);
  return `dazedtl-${part}-${crypto.randomBytes(3).toString("hex")}`;
}

/**
 * Starts a virtual KWin named `name` and returns its display. Its log goes to
 * `log`. It ends with this process unless it is to `outlive` it.
 * @param {{ name: string, log: string, width?: number, height?: number, outlive?: boolean }} options
 */
export async function startDisplay({
  name,
  log,
  width = 1400,
  height = 1000,
  outlive = false,
}) {
  if (process.platform !== "linux")
    throw new Error("A private display needs Linux with KWin.");
  if (spawnSync("which", ["kwin_wayland"]).status !== 0)
    throw new Error("A private display needs kwin_wayland.");
  // A sandbox such as Claude Code's bwrap leaves /tmp read-only, where the
  // bus and X sockets go, and hides /dev/dri, without which KWin crashes.
  const sandboxed = (() => {
    if (!fs.existsSync("/dev/dri")) return "/dev/dri is missing";
    try {
      fs.accessSync("/tmp", fs.constants.W_OK);
      return null;
    } catch {
      return "/tmp is read-only";
    }
  })();
  if (sandboxed)
    throw new Error(
      `A private display cannot start here: ${sandboxed}. Run scenarios outside the sandbox.`,
    );
  // A private /tmp, such as a systemd unit's PrivateTmp, is this user's own
  // and starts without the X socket folder the system makes in a shared one,
  // and KWin makes no X socket without it.
  if (fs.statSync("/tmp").uid === process.getuid?.())
    try {
      fs.mkdirSync(sockets);
      fs.chmodSync(sockets, 0o1777);
    } catch (error) {
      if (error.code !== "EEXIST") throw error;
    }
  try {
    fs.accessSync(sockets, fs.constants.W_OK);
  } catch {
    throw new Error(
      `A private display cannot start here: KWin can't make its X socket in ${sockets}.`,
    );
  }
  const output = fs.openSync(log, "a");
  const child = spawnGroup(
    "dbus-run-session",
    [
      "--",
      "kwin_wayland",
      "--virtual",
      "--xwayland",
      // A lock screen would stop the window from drawing frames.
      "--no-lockscreen",
      "--socket",
      name,
      "--width",
      String(width),
      "--height",
      String(height),
    ],
    {
      stdio: ["ignore", output, output],
      outlive,
      // KWin, its Xwayland and their graphics library would otherwise keep
      // output settings, session caches and shader caches in the user's own
      // KDE and cache files.
      folder: path.join(
        process.env.XDG_RUNTIME_DIR || os.tmpdir(),
        `${name}.files`,
      ),
    },
  );
  fs.closeSync(output);
  let exited = false;
  child.on("exit", () => (exited = true));
  child.unref();
  const group = child.pid;
  try {
    // KWin listens on two X sockets, whose lock files name it, before
    // Xwayland runs; the lower one is the display. A number can be one that
    // another display left as this one started, and probing other sessions'
    // sockets would start their Xwayland and, with many starting at once,
    // outlast the wait.
    const number = await until(
      `the private display ${name}`,
      () => {
        if (exited) return "exited";
        return (
          [...displays()]
            .filter((candidate) => lockGroup(candidate) === group)
            .sort((a, b) => Number(a) - Number(b))[0] ?? null
        );
      },
      30_000,
    );
    // Xwayland starts on the first client, and must be this KWin's.
    if (number !== "exited")
      await until(`Xwayland on the private display ${name}`, () => {
        spawnSync("xdpyinfo", ["-display", `:${number}`], {
          stdio: "ignore",
          timeout: 5000,
        });
        return servers("Xwayland").get(number) === group;
      });
    if (number === "exited")
      throw new Error(
        `KWin for the private display ${name} exited: ${fs.readFileSync(log, "utf8").trim().split("\n").slice(-3).join(" ")}`,
      );
    return {
      display: `:${number}`,
      wayland: name,
      group,
      env: {
        DISPLAY: `:${number}`,
        // Unset, Chromium would fall back to the desktop's wayland-0.
        WAYLAND_DISPLAY: name,
        GDK_BACKEND: "x11",
        // What the display is to the app and to the programs it starts,
        // whose windows the launch check reads there.
        XDG_SESSION_TYPE: "x11",
        // A window manager sizes the window, which a click waits for.
        DAZEDTL_TEST_MANAGED_WINDOW: "1",
      },
    };
  } catch (error) {
    await stopGroup(group);
    throw error;
  }
}

/** Saves the whole private display as a PNG, windows other than the app included. */
export function screenshotDisplay(display, file) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const result = spawnSync("magick", ["x:root", file], {
    env: { ...process.env, DISPLAY: display },
    stdio: "ignore",
  });
  if (result.status !== 0)
    throw new Error("magick could not capture the display.");
}
