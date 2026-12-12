<!-- The next release's notes; see docs/development.md#release-notes. -->

### Added

- **Text QA:** after an apply, the assistant learns which translated pictures still show text QA corrected, so they can be drawn again.

### Fixed

- **Text QA:** a circled number such as ① beside a word is no longer refused as a changed number or dropped by a glossary fix.
- **Text QA:** the assistant's apply no longer fails with "Finish or stop the current run" while your own apply from the app is still running.
- **Text QA:** a line reviewed again no longer silently loses its Show Text speaker fix when its text is also corrected.
- **Text QA:** a wrong glossary fix on a line can now be rejected by any reviewer of that line, so it is no longer applied anyway.
