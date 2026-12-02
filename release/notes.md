<!-- The next release's notes; see docs/development.md#release-notes. -->

### Added

- **Release:** while a ZIP build packs a large file, it now shows how much of that file is written.
- **Checkpoints:** your assistant can now correct a game version recorded wrong or as `initial-unversioned`, and every checkpoint stays as it was.

### Changed

- **Assistant-led:** your assistant now hands each part of the work, and in Assistant only the translation too, to subagents of its own.
- **Guided steps:** your assistant now hands each copied task, except Text QA and a thorough Names & glossary task, to a subagent of its own.

### Fixed

- **Playtest:** Menu screens and Equip stops no longer fail on games whose equip screen has no command window, and a part of a screen the tour can't reach is now named among its gaps.
- **Translation:** very large games no longer stop with "Choose a regular JSON file within the supported size limit", and unreadable files are now named.
