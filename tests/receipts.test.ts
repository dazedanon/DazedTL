import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { gitIn } from "../scripts/land-lock.mjs";
import { startRun, unprovenRuns } from "../scripts/testkit/receipts.mjs";

test("a landing counts only the runs that finished on the files of its record's head", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-receipts-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const main = path.join(dir, "main");
  const work = path.join(dir, "work");
  fs.mkdirSync(main);
  const git = gitIn(main);
  git(["init", "-q", "-b", "dev"]);
  git(["config", "user.name", "Test"]);
  git(["config", "user.email", "test@example.com"]);
  fs.writeFileSync(path.join(main, ".gitignore"), "logs/\n");
  const commit = (top: string, file: string, text: string) => {
    fs.writeFileSync(path.join(top, file), text);
    gitIn(top)(["add", "-A"]);
    gitIn(top)(["commit", "-qm", `change ${file}`]);
    return gitIn(top)(["rev-parse", "HEAD"]).stdout.trim();
  };
  commit(main, "app.js", "one\n");
  git(["worktree", "add", "-q", "-b", "work", work]);
  const runs = ["translated --game choice-help", "live"];

  // The head's runs, one of them changed before it was committed.
  fs.writeFileSync(path.join(work, "app.js"), "two\n");
  startRun(work, "translated", {
    "--game": "choice-help",
    "--work": "/tmp/x",
    "--app": undefined,
  }).passed();
  // A run that failed leaves no receipt.
  startRun(work, "live", {});
  const head = commit(work, "app.js", "two\n");
  // Nothing ran on it yet: the record's runs are named back.
  assert.match(
    String(unprovenRuns(work, head, runs)),
    /no receipt for the files of its head [0-9a-f]{7}: live\.\n[^]*Runs that finished on those files: translated --game choice-help\./,
  );
  // Files Git ignores change nothing a run tested.
  fs.mkdirSync(path.join(work, "logs"));
  fs.writeFileSync(path.join(work, "logs/run.txt"), "log\n");
  startRun(work, "live", { "--upgrade-from": undefined }).passed();
  assert.equal(unprovenRuns(work, head, runs), null);
  // Records naming no run, or why none fits, need no receipt.
  assert.equal(unprovenRuns(work, head, []), null);

  // A run counts by its options, whatever their order, and an evaluator's
  // run in another checkout of the same files counts too.
  const pinned = "translated --from v1.0.0 --game choice-help";
  git(["checkout", "-q", "--detach", head]);
  startRun(main, "translated", {
    "--game": "choice-help",
    "--from": "v1.0.0",
  }).passed();
  assert.equal(
    unprovenRuns(work, head, ["translated --game choice-help --from v1.0.0"]),
    null,
  );
  assert.equal(unprovenRuns(work, head, [pinned]), null);

  // A later commit is other files: the runs before it count for none.
  const later = commit(work, "app.js", "three\n");
  assert.match(
    String(unprovenRuns(work, later, runs)),
    /: translated --game choice-help, live\.\n[^]*No run finished on those files\./,
  );
});
