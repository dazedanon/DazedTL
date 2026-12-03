// The copy of a Git checkout that its DazedTL runs from, so landing on dev
// can change the checkout while the app is open: the open app keeps the code
// it started with, and the next start takes the new code, as a downloaded
// install swaps an update in on restart. Installs run from their own folder.
//
// The copy is a detached worktree at .runtime/run with the checkout's
// uncommitted changes, its built interface, and links to its installed
// packages and downloaded models. It stays at one path, which the helper
// command handed to coding assistants names, and changes only at a launch
// while nothing runs from it.
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { bundledGit, root } from "./dependencies.mjs";

/** Shared with the checkout rather than copied: installs and downloads. */
const linked = [
  ".venv",
  "app/node_modules",
  // The image bridge's inpainting models, about 440 MB.
  "backend/dazedtl/engine/data/models",
];

/** The copy's folder in the checkout at `checkout`. */
const folderOf = (/** @type {string} */ checkout) =>
  path.join(checkout, ".runtime", "run");

/**
 * The checkout whose copy `folder` is, or null when it is none.
 * @param {string} folder
 */
function checkoutOf(folder) {
  const checkout = path.resolve(folder, "..", "..");
  return path.resolve(folder) === folderOf(checkout) &&
    fs.statSync(path.join(checkout, ".git"), { throwIfNoEntry: false })
    ? checkout
    : null;
}

/**
 * Every process as its id, its parent's id and its command line.
 * @returns {{ pid: number, parent: number, line: string }[]}
 */
function listProcesses() {
  const listed =
    process.platform === "win32"
      ? spawnSync(
          "powershell.exe",
          [
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            'Get-CimInstance Win32_Process | ForEach-Object { "$($_.ProcessId) $($_.ParentProcessId) $($_.CommandLine)" }',
          ],
          { encoding: "utf8", windowsHide: true, maxBuffer: Infinity },
        )
      : // Agent shells' long command lines can pass the default 1 MB.
        spawnSync("ps", ["-eo", "pid=,ppid=,args="], {
          encoding: "utf8",
          maxBuffer: Infinity,
        });
  if (listed.status !== 0) throw new Error("The process list is unreadable.");
  return listed.stdout.split(/\r?\n/).flatMap((row) => {
    const match = /^\s*(\d+)\s+(\d+)\s?(.*)$/.exec(row);
    return match
      ? [{ pid: Number(match[1]), parent: Number(match[2]), line: match[3] }]
      : [];
  });
}

/**
 * Whether anything but this launcher and the processes that started it runs
 * from `folder`: the app, its backend or a worker the backend left.
 * @param {string} folder
 * @param {{ pid: number, parent: number, line: string }[]} processes
 */
function inUse(folder, processes) {
  const fold = (/** @type {string} */ text) =>
    process.platform === "win32" ? text.toLowerCase() : text;
  const parents = new Map(processes.map(({ pid, parent }) => [pid, parent]));
  const launcher = new Set();
  for (
    let pid = process.pid;
    pid && !launcher.has(pid);
    pid = parents.get(pid) ?? 0
  )
    launcher.add(pid);
  const marker = fold(folder + path.sep);
  return processes.some(
    ({ pid, line }) => !launcher.has(pid) && fold(line).includes(marker),
  );
}

/** Runs Git in `cwd`, never above .runtime, with no hook; throws on failure. */
function git(
  /** @type {string} */ cwd,
  /** @type {string[]} */ args,
  /** @type {string} */ ceiling,
) {
  const bin = bundledGit()?.bin;
  const env = { ...process.env, GIT_CEILING_DIRECTORIES: ceiling };
  for (const name of ["GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"])
    delete env[name];
  const ran = spawnSync(
    bin && fs.existsSync(bin) ? path.join(bin, "git.exe") : "git",
    ["-c", "core.hooksPath=/dev/null", ...args],
    { cwd, env, encoding: "utf8", windowsHide: true },
  );
  if (ran.error) throw ran.error;
  if (ran.status !== 0)
    throw new Error(`git ${args.join(" ")} failed: ${ran.stderr.trim()}`);
  return ran.stdout;
}

/**
 * Makes the copy match the checkout as it is now: its commit, its uncommitted
 * changes, its built interface and the links to what it installed.
 * @param {string} checkout
 * @param {string} folder
 */
function refresh(checkout, folder) {
  const runtime = path.dirname(folder);
  const atCheckout = (/** @type {string[]} */ args) =>
    git(checkout, args, path.dirname(checkout));
  const atCopy = (/** @type {string[]} */ args) => git(folder, args, runtime);
  const commit = atCheckout(["rev-parse", "--verify", "HEAD^{commit}"]).trim();
  // Links go first, so nothing below can reach what they point to.
  for (const name of linked)
    fs.rmSync(path.join(folder, name), { recursive: true, force: true });
  let worktree = false;
  try {
    worktree =
      fs.realpathSync(atCopy(["rev-parse", "--show-toplevel"]).trim()) ===
      fs.realpathSync(folder);
  } catch {
    // Missing, or not a worktree any more.
  }
  if (worktree) {
    atCopy(["checkout", "--quiet", "--force", "--detach", commit]);
    atCopy(["clean", "-ffdxq"]);
  } else {
    fs.rmSync(folder, { recursive: true, force: true });
    atCheckout(["worktree", "prune"]);
    atCheckout(["worktree", "add", "--quiet", "--detach", folder, commit]);
  }
  // What the checkout changed, added or removed since its commit, staged or
  // not; a nested repository lists as a folder and stays out.
  const changed = [
    ...atCheckout(["diff", "--name-only", "-z", "--no-renames", "HEAD"]).split(
      "\0",
    ),
    ...atCheckout([
      "ls-files",
      "-z",
      "--modified",
      "--deleted",
      "--others",
      "--exclude-standard",
    ]).split("\0"),
  ].filter((name) => name && !name.endsWith("/"));
  for (const name of new Set(changed)) {
    const from = path.join(checkout, name);
    const to = path.join(folder, name);
    fs.rmSync(to, { force: true });
    if (!fs.lstatSync(from, { throwIfNoEntry: false })) continue;
    fs.mkdirSync(path.dirname(to), { recursive: true });
    fs.cpSync(from, to, {
      verbatimSymlinks: true,
      mode: fs.constants.COPYFILE_FICLONE,
    });
  }
  const dist = path.join(checkout, "app", "dist");
  if (fs.existsSync(dist))
    fs.cpSync(dist, path.join(folder, "app", "dist"), {
      recursive: true,
      mode: fs.constants.COPYFILE_FICLONE,
    });
  for (const name of linked) {
    const target = path.join(checkout, name);
    if (name.endsWith("models")) fs.mkdirSync(target, { recursive: true });
    if (!fs.existsSync(target)) continue;
    fs.mkdirSync(path.dirname(path.join(folder, name)), { recursive: true });
    fs.symlinkSync(target, path.join(folder, name), "junction");
  }
}

/**
 * Where a launch from `start` (this checkout unless given) runs the app.
 * - `install`: a downloaded install, which runs from its own folder.
 * - `inside`: `start` is a checkout's copy; launch from `checkout` instead.
 * - `open`: the copy's app or its workers run; open it again unchanged,
 *   with no setup, since setup would change packages under them.
 * - `ready`: nothing runs from the copy; after setup and the interface
 *   build, `prepare()` makes the copy current and gives the app folder to
 *   run, or the checkout's own when the copy can't be made, with a warning.
 * @param {string} [start]
 * @param {{ processes?: () => { pid: number, parent: number, line: string }[], warn?: (line: string) => void }} [options]
 * @returns {{ kind: "install" } | { kind: "inside", checkout: string } | { kind: "open", app: string } | { kind: "ready", prepare: () => string }}
 */
export function runCopy(
  start = root,
  { processes = listProcesses, warn = console.warn } = {},
) {
  const checkout = path.resolve(start);
  const inside = checkoutOf(checkout);
  if (inside) return { kind: "inside", checkout: inside };
  if (!fs.statSync(path.join(checkout, ".git"), { throwIfNoEntry: false }))
    return { kind: "install" };
  const folder = folderOf(checkout);
  const app = path.join(folder, "app");
  let open = false;
  try {
    open =
      fs.existsSync(path.join(app, "electron")) && inUse(folder, processes());
  } catch (error) {
    // Refreshing is what a launch did before the copy existed; keeping the
    // copy instead would leave it old for good where processes can't be read.
    warn(`DazedTL could not tell whether it is open: ${messageOf(error)}`);
  }
  if (open) return { kind: "open", app };
  return {
    kind: "ready",
    prepare: () => {
      try {
        refresh(checkout, folder);
        return app;
      } catch (error) {
        warn(
          `DazedTL runs from ${checkout} this time, so a landing would change its files while it is open: ${messageOf(error)}`,
        );
        return path.join(checkout, "app");
      }
    },
  };
}

const messageOf = (/** @type {unknown} */ error) =>
  error instanceof Error ? error.message : String(error);
