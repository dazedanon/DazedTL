<!-- The next release's notes; see docs/development.md#release-notes. -->

### Added

- **Lines:** a sidebar page lists every line of the game beside its translation, file by file, with search across files and a Not translated filter.
- **Lines:** a line not yet translated says why, such as a provider error or a refusal, and the open file sums its reasons.
- **Lines:** in Guided steps, click a translation to edit it; Save writes the game, and later runs, Apply and Text QA keep your edit.
- **Lines:** in Assistant-led and Manual too, click a translation to edit it; later runs keep your edit and never send its line again.
- **Lines:** in Guided steps, an MV or MZ map lists the game-code text Other event text translates after its command, counted apart.
- **Runs:** a run's status and buttons show beside the page title and on Lines; Checkpoints lists paid runs; Save diagnostics writes a bug-report file.
- **Window title:** a game with Forge installed adds its cheats key after your translator name, such as `| Cheats: F10`.

### Changed

- **Projects:** the app answers faster while a translation runs in a project with a long history of saved runs.

### Removed

- **Project:** the History tab and Inspect run are gone; each run's buttons and cost are in Checkpoints > Runs.

### Fixed

- **Translate:** a file left at Needs review with lines in Japanese, such as a question or narration, sends them instead of saying Nothing to translate.
- **Translate:** a translation or edit that drops a message's %1, such as an item-found message's item name, is refused instead of saved.
- **Event text:** a script line or plugin command two handlers read keeps both translations, and mail titles after other script translate.
- **Event text:** with the `$gameMessage.add` or `let out` script pattern selected, each line translates whole instead of its first character.
- **Event text:** with the this.BLogAdd script pattern selected, a map holding a battle log line translates instead of failing.
- **Event text:** translated script lines and ActiveMessage comments keep their quotes and closing brackets instead of breaking the game's script.
- **Event text:** CBR_eroStatus report lines translated with the `_subject=` pattern now keep quotes, underscores and equals signs without breaking the game's script.
- **Speaker names:** a speaker scan saved before numbered portrait codes were read now asks to be scanned again, so its names list includes those speakers.
- **Speaker names:** names shown in 【】 or the name box that hold marks such as ？ or ！ are found and translated in a Batch.
- **Assistant-led and Text QA:** read `\N[2]` or ？？？ before speech as names and coloured notices as text, like Guided; reviews in progress need preparing again.
- **Translate:** a failed Live run resumed after another run started keeps what it translated, instead of Lines reading those lines Not sent yet.
- **Batch:** a map name the model answered with a lone mark or left in Japanese stays untranslated and is sent again, as in Live runs.
- **Import:** in Guided steps, importing into a file a Batch still holds at the provider is refused, so the Batch no longer replaces those lines.
- **Import:** in Guided steps, a stopped Live run of an imported file is set aside, so resuming it no longer replaces the imported lines.
- **Event text:** a script line or comment whose translation keeps a kaomoji, such as (・ω・)ﾉ, is no longer sent and paid for again every run.
- **Translate:** a failed Live run on a file with a hand-edited line keeps what it translated, so Lines no longer reads it Not sent yet.
