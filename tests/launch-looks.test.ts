import assert from "node:assert/strict";
import test from "node:test";
import { operating } from "../app/src/features/translation/launchLooks.ts";

test("a running look holds no starting prompt, and hides no operation that does", () => {
  const job = (action: string, status = "running", kind = "operation") => ({
    kind,
    action,
    status,
  });
  assert.equal(operating([job("launch_check")]), false);
  assert.equal(operating([job("launch_check"), job("package")]), true);
  assert.equal(operating([job("package", "waiting")]), true);
  assert.equal(operating([job("package", "stopped")]), false);
  // A Batch waiting at its provider holds none.
  assert.equal(operating([job("", "waiting", "translation")]), false);
});
