// The trailers a fix commit ends with (AGENTS.md), so review-stats.mjs can
// tell which landings let a bug through and what caught it, and land.mjs
// refuses a fix without them. Both read them through Git's own trailer
// parsing, with this one reader.
//
// `Introduced-by:` names the commit that brought the bug in by its hash, a
// commit of the same branch included, and may appear once per such commit.
// `unknown` says the history doesn't show which commit did, and `none` that
// no commit did, such as for a provider's API change; either stands alone.
// A note may follow the value. `Found-by:` names, once, who found the bug:
// one of `finders`. A fix that changes no test file (`testPaths`) also says
// why in `Untested:`, such as a CSS-only fix AGENTS.md's skip rule exempts,
// since a fix that ships without its reproduction is the rule most often
// missed: about 10 backend logic fixes in the 60 days to 2026-12-18.
// A fix that changes the app or backend (`rulePaths`) also names in
// `Same-rule:` each other path that applies the rule it fixes and how that
// was checked, or `none` with the search that shows it. A fix of only the
// reported path leaves the bug in the others: 2.96.2 kept the whole game out
// of a patch at release, and 2.96.3 had to do it again for every setup path.

/** Who can find a bug: a landing's evaluator ("review"), CI, a test scenario, a playtest, a Discord post, the user, or the fix's author. */
export const finders = [
  "review",
  "ci",
  "scenario",
  "playtest",
  "discord",
  "user",
  "author",
];

/** Where a commit's change counts as a test: unit tests and fixtures, and test scenario steps. */
export const testPaths = ["tests/", "scripts/testkit/"];

/** Where a commit's change can touch a rule that other paths also apply. */
const rulePaths = ["app/", "backend/"];

/** The `git log --format` that `readCommits` reads. */
export const commitFormat = [
  "%H",
  "%s",
  "%(trailers:key=Introduced-by,valueonly,unfold,separator=%x1e)",
  "%(trailers:key=Found-by,valueonly,unfold,separator=%x1e)",
  "%(trailers:key=Untested,valueonly,unfold,separator=%x1e)",
  "%(trailers:key=Same-rule,valueonly,unfold,separator=%x1e)",
].join("%x1f");

/** Whether a commit subject is a fix's, such as `fix(ui): ...`. */
export function isFix(/** @type {string} */ subject) {
  return /^fix\b/i.test(subject);
}

/**
 * Each commit in `commitFormat` output, with its trailers' values read by
 * their first word, so a note after one is never read as part of it.
 * `unread` keeps each value that is no hash, mark or finder; `untested`
 * keeps each reason given for a fix without a test, and `sameRule` what each
 * Same-rule trailer says of the rule's other paths.
 * @param {string} text
 */
export function readCommits(text) {
  const values = (/** @type {string | undefined} */ field) =>
    (field ?? "")
      .split("\x1e")
      .map((value) => value.trim())
      .filter(Boolean);
  // Brackets and punctuation around a value, but no # or other prefix.
  const first = (/** @type {string} */ value) =>
    (value.split(/\s+/)[0] ?? "").replace(/^[([]+|[)\],.;:]+$/g, "");
  return text
    .split("\n")
    .filter((line) => line.trim())
    .map((line) => {
      const [commit, subject = "", introduced, found, untested, sameRule] =
        line.split("\x1f");
      /** @type {string[]} */ const hashes = [];
      /** @type {("unknown" | "none")[]} */ const marks = [];
      /** @type {string[]} */ const finds = [];
      /** @type {{ key: string, value: string }[]} */ const unread = [];
      for (const value of values(introduced)) {
        const word = first(value);
        const mark = word.toLowerCase();
        if (/^[0-9a-f]{7,64}$/i.test(word)) hashes.push(word);
        else if (mark === "unknown" || mark === "none") marks.push(mark);
        else unread.push({ key: "Introduced-by", value });
      }
      for (const value of values(found)) {
        const word = first(value).toLowerCase();
        if (finders.includes(word)) finds.push(word);
        else unread.push({ key: "Found-by", value });
      }
      return {
        commit: commit.trim(),
        subject,
        hashes,
        marks,
        found: finds,
        unread,
        untested: values(untested),
        sameRule: values(sameRule),
      };
    });
}

/**
 * Whether a commit has an Introduced-by trailer, readable or not.
 * @param {Pick<ReturnType<typeof readCommits>[number], "hashes" | "marks" | "unread">} commit
 */
export function traced({ hashes, marks, unread }) {
  return (
    hashes.length > 0 ||
    marks.length > 0 ||
    unread.some(({ key }) => key === "Introduced-by")
  );
}

/**
 * Whether a commit is a fix that has an Introduced-by trailer: one whose bug
 * can have got past a landing, as no other commit's can.
 * @param {ReturnType<typeof readCommits>[number]} commit
 */
export function tracedFix(commit) {
  return isFix(commit.subject) && traced(commit);
}

/**
 * What a fix commit's trailers lack, each as a short clause; empty when they
 * say where its bug came from and who found it, why it has no test when none
 * of the `paths` it changes is a test, and what else applies the rule when
 * one of them is the app's or backend's. The hashes they name are the
 * caller's to resolve.
 * @param {ReturnType<typeof readCommits>[number]} commit
 * @param {string[]} paths
 */
export function missingTrailers(
  { hashes, marks, found, unread, untested, sameRule },
  paths,
) {
  const lacks = [];
  for (const { key, value } of unread)
    lacks.push(
      key === "Found-by"
        ? `Found-by "${value}" is none of ${finders.join(", ")}`
        : `Introduced-by "${value}" is no commit hash, unknown or none`,
    );
  if (!traced({ hashes, marks, unread }))
    lacks.push("no Introduced-by trailer");
  else if (marks.length && marks.length + hashes.length > 1)
    lacks.push(
      `Introduced-by ${marks.join(" and ")} beside other values: unknown or none stands alone`,
    );
  if (found.length > 1)
    lacks.push(`${found.length} Found-by trailers, not the one that found it`);
  else if (!found.length && !unread.some(({ key }) => key === "Found-by"))
    lacks.push("no Found-by trailer");
  if (
    !untested.length &&
    !paths.some((file) => testPaths.some((dir) => file.startsWith(dir)))
  )
    lacks.push(
      `no test changed and no Untested trailer (tests: ${testPaths.join(", ")})`,
    );
  if (paths.some((file) => rulePaths.some((dir) => file.startsWith(dir)))) {
    if (!sameRule.length) lacks.push("no Same-rule trailer");
    else if (sameRule.some((value) => /^none\W*$/i.test(value)))
      lacks.push("Same-rule none without the search that shows it");
  }
  return lacks;
}
