<!-- The next release's notes; see docs/development.md#release-notes. -->

### Fixed

- **Assistant-led:** a sent API Batch is saved even when your assistant changes the text or guidance afterwards, instead of failing with "Source or guidance changed".
- **Assistant-led:** an estimate no longer quotes lines a sent API Batch is still translating, so they are never paid for twice.
- **Images:** the Images steps now go on while a translation run waits at the provider, instead of asking you to pause the run first.
