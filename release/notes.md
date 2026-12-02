<!-- The next release's notes; see docs/development.md#release-notes. -->

### Fixed

- **Assistant-led:** a sent API Batch is saved even when your assistant changes the text or guidance afterwards, instead of failing with "Source or guidance changed".
- **Images:** the Images steps now go on while a translation run waits at the provider, instead of asking you to pause the run first.
- **Text QA:** applying or writing the translation into the game again no longer undoes Text QA's corrections.
- **Assistant-led:** an estimate made while a sent API Batch is still translating no longer quotes its lines again.
- **Playtest:** Menu screens and Equip stops no longer fail on games whose menu screens a plugin rebuilt.
- **Assistant-led:** a line whose Japanese holds a stray backslash is accepted, instead of being refused and sent again in every paid run.
- **Text QA:** Assistant-led no longer reads QA done while text it translated outside the game's data files, such as plugin dialogue files, goes unchecked.
- **Translation runs:** an API run whose requests failed validation says how many and that the rest are saved, instead of "Review unresolved requests".
- **Translation:** a stray backslash in the Japanese no longer shows as a backslash before a name in the game.
- **Translation runs:** an estimate no longer quotes lines a stopped API run has not sent yet, which resuming it would pay for again.
- **Translation runs:** a stopped API run, Live and OpenRouter included, can cancel the requests it has not sent, from History.
- **Translation runs:** resuming an older run no longer pays again for lines a newer run already translated.
- **Translation runs:** a newer run that failed or was canceled before sending anything no longer blocks resuming an older run, which then cancels it.
