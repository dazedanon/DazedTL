<!-- The next release's notes; see docs/development.md#release-notes. -->

### Changed

- **Assistant-led:** the Bakin guide tells your assistant to mask Japanese variable names inside `\$[...]` codes, which organize refuses as protected tokens.

### Fixed

- **Assistant-led:** a line edited by hand on Lines again, or with its edit taken back, no longer drops out of Progress and blocks packaging.
- **Assistant-led:** protected tokens such as `\$[...]` keep their spelling after organizing again, editing on Lines or importing; organize and inject again to repair a game.
- **Text QA:** parallel workers on Windows no longer stop with "Resource deadlock avoided".
- **Assistant-led:** changing the model on Progress no longer opens Options; pick it from the menu right there.
