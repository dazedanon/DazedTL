<!-- The next release's notes; see docs/development.md#release-notes. -->

### Added

- **Release:** while a ZIP build packs a large file, it now shows how much of that file is written.
- **Checkpoints:** your assistant can now correct a game version recorded wrong or as `initial-unversioned`, and every checkpoint stays as it was.

### Changed

- **Assistant-led:** in Assistant only, your assistant now hands translation requests to subagents of its own instead of translating every line in one session.
