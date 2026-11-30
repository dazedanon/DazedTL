<!-- The next release's notes; see docs/development.md#release-notes. -->

### Added

- **Assistant-led:** DazedTL starts the game to see it run, again only after its files change, and Progress shows what it saw of the finished build.
- **Assistant-led:** The launch check never holds you up: it closes the game and steps aside as soon as you or your assistant start anything else.
- **Guided:** Release shows what DazedTL saw when the game last started, with **Check now**; your assistant looks at it during setup and Text QA.
- **Launch check:** On KDE Plasma and Windows it looks out of sight first, so nothing opens on your screen and a locked screen is fine.
- **Launch check:** When it can take no picture of the game, it still says the game started and how it ran, as **Started, no picture**.
- **Line widths:** Your assistant checks every text box an RPG Maker MV/MZ game draws in, plugins' included, and sets each width from the narrowest.

### Changed

- **Assistant-led:** A patch with a BepInEx plugin no longer waits for the plugin's text check; your assistant fixes what it finds and reports the rest.
