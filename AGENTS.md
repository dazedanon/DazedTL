# Repository agreements

## Changes

- Never edit the main checkout, which runs the user's DazedTL: before the first edit, make a worktree branched from `dev` and run `node scripts/setup.mjs` there.
  Preserve user changes and the sibling DazedMTLTool repository; `main` changes only through `node scripts/release.mjs`.
- Land one feature or fix at a time: merge it into `dev` and verify it there before starting the next.
  Run sessions in parallel only for areas that share no files, and never collect feature branches to merge at release time.
- Put problems you notice outside the task under New in the bug list (`~/DazedTranslations/DazedTL-bugs.md`) instead of fixing them; the `dazedtl-triage` skill works through it.
- Run every session and subagent you start or propose at the model and effort the `scope` skill rates, never Sonnet or Haiku, and pass the effort explicitly.
  Keep at most three delegated sessions or subagents running at once, and start a follow-up without asking only when it is mandatory: a real bug a user can hit that gives wrong output or text, costs money, loses or corrupts saved data, leaks a credential, or fails a run.
  Put every other follow-up under New in the bug list instead of queuing it.
  A landing's evaluator (dazedtl-land skill, Evaluate step) takes its author's place in the three-agent count while its author waits, and counts as one when its author is not delegated.
  `start_session` cannot start a session above its starter's effort and model, so a session using it runs at the highest it hands out.
- Before fixing a bug, read the git history of the code involved.
  At a behavior's third fix, propose a rework only if a study shows it does more good than harm (`dazedtl-triage` skill); patch the bug meanwhile, even while a rework is held.
  End each fix commit with an `Introduced-by:` trailer naming the commit that brought the bug in and a `Found-by:` trailer, as [fix-trailers](scripts/fix-trailers.mjs) defines; land.mjs refuses a fix without them, and [review-stats](scripts/review-stats.mjs) reports which landings let bugs through.
- Give each rule one definition, such as how a text block's rows are grouped or how a file's status is counted, and call it from every place that needs it.
  When a fix touches a rule that is defined in more than one place, merge the copies first, or report them if merging is large.
- Follow the ownership boundaries in [architecture](docs/architecture.md) and reuse its shared UI and state mechanisms.
- Keep Guided and Assistant-led in step: when a change adds to one method, check whether the other can take it cleanly and with benefit, by the [method parity rule](docs/architecture.md#translation-execution-and-the-agent-boundary).
- For screens, action handlers or observed state, follow [UI design](docs/ui-design.md), including its rules for every screen and its review checklist, and the [navigation and responsiveness](docs/architecture.md#navigation-and-responsiveness) section.
- Keep credentials, games, run files, logs, and caches outside the source tree.
- Key saved work on its inputs and an explicit version, never on hashes of source files; see [persistence](docs/architecture.md#persistence-and-settings).
- For project-helper connection failures, follow the [sandboxed connection guidance](docs/translation-contract.md#sandboxed-connections).

## Documentation

- Keep each fact in one place and link to the authoritative code or document instead of copying it; the [documentation list](docs/development.md#documentation) says what each document holds.
- Update affected documentation in the same change, at the level of detail the documentation list gives it, and remove obsolete guidance.
  Add a document only for a reader need no existing one serves, and write no feature inventories, function catalogs or progress diaries.
- Add a rule to this file only when most sessions need it and no script can enforce it; otherwise enforce it in a script, or put it in the document or skill where it applies.

## Testing

- Run `node scripts/test.mjs` for foundation or shared behavior changes, and `node scripts/build.mjs` for any code change.
  [Checks](docs/development.md#checks) lists what each covers, focused test commands, and the formatter.
- Run the [live test](docs/development.md#live-test) for platform-specific changes, which [platformPaths](scripts/land-lock.mjs) marks (add any it lacks); only a release's [CI](docs/development.md#ci) runs it on Windows.
- Test every new feature end to end on Linux, as a user would, before reporting it done.
- Reproduce bugs and test features in screens and flows end to end from a [test scenario](docs/development.md#test-scenarios), driving each check in one script.
  When none fits, add a scenario, game variant or stand-in mode there instead of building a private kit of games, profiles, providers or drivers.
- Turn each bug's reproduction into a test that fails without the fix and commit it with the fix, unless the bug is a kind the skip rule below lists.
  A fix commit that changes no test ends with an `Untested:` trailer naming that kind, and land.mjs refuses a fix with neither.
- Give each new test a concrete failure it catches, at the cheapest level that catches it reliably: extend an overlapping case when it stays readable, keep application tests to a few critical journeys, and test parsing, reconciliation and other isolated logic directly, with [properties](tests/test_engine_properties.py) for rules true of any input.
- Skip tests for trivial wrappers, constants, exact wording, incidental CSS, source substrings, framework guarantees, and duplicated behavior; keep tests hermetic, with no real providers, user games, credentials, or local workspace.
- If `node scripts/test.mjs` reports its [budget](docs/development.md#checks) exceeded, stop adding tests and ask the user to choose between removing redundant tests, making them faster or raising the limit; never delete, skip, split or weaken tests to get under it.
- Do not optimize for test counts or coverage percentages; report checks run, relevant runtime results, and unverified behavior.

## Foundation behaviors to protect

- Draft edits survive navigation, save/close races, and recovery.
- Project and run ownership remain correct through switching, interruption, and resume.
- File operations preserve source games and reject invalid destinations; credentials remain isolated from renderer responses and drafts.
- Paid work requires the intended approval and cannot be submitted twice by repeated input or retries.
- Engine changes preserve parsing, control codes, speakers, glossary/context rules, and output formatting.
