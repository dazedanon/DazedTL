// The supervisor `spawnGroup` (group.mjs) makes the first process of each
// test process group on Linux:
//   node supervise.mjs <starter PID, or "" for a group that outlives it> <grace in ms> <own folder, or ""> <command> [<arg>...]
// It runs the command, and whatever ends the group's life ends the whole
// group the same way: the command exiting, as dbus-run-session does at
// SIGTERM or after a bus error and leaves its KWin running, or SIGTERM to
// this process, from `stopGroup` or from the kernel as a bound group's
// starter dies, or another signal asking it to end. It is the group's last
// process too, so the group runs exactly as long as it does, and it removes
// the group's own folder once every other member has gone.
import fs from "node:fs";
import { spawn } from "node:child_process";
import os from "node:os";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { members } from "./group.mjs";

const [starter, wait, folder, command, ...args] = process.argv.slice(2);
const grace = Number(wait);
// A grace that is no number would never SIGKILL a member ignoring SIGTERM.
if (!(grace >= 0)) throw new Error(`No grace in milliseconds: ${wait}`);
/** A shell's exit status for a process ended by `signal`. */
const signalled = (signal) => 128 + os.constants.signals[signal];
const others = () => members(process.pid).filter((pid) => pid !== process.pid);

let ending = false;
/**
 * Sends every member SIGTERM and exits with `status` once the others have
 * gone, the group's own folder with them; those still running after the
 * grace, such as a hung KWin, get SIGKILL. It runs once: SIGTERM to the
 * group comes back to this process, and the kernel signals it again for each
 * of a dying starter's threads that ends first.
 */
async function end(status) {
  if (ending) return;
  ending = true;
  process.kill(-process.pid, "SIGTERM");
  const deadline = Date.now() + grace;
  for (let running = others(); running.length; running = others()) {
    if (Date.now() > deadline)
      for (const pid of running)
        try {
          process.kill(pid, "SIGKILL");
        } catch {
          // Already gone.
        }
    await delay(100);
  }
  if (folder) fs.rmSync(folder, { recursive: true, force: true });
  process.exit(status);
}

for (const signal of ["SIGTERM", "SIGINT", "SIGHUP"])
  process.on(signal, () => void end(signalled(signal)));
// A bound group's starter that died before the kernel was asked to signal it
// never will.
if (starter && process.ppid !== Number(starter)) process.exit(1);
// The group's own folder stands in for the home folder and XDG folders of
// whoever started it, whose files the group's programs must leave alone.
const env = { ...process.env };
if (folder)
  for (const [name, part] of [
    ["HOME", "home"],
    ["XDG_CONFIG_HOME", "config"],
    ["XDG_CACHE_HOME", "cache"],
    ["XDG_STATE_HOME", "state"],
    ["XDG_DATA_HOME", "data"],
  ]) {
    env[name] = path.join(folder, part);
    fs.mkdirSync(env[name], { recursive: true, mode: 0o700 });
  }
spawn(command, args, { stdio: "inherit", env })
  .on("error", () => void end(127))
  .on("exit", (code, signal) => void end(code ?? signalled(signal)));
