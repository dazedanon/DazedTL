<!-- The next release's notes; see docs/development.md#release-notes. -->

### Fixed

- **Assistant-led:** a sent API Batch is saved even when your assistant changes the text or guidance afterwards, instead of failing with "Source or guidance changed".
- **Images:** the Images steps now go on while a translation run waits at the provider, instead of asking you to pause the run first.
