<!-- The next release's notes; see docs/development.md#release-notes. -->

### Changed

- **Assistant-led:** translation workers read each line once instead of several times, so a run uses far fewer of your assistant's tokens.
- **Assistant-led:** a translation worker whose AI declines two requests in a row stops, and a fresh one carries on, instead of reading every request left.

### Fixed

- **Assistant-led:** lines with a name tag such as `\n2<Name>` no longer get stuck, with every translation of them refused.
