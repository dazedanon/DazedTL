<!-- The next release's notes; see docs/development.md#release-notes. -->

### Added

- **Text QA:** after an apply, the assistant learns which translated pictures still show text QA corrected, so they can be drawn again.
- **Translate:** sort the file list by clicking a column heading, and show only the files of one status from the menu beside the search.

### Changed

- **Translate:** a checkbox in the file list's heading selects or clears the shown files, and Reload from game moved to Options and the changed-files notice.

### Fixed

- **Text QA:** a circled number such as ① beside a word is no longer refused as a changed number or dropped by a glossary fix.
- **Text QA:** the assistant's apply no longer fails with "Finish or stop the current run" while your own apply from the app is still running.
- **Text QA:** a line reviewed again no longer silently loses its Show Text speaker fix when its text is also corrected.
- **Text QA:** any reviewer of a line can now reject a wrong glossary fix on it, so it is no longer applied anyway.
