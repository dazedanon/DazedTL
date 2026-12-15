<!-- The next release's notes; see docs/development.md#release-notes. -->

### Added

- **Images:** a Movies view subtitles the game's movies in Assistant-led; RPG Maker MV and MZ games show the subtitles, others get them drawn in.

### Fixed

- **Maps & events:** plugin text on several lines, like a status picture, no longer runs its lines and words together; translate those files again.
- **Check:** Text QA no longer refuses a correction that keeps a plugin's Japanese key, such as テキスト- before a status picture's text.
- **Images:** a translated picture no longer loses its speech bubbles, cards or icons when the assistant rebuilds it from similar pictures.
- **Maps & events:** a translated choice whose word ends in if( or en(, such as Open(the door), no longer turns into a condition hiding it.
- **Images:** a picture the assistant keeps unchanged on purpose now reads Skipped with its reason instead of staying unfinished.
- **Plugin files:** a hand edit to js/plugins.js no longer asks again about every text it kept in Japanese; only new or changed text is asked.
- **Check:** Text QA now reviews the note text players read, such as a glossary's entries, once Translate has written it.
- **Images:** a picture held in Needs review is checked again once the assistant fixes its recipe, even when no new report names it.
- **Check:** Text QA's advance now moves on once the sweep or editorial review is done, as next does, instead of leaving QA at that stage.
- **Check:** the playtest now reports text cut off at the bottom of a window that can't scroll, such as a quest's brief.
- **Check:** the playtest no longer reports text past a window's right edge when only the spaces after it cross it.
- **Check:** a playtest stop the assistant adds for a common event now plays that event instead of reporting done without it.
