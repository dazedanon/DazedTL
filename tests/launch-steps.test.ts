import assert from "node:assert/strict";
import test from "node:test";
import {
  launchNotice,
  launchShown,
  launchSince,
  launchStanding,
  launchWay,
  operating,
} from "../app/src/features/translation/launchSteps.ts";

const at = "2026-11-29";
const look = (status: string, given: object = {}) =>
  ({ state: "drew", status, summary: "", checked_at: at, ...given }) as never;
const none = look("Not looked", { state: "not-looked", checked_at: null });
const steps = (...rows: never[]) => ({ steps: rows }) as never;
const phases = (qa: string) => ({ progress: { phases: { qa } } }) as never;
const answer = { status: "You went on without it", at: "2026-11-30" };

test("a step shows its look's fact, and the user's own words over any of them", () => {
  for (const status of [
    "Blank picture",
    "Could not look",
    "Translation seen",
  ]) {
    assert.deepEqual(launchStanding(look(status)), { status, at });
    assert.deepEqual(launchStanding(look(status, { answer })), answer);
  }
  // A look made after it is said beside it, an earlier one only in Details.
  const blank = look("Blank picture", { answer });
  assert.equal(launchSince(blank), undefined);
  const later = { answer, checked_at: "2026-12-01" };
  assert.deepEqual(launchSince(look("Blank picture", later)), {
    status: "Blank picture",
    at: "2026-12-01",
  });
  assert.equal(launchSince(look("Blank picture")), undefined);
  assert.deepEqual(launchStanding(none), { status: "Not looked", at: null });
});

test("the row names a hidden display its fact came from, never the real screen or the user's words", () => {
  const where = (way: string) => ["the working folder", "this computer", way];
  const hidden = look("Blank picture", { where: where("hidden display") });
  assert.equal(launchWay(hidden), "hidden display");
  assert.equal(
    launchWay(look("Blank picture", { where: where("real screen") })),
    "",
  );
  assert.equal(launchWay(look("Blank picture", { where: [], answer })), "");
  assert.equal(
    launchWay(
      look("Blank picture", { where: where("hidden display"), answer }),
    ),
    "",
  );
});

test("Progress shows the finished build's launch check once there is one to look at, or something was seen", () => {
  assert.equal(launchShown(phases("active"), steps(none)), false);
  assert.equal(launchShown(phases("complete"), steps(none)), true);
  for (const given of [
    look("Blank picture", { state: "blank" }),
    look("Not looked", { state: "not-looked", summary: "Files changed." }),
    look("Not looked", { state: "not-looked", answer }),
  ])
    assert.equal(launchShown(phases("active"), steps(given)), true);
  // An early look is the assistant's to tell, not the panel's to show.
  assert.equal(launchShown(phases("active"), steps(look("x"), none)), false);
});

test("a running look holds neither the starting prompt nor an answer, and hides no operation that does", () => {
  const job = (action: string, status = "running", kind = "operation") => ({
    kind,
    action,
    status,
  });
  assert.equal(operating([job("launch_check")]), false);
  assert.equal(operating([job("launch_check"), job("package")]), true);
  assert.equal(operating([job("package", "waiting")]), true);
  assert.equal(operating([job("package", "stopped")]), false);
  // A Batch waiting at its provider holds neither.
  assert.equal(operating([job("", "waiting", "translation")]), false);
});

test("a look that could not look tells the user until they answer or go on without it", () => {
  const could = look("Could not look", { state: "could-not-look" });
  const told = (row: never, quiet = false) =>
    launchNotice({ steps: [row], quiet } as never);
  assert.equal(told(could), true);
  // Their answer for this build, or going on without it for the project.
  const answered = look("Could not look", { state: "could-not-look", answer });
  assert.equal(told(answered), false);
  assert.equal(told(could, true), false);
  // Any other fact is said on its line alone.
  for (const state of ["drew", "blank", "did-not-start", "not-looked"])
    assert.equal(told(look("x", { state })), false);
});
