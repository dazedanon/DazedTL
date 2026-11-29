import assert from "node:assert/strict";
import test from "node:test";
import {
  launchAsked,
  launchStanding,
} from "../app/src/features/translation/launchSteps.ts";

const step = (name: string, given: object = {}) =>
  ({
    step: name,
    state: "missing",
    stands: false,
    summary: "",
    hidden: false,
    checked_at: null,
    answer: null,
    ...given,
  }) as never;
const steps = (...rows: never[]) => ({ steps: rows }) as never;
const state = (phases: object = {}) => ({ progress: { phases } }) as never;
const passed = { state: "passed", stands: true };

test("Progress asks only about the finished build, once the patch waits for it or its check did not pass", () => {
  // A project from before launch checks is asked at its next package alone.
  const before = steps(step("final"));
  const patch = { qa: "complete", patch: "active" };
  assert.equal(launchAsked(state(), before), false);
  assert.equal(launchAsked(state(patch), before), true);
  const packaged = state({ ...patch, patch: "complete" });
  assert.equal(launchAsked(packaged, before), false);
  // Translation never waits for a launch check, so an early one asks nothing.
  for (const tried of ["failed", "cannot-look", "look"]) {
    const early = step("untouched", { state: tried });
    const launch = steps(
      early,
      step("canary", { state: tried }),
      step("final"),
    );
    assert.equal(launchAsked(state(), launch), false);
    const last = steps(early, step("final", { state: tried }));
    assert.equal(launchAsked(state(), last), true);
  }
  assert.equal(launchAsked(state(patch), steps(step("final", passed))), false);
});

test("a step reads as its check, unless the user answered for it", () => {
  const standing = (given: object) => {
    const { state: shown, note } = launchStanding(step("final", given));
    return `${shown}: ${note}`;
  };
  const answer = (choice: string) => ({ choice, by: "user", at: "2026" });
  assert.equal(standing({ state: "failed" }), "blocked: ");
  // A locked screen is never the game failing.
  assert.equal(
    standing({ state: "cannot-look", hidden: true }),
    "needs_review: Screen off or locked",
  );
  assert.equal(
    standing({ state: "cannot-look" }),
    "needs_review: Couldn't look",
  );
  assert.equal(
    standing({ state: "look" }),
    "needs_review: Picture not looked at yet",
  );
  assert.equal(
    standing({ state: "failed", answer: answer("checked"), stands: true }),
    "done: You checked it yourself",
  );
  assert.equal(
    standing({ state: "failed", answer: answer("without"), stands: true }),
    "skipped: You went on without it",
  );
  // A check that passes after an answer says more than the answer.
  assert.equal(
    standing({ ...passed, answer: answer("without") }),
    "done: Seen running",
  );
});
