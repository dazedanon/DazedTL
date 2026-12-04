# Direct translation and efficient context preparation

Use this for Assistant only translation and local request compilation in every mode.
Direct work runs through the coding assistant's existing access; no DazedTL provider client, API key or hosted image generation is needed.
The user's instructions determine whether other agents may participate.
Translation mode never overrides a request to work alone.

## Establish the work units once

Use occurrence IDs tied to file/scene/field and retain source, speaker, surrounding source context and translation provenance.
Do not deduplicate dialogue globally by Japanese text alone: the same line can require different voice, gender or meaning.
UI terms can share an accepted decision when their meaning and rendering constraints match.
Maintain a source census independent of the extractor; a successful extraction loop does not prove completeness.
Keep unknown fields and unresolved source readings in an explicit ledger; DazedTL's census, not the extractor, decides what is in scope.

As a starting point, group about 200–300 short units by scene/speaker continuity, adapting down for long passages, dense controls or context/output limits.
Use smaller batches after a validation failure, and increase only when the measured result remains reliable.
Do not split a scene merely to hit a fixed batch size.
Translate names and terminology before dependent dialogue when that prevents repeated revision.

## Organize the extracted lines without rewriting them

Under DazedTL's project helper, the extractor saves everything in scope as source units, and `organize` groups them into requests and compiles the run.
A unit is one message as the player reads it: join the lines an engine stores separately, such as RPG Maker's consecutive `401` commands, with newlines.
Requests hold a fixed number of units, each repeating the shared guidance, so a unit per stored line multiplies requests and cuts sentences apart; organize refuses RPG Maker units split that way.
Run the helper's `units-format` for the file's shape: stable occurrence IDs the injector maps back, scene and group keys in play order with each scene one whole event or conversation rather than one of its blocks, kinds, evidenced speakers or null, literal protected tokens and layout bounds.
In an RPG Maker game, give each unit its location, the data file and the JSON pointer of each of its lines, and `care: code` for text the game reads as code, such as a plugin command's or a script's words, so the user's edits on Lines go straight into the game.
Move game text only with scripts; never paste, retype or summarize the Japanese or its translation in replies or hand-written files.

```bash
<helper> organize --input .dazedtl/len-method/work/source-units.json --complete
```

Run the helper's `census` first; `--complete` is accepted only once the units cover everything it counted, and API estimates require it.
Coverage matches each counted run of Japanese by occurrence across the whole game: a unit's source must hold the text exactly as the game stores it, speaker prefixes and brackets included where the engine keeps them in the line, and each occurrence needs its own unit, though one unit covers every line of its message.
Rules apply before units, so text a rule sets aside never takes the unit for the same words where the player reads them.
When organize names text that isn't extracted, fix the extractor using the locations in `.dazedtl/len-method/work/census-uncovered.json`; set aside text players never see only with scope rules in `.dazedtl/len-method/work/scope-rules.json`.
The reply holds counts only, and errors name unit IDs, so fix the extractor and organize again.
Organize packs whole scenes of one group into requests sized for the mode (the model's entries per request for API work, about 250 lines in Assistant only), names the scenes in a packed request, splits larger scenes, gives each request up to 8 lines before it in its scene and group as context, never across a field's table, and binds the run to the units file.
A line an earlier request translated keeps that translation while its unit ID and source text stay the same, so organizing again after a guidance edit or an extractor fix packs only the lines without one, and the reply counts the rest as `translated`; a line saved in its own source text is not translated and is packed again.
A request holding such lines lists each stretch of them with the lines just before it and their earlier translation, so continue the scene from them.
Record what runtime substitutions such as `\N[1]` or `\V[3]` stand for in game.md, which every request carries.
On RPG Maker, give each actor's glossary row its ID, as in `ミカ (Mika) - Female, actor ID 1`: requests then show that actor's `\N[1]`, and a `\V[n]` a Control Variables script sets to that name, as the name, with the actor's glossary entry, so leave those codes in the units' source, and the tool puts each code back in a translation that writes the name.
Every request carries the full system, glossary, SFX, field instructions, preceding source context, speaker-bearing `user` payload and advisory reference translations.
In Assistant only under DazedTL, the session holding its prompt is the orchestrator and translates no request itself: `run --run ID` says how many workers to start and gives each worker's one-line prompt, and each worker, a subagent of its own, gets its rules, what the run's requests share and its first request from `brief`, saves each receipt with `accept --worker NAME --next`, which prints its next request, and declines a request it won't translate rather than softening or leaving out lines.
When the user tells the session to work alone, or it can't start subagents, it says so with `brief --run ID --alone "<why>"` and then reads each request with `request`, translates it and saves its receipt with `accept` itself.
`results --run ID` writes the accepted translations by unit ID for the injector, those organize kept from earlier requests included, and lists each line still without one under `missing`.
To review or correct a line organize kept, use the newest run: the line's progress export row names the earlier request as `batch` and `request_sha256`, `request --run ID --request-sha256 <request_sha256>` reads that request with its current translations, `result_sha256` and the lines the run kept from it under `kept`, and `review` and `accept` take it by that `batch` and `request_sha256`; change only the kept lines.

## Save small results; validate at the right scale

Apply the shared source-checked dialogue pass before saving a batch. At cross-batch reviews,
read split exchanges together so reply continuity and voice survive the batch boundary.

After each batch, save accepted outputs atomically and check IDs, untranslated/empty results, placeholder multisets, protected codes and local layout bounds.
Do not recompute the whole source/reference census or run every global rendering check merely because another small batch finished.
As a starting point, perform a cross-batch review after roughly 1,000–1,500 units, or sooner when a glossary decision, renderer, extractor, control-code handling or source scope changes.
Run the complete structural/coverage checks at the final milestone and whenever a change invalidates their assumptions.
Use incremental validation only when the validator can identify its affected dependency set.

Cache validation evidence by source/output, glossary/context, validator version, renderer/font and target-build fingerprints as applicable.
Reuse an unchanged check's actual saved evidence; never manufacture a source/review fingerprint just to reuse an output.
If any relevant dependency changes, invalidate the affected downstream checks and report them pending until rerun.
For MV/MZ, all final writes still pass through the project helper's `operation write_rpgmaker`; an external store or faster injector does not replace `_original` preservation or its fitting.
Keep the same original command structure and save identity unless an explicitly validated adapter provides the required mapping.

Update the GUI and the user using `progress-reporting.md` at every saved milestone and at least every 10 minutes.
Before a long wait or QA segment, state the remaining scope, estimate basis and next visible milestone.
Use targeted native checks for changed behavior; do not turn an ordinary translation follow-up into an unrequested full playthrough.
