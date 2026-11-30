import assert from "node:assert/strict";
import test from "node:test";
import { releaseBuild } from "../app/src/features/translation/apiRun.ts";
import { FeedbackStore } from "../app/src/ui/feedbackStore.ts";
import { busyBeside, jobStatusText } from "../app/src/ui/jobStatusText.ts";

// A build's success beside its button repeated the Done its archive's
// heading showed; the control leaves it out only while a heading for the
// same action says the work finished.
test("a control's success shows once, where a heading says it is done", () => {
  const store = new FeedbackStore();
  assert.equal(store.saysDone("release_patch"), false);

  const outdated = store.report("release_patch", "outdated");
  assert.equal(store.saysDone("release_patch"), false);

  const done = store.report("release_patch", "done");
  assert.equal(store.saysDone("release_patch"), true);
  assert.equal(store.saysDone("release"), false);

  done();
  assert.equal(store.saysDone("release_patch"), false);
  outdated();
  store.report("export_selected", "applied");
  assert.equal(store.saysDone("export_selected"), true);
});

// A clean game ZIP's build showed "Running" beside its own busy button, one
// state said twice; beside a busy button only the build's progress shows.
test("a job's status beside its busy button shows only its progress", () => {
  const build = { label: "Build clean game ZIP", status: "running" };
  const progress = { ...build, message: "28/163 · data/WAVLoader.dlp" };
  assert.deepEqual(jobStatusText(progress, { compact: true }), {
    active: true,
    state: "Running",
    detail: "28/163 · data/WAVLoader.dlp",
  });
  assert.deepEqual(
    jobStatusText(progress, { compact: true, progressOnly: true }),
    { active: true, state: "", detail: "28/163 · data/WAVLoader.dlp" },
  );
  const starting = { ...build, status: "ready", message: "Starting…" };
  assert.equal(
    jobStatusText(starting, { compact: true, progressOnly: true }).detail,
    "",
  );
  // Its button stays busy from the moment it is queued, and a screen reader
  // hears it running rather than "Ready".
  assert.deepEqual(busyBeside(starting), {
    busy: true,
    announce: "Build clean game ZIP: Running",
  });
  // Once it ends, its control shows the outcome again.
  const failed = { ...build, status: "failed", message: "Disk full" };
  assert.equal(
    jobStatusText(failed, { compact: true }).state,
    "Last run: failed",
  );
});

// Assistant-led's Release knew only the build its own visit started, so
// leaving the tab while a ZIP was built and coming back showed no progress,
// and no failure if the build then failed.
test("Release's build reports beside its button whichever visit started it", () => {
  const job = (id: string, action: string, status: string) => ({
    id,
    kind: "operation" as const,
    action,
    status,
  });
  // Newest first, as a project's state lists them.
  const jobs = [
    job("assistant's patch", "release_patch", "running"),
    job("game at work", "release", "running"),
    job("patch failed", "package", "failed"),
    job("older game", "release", "complete"),
  ];
  assert.equal(releaseBuild(jobs, "game")?.id, "game at work");
  // The user's patch build, never the patch the assistant packages itself.
  assert.equal(releaseBuild(jobs, "patch")?.id, "patch failed");
  assert.equal(releaseBuild(jobs.slice(0, 1), "patch"), undefined);
});
