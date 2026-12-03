import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { spawnSync } from "node:child_process";
import { runCopy } from "../scripts/run-copy.mjs";

test("a checkout's app runs from a copy that changes only while nothing runs from it", () => {
  // Landing on dev rewrote the files an open DazedTL ran from, so landings
  // waited for the user to close it.
  const checkout = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-run-copy-"));
  const git = (cwd: string, ...args: string[]) => {
    const ran = spawnSync(
      "git",
      ["-c", "user.name=Test", "-c", "user.email=test@example.com", ...args],
      { cwd, encoding: "utf8" },
    );
    assert.equal(ran.status, 0, ran.stderr);
    return ran.stdout.trim();
  };
  const write = (folder: string, name: string, text: string) => {
    fs.mkdirSync(path.dirname(path.join(folder, name)), { recursive: true });
    fs.writeFileSync(path.join(folder, name), text);
  };
  const read = (folder: string, name: string) =>
    fs.readFileSync(path.join(folder, name), "utf8");
  const models = "backend/dazedtl/engine/data/models";
  try {
    git(checkout, "init", "-q", "-b", "dev");
    write(
      checkout,
      ".gitignore",
      `app/node_modules\napp/dist/\n.venv/\n.runtime/\n${models}/\n`,
    );
    write(checkout, "app/electron/main.cjs", "one");
    write(checkout, "backend/server.py", "one");
    write(checkout, "backend/gone.py", "old");
    write(checkout, "backend/staged.py", "one");
    write(checkout, "backend/removed.py", "old");
    write(checkout, "backend/moved.py", "moved");
    git(checkout, "add", ".");
    git(checkout, "commit", "-qm", "one");
    // Uncommitted work, the built interface and what setup installed.
    write(checkout, "backend/server.py", "edited");
    write(checkout, "backend/new.py", "new");
    fs.rmSync(path.join(checkout, "backend/gone.py"));
    // Staged work, which matches the index but not the commit.
    write(checkout, "backend/staged.py", "staged");
    write(checkout, "backend/added.py", "added");
    git(checkout, "add", "backend/staged.py", "backend/added.py");
    git(checkout, "rm", "-q", "backend/removed.py");
    git(checkout, "mv", "backend/moved.py", "backend/renamed.py");
    write(checkout, "app/dist/index.html", "built");
    write(checkout, ".venv/pyvenv.cfg", "venv");
    write(checkout, "app/node_modules/acorn/index.js", "acorn");
    write(checkout, `${models}/lama.pt`, "model");

    let listed: { pid: number; parent: number; line: string }[] = [];
    const warned: string[] = [];
    const options = {
      processes: () => listed,
      warn: (line: string) => warned.push(line),
    };
    const ready = runCopy(checkout, options);
    assert.equal(ready.kind, "ready");
    const app = ready.kind === "ready" ? ready.prepare() : "";
    const copy = path.join(checkout, ".runtime", "run");
    assert.equal(app, path.join(copy, "app"));
    assert.deepEqual(warned, []);
    assert.equal(read(copy, "backend/server.py"), "edited");
    assert.equal(read(copy, "backend/new.py"), "new");
    assert.equal(fs.existsSync(path.join(copy, "backend/gone.py")), false);
    assert.equal(read(copy, "backend/staged.py"), "staged");
    assert.equal(read(copy, "backend/added.py"), "added");
    assert.equal(read(copy, "backend/renamed.py"), "moved");
    for (const name of ["removed.py", "moved.py"])
      assert.equal(fs.existsSync(path.join(copy, "backend", name)), false);
    assert.equal(read(copy, "app/dist/index.html"), "built");
    assert.equal(read(copy, ".venv/pyvenv.cfg"), "venv");
    assert.equal(read(copy, "app/node_modules/acorn/index.js"), "acorn");
    assert.equal(read(copy, `${models}/lama.pt`), "model");
    // Diagnostics read the copy's commit and changes from Git, and updates
    // treat it as a checkout.
    assert.equal(
      git(copy, "rev-parse", "HEAD"),
      git(checkout, "rev-parse", "HEAD"),
    );
    assert.match(
      git(copy, "status", "--porcelain", "--untracked-files=no"),
      /server\.py/,
    );
    assert.deepEqual(runCopy(copy, options), { kind: "inside", checkout });

    // A landing changes the checkout while the app runs from the copy.
    write(checkout, "backend/server.py", "two");
    git(checkout, "add", ".");
    git(checkout, "commit", "-qm", "two");
    // The launcher and what started it name the copy too, but they don't count.
    listed = [
      { pid: process.pid, parent: 0, line: `node ${copy}/scripts/start.mjs` },
    ];
    assert.equal(runCopy(checkout, options).kind, "ready");
    listed = [
      { pid: 999_999, parent: 1, line: `electron ${path.join(copy, "app")}` },
    ];
    assert.deepEqual(runCopy(checkout, options), { kind: "open", app });
    assert.equal(read(copy, "backend/server.py"), "edited");

    // Once it closes, the next launch takes the landed code.
    listed = [];
    const next = runCopy(checkout, options);
    assert.equal(next.kind === "ready" && next.prepare(), app);
    assert.equal(read(copy, "backend/server.py"), "two");
    assert.equal(
      git(copy, "rev-parse", "HEAD"),
      git(checkout, "rev-parse", "HEAD"),
    );
    // Refreshing never reaches through the links into what they share.
    assert.equal(read(checkout, "app/node_modules/acorn/index.js"), "acorn");
    assert.equal(read(checkout, `${models}/lama.pt`), "model");
    assert.equal(read(checkout, ".venv/pyvenv.cfg"), "venv");

    // A copy that is no worktree is made again, never by running Git in the
    // checkout above it.
    write(checkout, "backend/server.py", "mine");
    fs.rmSync(path.join(copy, ".git"));
    const broken = runCopy(checkout, options);
    assert.equal(broken.kind === "ready" && broken.prepare(), app);
    assert.deepEqual(warned, []);
    assert.equal(read(checkout, "backend/server.py"), "mine");
    assert.equal(read(copy, "backend/server.py"), "mine");
    assert.equal(git(checkout, "rev-parse", "--abbrev-ref", "HEAD"), "dev");

    // A downloaded install runs from its own folder.
    fs.rmSync(path.join(checkout, ".git"), { recursive: true });
    assert.deepEqual(runCopy(checkout, options), { kind: "install" });
  } finally {
    fs.rmSync(checkout, { recursive: true, force: true });
  }
});
