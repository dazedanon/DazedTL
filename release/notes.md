<!-- The next release's notes; see docs/development.md#release-notes. -->

### Changed

- **Assistant-led:** when your assistant's model won't go on, such as with text it refuses, Progress now says why and how to resume.
- **Assistant-led:** the assistant is now told about game files of a type DazedTL can't read, such as a game's own archives, to look into.

### Fixed

- **Translation:** lines of punctuation alone, such as ……。 or 【？？？】, are now written in English punctuation, which a Unity patch's checks accept.
- **Translation:** a one-letter translation of a short label, such as X for エックス型, is no longer refused as too short.
- **Assistant-led:** KiriKiri and TyranoScript games no longer ask for an extraction of punctuation that tags split off a line.
