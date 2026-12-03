import assert from "node:assert/strict";
import test from "node:test";
import type { LineEditor } from "../app/src/api/contracts.ts";
import {
  closeSaved,
  entryKey,
  lineEntry,
  moved,
  pasted,
  setLineEntry,
  settleSaves,
  stillMissing,
  tokens,
  type LineDraft,
} from "../app/src/features/lines/lineEdit.ts";

test("a line's codes are cut out whole and move whole", () => {
  const cut = (text: string, codes: string[]) =>
    tokens(text, codes).map((token) =>
      token.code ? [token.text] : token.text,
    );
  // A code that starts like a shorter one is its own chip, and a code's
  // marks are read as written, not as a pattern.
  assert.deepEqual(cut("a\\n[1]b\\nc", ["\\n", "\\n[1]"]), [
    "a",
    ["\\n[1]"],
    "b",
    ["\\n"],
    "c",
  ]);
  assert.deepEqual(cut("1\\|2|3\\.4.", ["\\|", "\\."]), [
    "1",
    ["\\|"],
    "2|3",
    ["\\."],
    "4.",
  ]);
  assert.deepEqual(cut("Hi", []), ["Hi"]);
  assert.deepEqual(cut("", ["\\!"]), []);
  // A chip dragged later lands where it was dropped, counted in the text
  // as it was; dropped on itself it stays.
  assert.equal(moved("ab\\C[2]cd", 2, 5, 9), "abcd\\C[2]");
  assert.equal(moved("ab\\C[2]cd", 2, 5, 0), "\\C[2]abcd");
  assert.equal(moved("ab\\C[2]cd", 2, 5, 4), "ab\\C[2]cd");
});

test("pasted text reads with each kind of line break as one break", () => {
  assert.equal(pasted("a\r\nb\rc d e\nf"), "a\nb\nc\nd\ne\nf");
});

test("a refused save's missing codes go as each is put back", () => {
  const refusal = {
    message: "",
    missing: ["\\C[2]", "\\C[2]", "\\N[1]"],
    part: null,
    text: "Hi \\C[0]",
  };
  const codes = ["\\C[2]", "\\C[0]", "\\N[1]"];
  const left = (text: string) => stillMissing(refusal, text, codes);
  assert.deepEqual(left("Hi \\C[0]"), refusal.missing);
  // One of the two put back leaves the other, and a code the text held
  // already is none of them.
  assert.deepEqual(left("\\C[2]Hi \\C[0]\\C[0]"), ["\\C[2]", "\\N[1]"]);
  assert.deepEqual(left("\\C[2]Hi \\C[2]\\N[1]\\C[0]"), []);
});

test("an editor closes when its save ended well and its lines were read again", () => {
  const open = (line: string, operation: string, file = "Map001.json") => {
    const key = entryKey("p", line);
    const draft: LineDraft = {
      kind: "draft",
      editor: { id: line, file } as LineEditor,
      texts: {},
      refusal: null,
      saving: { operation, remove: false, done: false },
      fresh: false,
    };
    setLineEntry(key, draft);
    return () => lineEntry(key) as LineDraft | undefined;
  };
  const failed = open("failed", "op1");
  const gone = open("gone", "op2");
  const listed = open("listed", "op3");
  const elsewhere = open("elsewhere", "op4", "Items.json");
  const jobs = [
    { id: "op1", status: "running" },
    { id: "op2", status: "running" },
    { id: "op3", status: "running" },
    { id: "op4", status: "waiting" },
  ];
  settleSaves("p", jobs, "Map001.json");
  assert.equal(failed()?.saving?.operation, "op1");
  // A save that failed gives its editor back with why, and one that ended
  // unseen gives it back as it was.
  settleSaves(
    "p",
    [
      { id: "op1", status: "failed", message: "The game's copy changed." },
      { id: "op3", status: "complete" },
      { id: "op4", status: "complete" },
    ],
    "Map001.json",
  );
  assert.equal(failed()?.saving, null);
  assert.equal(failed()?.refusal?.message, "The game's copy changed.");
  assert.equal(gone()?.saving, null);
  assert.equal(gone()?.refusal, null);
  // The editor of a line in the file listed stays until its lines are
  // read, so the old text never shows in between; another file's closes.
  assert.equal(elsewhere(), undefined);
  assert.equal(listed()?.saving?.done, true);
  closeSaved("other");
  assert.ok(listed());
  closeSaved("p");
  assert.equal(listed(), undefined);
  assert.ok(failed());
});
