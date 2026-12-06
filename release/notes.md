<!-- The next release's notes; see docs/development.md#release-notes. -->

### Fixed

- **Lines:** saving an edit no longer erases your earlier hand edits when their saved record is damaged; DazedTL now says so instead.
- **Text QA:** applying or undoing a correction no longer fails with "source identity coverage changed after corrections" after the game was written again.
- **GameUpdate:** players on Windows 11 without PowerShell 7 can update from GitGud again; recreate the game's GameUpdate files and push to pass it on.
- **Checkpoints:** a game whose first save was stopped midway no longer fails every later save with "not a git repository".
