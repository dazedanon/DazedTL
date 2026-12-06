<!-- The next release's notes; see docs/development.md#release-notes. -->

### Added

- **Lines:** Copy translation task in a line's editor, or Copy task for its untranslated lines, has your coding assistant translate them with the game's context.

### Fixed

- **Images:** undoing an Apply made after a game update changed the encryption key no longer leaves the image blocked with "cannot identify image file".
- **Compare models:** estimating an OpenAI model on an Assistant-led or Manual game no longer fails with "cache_read_tokens".
