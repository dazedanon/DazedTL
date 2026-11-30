<!-- The next release's notes; see docs/development.md#release-notes. -->

### Added

- **Assistant-led:** your assistant now adds GameUpdate to RPG Developer Bakin games too, so players can update the patch.
- **Release:** while a ZIP build packs a large file, it now shows how much of that file is written.

### Changed

- **Assistant-led:** a translated Bakin game now sets its own window menu and messages to English instead of following the system's language.

### Fixed

- **Release:** a game that states no version no longer shows "vinitial-unversioned" in its window title.
- **Assistant-led:** Unity patches no longer leave some lines with formatted numbers in Japanese, or show two values in a line swapped.
- **Assistant-led:** a backslash in translated text, such as in a save path, is no longer written doubled in games not made with RPG Maker.
- **Assistant-led:** a ZIP build's progress no longer stops on an earlier file while a large one is packed, and stays when you return to Release.
