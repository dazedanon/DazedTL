<!-- The next release's notes; see docs/development.md#release-notes. -->

### Added

- **Opening a game:** games whose files are packed inside their exe by Enigma Virtual Box now open like any other game, ready to translate.

### Changed

- **Assistant-led:** the Bakin guide tells your assistant to mask Japanese variable names inside `\$[...]` codes, which organize refuses as protected tokens.

### Fixed

- **Assistant-led:** a line edited by hand on Lines again, or with its edit taken back, no longer drops out of Progress and blocks packaging.
- **Assistant-led:** protected tokens such as `\$[...]` keep their spelling after organizing again, editing on Lines or importing; organize and inject again to repair a game.
- **Text QA:** parallel workers on Windows no longer stop with "Resource deadlock avoided".
- **Assistant-led:** changing the model on Progress no longer opens Options; pick it from the menu right there.
