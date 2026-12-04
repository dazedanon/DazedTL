import assert from "node:assert/strict";
import test from "node:test";
import type { Job } from "../app/src/api/contracts.ts";
import {
  canRetrySaving,
  canReapplyRun,
} from "../app/src/features/guided/batchView.ts";

test("interrupted Batch work stays recoverable and only intact output reapplies", () => {
  const batch = {
    id: "provider",
    status: "in_progress",
    total: 10,
    counts: {},
  };
  const paused = {
    id: "run",
    mode: "batch",
    status: "stopped",
    phase: "poll_status",
    process: { batches: [batch], retryBlocked: true, errors: [] },
  } as Job;
  const completed = {
    ...paused,
    id: "finished",
    status: "complete",
    process: {
      ...paused.process!,
      retryBlocked: false,
      batches: [{ ...batch, status: "completed" }],
    },
  };
  const saved = {
    ...completed,
    outputs: { "Items.json": "retained" },
    outputsAvailable: true,
  };
  assert.equal(canReapplyRun(saved), true);
  assert.equal(canReapplyRun({ ...saved, mode: "translate" }), true);
  for (const unavailable of [
    { ...saved, status: "running" },
    { ...saved, outputsAvailable: false },
    { ...saved, outputs: {} },
    { ...saved, temporary: true },
    { ...saved, mode: "estimate" },
  ]) {
    assert.equal(canReapplyRun(unavailable), false);
  }
  assert.equal(canRetrySaving(paused), false);
  const collected = {
    ...paused,
    process: {
      ...paused.process!,
      resultsCollected: true,
      received: 1,
      monitoring: {
        state: "save_error" as const,
        message: "Local processing failed",
      },
      batches: [{ ...batch, status: "cancelled" }],
    },
  };
  assert.equal(canRetrySaving(collected), true);
  assert.equal(
    canRetrySaving({
      ...collected,
      process: { ...collected.process, remaining: 445 },
    }),
    false,
  );
  assert.equal(
    canRetrySaving({
      ...collected,
      process: { ...collected.process, received: 0 },
    }),
    false,
  );
  assert.equal(canRetrySaving({ ...collected, status: "running" }), false);
  assert.equal(
    canRetrySaving({
      ...collected,
      process: { ...collected.process, resultsCollected: false },
    }),
    false,
  );
  assert.equal(
    canRetrySaving({
      ...collected,
      process: {
        ...collected.process,
        monitoring: { state: "monitoring", message: "" },
      },
    }),
    false,
  );
});
