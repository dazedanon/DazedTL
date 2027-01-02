<!-- The next release's notes; see docs/development.md#release-notes. -->

### Changed

- **Release playtest:** it now finds menu commands, status lines and text on pictures cut off at their edges.
- **Assistant-led:** the QA check no longer lists normal English length, numbers written as words or pronouns the review already checks.
- **Assistants:** every task now has them measure screenshots, captures and images with OpenCV in DazedTL's own Python, on Linux too.
- **Assistant-led:** each injection of a WOLF or other non-RPG Maker game can now start from the saved Japanese files, with no hand checkout.
- **Screen proof:** each look now lists labels its pictures show past the screen or across a frame drawn under them.
- **Assistant-led:** a new WOLF preparation step unpacks the game and removes Wolf Pro's data protection, so no Wine tool is needed.

### Fixed

- **WOLF games:** text reflow no longer fails on some games, and lines with a word glued to a text-outline code are no longer skipped.
- **GameUpdate:** on Linux, packed WOLF games now unpack so the translation shows, instead of stopping with "UberWolfCli unpack failed".
