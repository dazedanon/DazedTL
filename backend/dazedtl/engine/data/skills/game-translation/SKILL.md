---
name: game-translation
description: >-
  Translate or localize games into English, extract player-facing text, prepare
  glossaries and game bibles, validate UI layout, and build translation patches.
  Supports manual translation and user-selected API workflows across the engines
  covered by the references. Use for translation preparation, implementation,
  follow-up fixes, and patch delivery.
---

# Game Translation

End-to-end playbook for translating a Japanese game to English: **detect engine → extract player-facing text → translate behind a locked glossary + game bible → inject/patch → validate in-game**.
The translation must preserve meaning and character voice in natural English, alongside complete text coverage, stable terminology, and intact game controls.

## Language pair

This skill and its references are written for the default pair, a Japanese game translated into English.
DazedTL also translates other pairs whose languages use different scripts, such as an English game into Japanese; the brief that starts the run names the pair when it is not Japanese into English, and the request contexts DazedTL compiles carry it.
For another pair, read Japanese as the game's source language and English as the target wherever the guidance names the languages.
Guidance about Japanese itself (honorifics, kana and kanji, dropped pronouns, particles, the SFX dictionary and the base glossary's Japanese forms) applies to a Japanese source only, and rules for English text (contractions, the ASCII apostrophe) apply to an English target only.
The methodology itself (coverage, extraction, protected controls, fitting, injection, QA and delivery) applies to every pair.

## One prompt owns the whole run

The default request is a complete local translation and patch delivery. The user selects
the game and a few options, copies one prompt, and watches progress. Preparation,
translation, review and delivery are internal phases, not tasks the user must select.
Inspect saved status, source/translation stores, Git baselines, QA evidence and any
persisted API jobs before deciding where to begin. Resume valid work automatically;
repair missing or stale work without restarting completed phases. If the delivery is
already current and verified, report its paths and evidence instead of retranslating it.

In DazedTL's Assistant-led, the session the starting prompt is pasted into is the run's orchestrator and does none of a phase's work: the project helper's `orchestrate` names each phase in turn, a subagent the session starts does it from the steps `brief --phase` prints, and ends it with `finish --phase`.
Where this skill says to do something yourself, it is the work of whoever holds that phase.

Handle tools, original records, extraction, speaker mapping, references, glossary, game guidance,
translation batches, scoped images, fitting, injection, targeted QA, checkpoints outside DazedTL,
packaging and progress reports yourself. Completing setup.md's guidance-only phase is
the transition into translation, not a stopping point. Do not ask for another prompt,
task selection, manual file transfer or permission to continue at routine phase boundaries.
Explicitly narrower user instructions, such as preparation only or a targeted correction,
still define the scope; a legacy project.json task label does not.

Continue until the local delivery is verified or a question only the user can answer
blocks progress: spending approval, a missing API connection, denied access, or a decision
no source evidence settles. Never ask for routine confirmations or for checks you can make
yourself; record any check you cannot make as pending and continue.
Finish independent work before asking. In API mode, show the cost in the conversation;
the user approves it with the button on DazedTL's Progress tab, the only way a run
starts. Do not ask the user to estimate requests in the app or copy a second prompt.
Resume after the answer.
When a session or environment limit forces a handoff, save exact next actions and current
progress; the same starting prompt resumes the work. Do not promise background execution
after the assistant session ends. Uploading and publishing remain separate requests.

## DazedTL shared integration

Read `references/project-lifecycle.md` for the required source preservation, local Git baseline, checkpoints, resumable artifacts and delivery phases.
These are part of the same starting prompt, before and after the engine-specific translation work.
`main` contains only the reviewed runtime patch and minimal repository metadata.
`original` retains matching untranslated runtime files for restores and version updates; translation-only additions have no fabricated original.
All `.dazedtl` working records, source copies and QA artifacts remain ignored on both; Git keeps only the portable guidance the lifecycle names.
In DazedTL, the app commits your changes to the game as checkpoints itself; outside it, use the live `git-scope` helper the lifecycle describes before patch checkpoints.
Read `references/progress-reporting.md` and maintain the compact progress panel after each saved batch or milestone, and at least every 10 minutes during active work.
Report it with the project helper's `progress --input <report>`; keep the narrative in `status.md`.
The agent maintains this throughout the run without another user prompt.
For a fresh task, use the selected untranslated game as the initial source baseline.
Normal preparation such as `TranslationUpdateCheck` does not make it an existing translation.
Run `record_original` on that folder; do not demand a separately downloaded pristine copy unless concrete evidence shows the selected source is unsuitable.

For RPG Maker, use the same preparation steps as Workflow before translation: run the project helper's `operation rpgmaker_prepare` to format game JSON and plugin configuration and install GameUpdate with the MV/MZ startup check when the project's options include it.
Then `operation git_setup` records the prepared untranslated baseline under the version the user gave on Options.
`setup.md` loads Workflow's RPG Maker speaker, glossary, wrapping and investigation instructions for these games.
For Ace, the operation first converts Data with RV2JSON and formats its JSON export (`data_path` if not in `ace_json`), leaving native Marshal files intact.
Other engines keep their own preparation route; for WOLF, Unity, TyranoScript, KiriKiri and Bakin, `operation gameupdate` installs GameUpdate so players can update the patch, or takes it out when the options leave it out ([project-lifecycle.md](references/project-lifecycle.md)).
Existing updater configuration, README and ignore rules are preserved on reinstall.
The project's Options choose which tools go into the game: GameUpdate (on by default, saved as `install_gameupdate`), and for MV/MZ Forge (on, `install_forge`) and TL Inspector (off, `install_tl_inspector`).
`operation rpgmaker_prepare` installs the chosen ones through Workflow's bundled installers and saved playtest settings and takes out the others, and running it again on a prepared game applies a changed choice.
`operation package` refuses while the game's GameUpdate or Forge differs from the options, naming the operation that applies them; do not ask for another confirmation after the user has chosen.

This copy lives at `DAZEDTL_ROOT/data/skills/game-translation`. Resolve DAZEDTL_ROOT
as the bundled engine folder three levels above this skill folder, inside the DazedTL
application. Shared prompt defaults live in its sibling `../data/skills` folder and
are loaded through the application resource resolver. `tools/...` paths
are relative to this skill folder; `DAZEDTL_ROOT/...` paths use the live application.
Use current source symbols rather than historical line numbers in the reference examples.

The Len's Method handoff names the selected game and `.dazedtl/len-method` workspace.
Use the SAME project guidance as Workflow: `.dazedtl/glossary.txt`,
`.dazedtl/skills/game.md`, `.dazedtl/skills/quirks.md`, and the user's other custom
`.dazedtl/skills/*.md`. Setup and investigation are supplied in `setup.md` in that
workspace. The identity rules, evidence hierarchy, and ownership rules there also
apply to this route. Preserve source-supported uncertainty and reveal-sensitive aliases.

The handoff's `context.json` is generated by the live shared system-prompt loader.
Save the extracted lines as source units and run the project helper's `organize`, as described in `references/direct-workflow.md`; it groups and compiles every request, so the game text never passes through the assistant's own writing.
Each request carries the system prompt and matched glossary, for direct translation and API runs alike.
SFX and reference translations are advisory.
Organize again after guidance changes; retain the request fingerprint with retries and review records.
The helper's `context` is Guided steps' and reads nothing here: this route's context is `context.json` and `setup.md`, and the helper's `state` reports where the work stands.
The compiler itself makes no API calls and exports no credentials.

For dialogue, give each unit the speaker the engine's own evidence names.
Use resolved source names and null for unidentified speakers.
The compiler includes current speakers' glossary guidance and puts the line-to-speaker map in the returned `user` context, keeping the translatable source body unchanged.
Send that complete `user` field to the model.
Keep actual nameplate translation and injection separate from this metadata.
Preserve speaker/scene associations in stores and use the request fingerprint for cache/retry decisions; text-only dialogue dedup can reuse the wrong character's voice.
The agent extracts speaker metadata itself.

Apply the shared prompt's dialogue pass in both direct and API work: draft the exchange, read the
English in order for reply continuity, rhythm and distinct voices, then check every revision
against the Japanese for meaning, ambiguity and emotional force. Use source-supported voice notes
from `references/glossary-and-prompts.md`; preserve deliberate stiffness or formality in the source.
Apply the shared prompt's "Laughs and Character Sounds" guidance during drafting and polishing.
Preserve distinctive laughs, interjections, verbal tics, and recurring phrasing; natural English must not erase their recognizable sound or timing.
Use `references/sfx-onomatopoeia.md` for voiced sounds versus descriptive SFX and `references/glossary-and-prompts.md` to record recurring choices per speaker.
This is part of composing each translation, not a requirement for a second full-game provider run.
Keep scene boundaries and speaker associations when splitting batches, and check exchanges spanning
a split together at the next review checkpoint. Recheck controls and fit after wording changes.

When the user names previous games or a reference-corpus folder in the starting
instructions, follow `references/reference-translations.md` during setup. Inspect all
specified prequels, promote verified recurring terminology into this game's shared
glossary, and register aligned pairs for exact source matches. Handle discovery and
registration yourself within the selected task; the user need not configure a dialog
or supply a second prompt. Keep the supplied references read-only.

An existing JSON glossary can be imported through the same script's `import-glossary`
command. Conflicting current names block import until deliberately resolved. Keep old
JSON as an archive, and make all future guidance edits in the shared files. Historical
`glossary.json`, `game_prompt.md`, `vocab.txt` and provider prompts in the example
pipelines are adaptation examples. They are not additional authoritative files for this
integration. Keep longer synopsis, route and research notes in the workspace; assemble
translation instructions from the shared files without repeating their contents.

Keep authored tools, reviewed translation records and QA notes under the handoff's `.dazedtl/len-method/work/`.
Keep all workspace files ignored on both game branches and keep authored records as exports under `work/`; checkpoints do not cover ignored files.
Verify that Git tracks only the runtime patch and corresponding originals, with native bytes intact.

Read and reuse Len's tools, copying those that need adaptation into the workspace.
Use live DazedTL modules instead of a frozen DazedTL extract. Do not run a reference
pipeline with its original game's absolute paths or write generated output into the
application's shipped tool directories. Existing project-local copies from the earlier
ZIP integration may contain useful adaptations; preserve them and reconcile relevant
work with this shared contract rather than replacing them.

Before writing translated MV/MZ game JSON, follow the `_original` preservation procedure in `references/engine-rpgmaker.md`, including when an external store is used.
Stage reference-injector output and finalize each file with the project helper's `operation write_rpgmaker`, which also fits the text to the game's saved Line widths and lists the misfits to shorten.
Existing reference injectors do not call it automatically.
Keep source metadata immutable on reruns and verify the final source/live QA mappings.
For native/binary formats, retain equivalent source and injection sidecars in the separately backed-up workspace without changing engine schemas.

## Select the work mode before translation

The handoff explicitly names **Assistant only**, **Live API** or **API Batch**.
Keep that choice visible in the opening update and resume notes.
Direct work uses the coding assistant's access and plan limits; DazedTL makes no translation API calls.
In Assistant only under DazedTL, the session the prompt is pasted into is the orchestrator: workers it starts as subagents translate the requests, and it translates none itself unless the user tells it to work alone or it can't start subagents, which it tells the helper.
Read `references/direct-workflow.md` for batching, context reuse and validation cadence.

API Batch work reads `references/api-batch.md` first.
Reuse the app's API Settings, pricing helpers and supported Batch backend.
Prepare extraction, shared guidance and source units locally before paid submission; `organize` compiles the requests and the run carries the quote.
A whole-job price remains unavailable until the complete unit inventory exists; do not label missing prices as $0.
Present the run's quote in the conversation; the user approves it on DazedTL's Progress tab, which starts the run.
Changed source, scope, guidance, references or API settings require a fresh estimate; a quote is not a spending cap.

Only an explicit preparation-only request ends with extraction, guidance, request plan and validation plan.
For every mode, images follow the user's selected scope; finding Japanese art does not expand it.

## Content is never a scope decision

DazedTL's census decides what is in scope: every piece of Japanese text the original game holds.
Extract all of it, in every map, event, scene, database entry, script and plugin the game loads, including content that looks unused; never leave text out because of what it depicts.
If you won't translate something, decline its request instead: its lines stay counted and visible, and the user decides who translates them.
Keep age evidence accurate in the translation itself: cartoony, chibi and super-deformed art styles are common across adult casts, so do not infer that a character is underage from stylized proportions, short stature, a youthful face or an ambiguous label such as “girl”, "child", "kid", etc.
Use established lore and the complete scene context, never invent ages or change characterization, and see `references/review-decisions.md` when a decision is disputed or reversed.

## What counts as untranslated text

Text still needs English when it holds a Japanese letter or any Japanese punctuation mark.
Use this one class wherever a tool decides that: the census search, a runtime hook's lookup gate, its untranslated log, the coverage test, an extraction filter and the residual-Japanese check on output.

```python
JP_TEXT = (r"[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF"  # kana (with ・ ー), kanji
           r"\u3001-\u3006\u3008-\u303F"  # CJK punctuation 、。「」『』【】〜 (not U+3000, not 〇)
           r"\uFF01-\uFF5D\uFF5F-\uFF9F"  # full-width forms ！？：（）＜＞０-９ (not ～), half-width ｡｢｣ and katakana
           r"\u2025\u2026\u22EF"  # ellipses ‥ … ⋯
           r"\u2500\u2501]")  # dashes ─ ━ (not ―)
```

The same escapes work in a C# `Regex`, so a runtime hook uses the class unchanged.
DazedTL defines it once as `UNTRANSLATED_TEXT` in its `engine/util/languages.py` and reads a runtime hook's coverage answers by it, so English that a narrower class lets through is named as not clean.

A letters-only class such as `[぀-ヿ一-鿿]` misses lines like `……。`, `…ZZZ…。` and `────!!!`: in Labyrinth City Asylum a hook gated that way never looked up 586 such lines, its log and coverage test used the same gate, and the dialogue font drew `…` as centered dots.
The shipped English holds none of these marks; tidy them to ASCII (`…` to `...`, `！` to `!`, `─` to `-`) before the residual check.
The class leaves out `―` and `～`, since DazedTL writes an English em dash as `―` and a drawn-out word's `~` as `～`, the forms Japanese game fonts draw well.
English that keeps one would also make a runtime hook look the string up again on every character a typewriter effect adds.
A mark the English keeps on purpose stays out of the class for that game and is recorded in its notes: U+3000 padding in menus and moans, the `〇` and `●` censor glyphs, a bracket the game uses for a voice (Asylum's `＜＞` telepathy).
For a runtime hook, name the same marks to the project helper's `hook-probes --check --keep`, which judges the game's English with them left out; it takes punctuation and symbols only.
Classes about letters alone, such as the stranded-kana check, stay letters only.

## Commit messages never carry spoilers

A game's commit messages become public once its repository is pushed, so they never carry a spoiler.
Describe what changed in the files, such as the maps, terms or lines touched, and never name a plot reveal, secret identity, death, betrayal, twist, ending or late-game event, even though the glossary holds it for translation.
The same goes for release notes and pull request text written with a commit.
Reread the message before committing and remove anything a player who hasn't finished the game should not read.

## Work in measured milestones

1. Detect the engine/build, read its reference, and inspect the relevant existing tools in `references/tools-catalog.md` before adapting a pipeline.
2. See the untouched game run with the project helper's `launch-check --step untouched` before any other work, then preserve the source and prove a small delivery canary before bulk translation.
   Read the canary's strings in the picture `launch-check --step canary` saves of the game's real start; its title shows none of them, and a simulated start never counts.
   Each look reports a fact: judge it, fix what is the build's, tell the user plainly what you could not fix or see, and go on (`references/playtesting-and-release.md`).
   Asking again while what a look saw is unchanged answers from its record and starts nothing; `--again` looks anew, at most twice for a step until something changes.
3. Take DazedTL's census, the inventory of the original game's Japanese text that the extractor must cover, including plugin/script labels and runtime-generated text; images in the selected scope are inventoried separately.
   Keep stable occurrence IDs, source hashes, speaker/scene associations and a ledger of unresolved extraction.
   Set aside text players never see only with scope rules, as `references/review-decisions.md` describes.
4. Build shared glossary and game guidance using `references/glossary-and-prompts.md` and any user-supplied reference games.
   Preserve placeholders, control flow, internal identifiers, source-supported identity and uncertainty.
5. Translate, perform the source-checked dialogue pass, and save resumable batches with complete compiled context.
   Validate changed units immediately, then run corpus checks at bounded milestones instead of restarting the same full audit after every batch.
6. Fit both width and row count against the actual renderer using `references/text-fitting.md`.
   Check headings, icons, dynamic values and body text separately.
   Read compact JP-to-EN UI pairs for meaning and consistent names; automated checks cannot detect every misleading label.
7. Inject reviewed output and check the actual installed files, independent source/live mappings and save identity.
   For MV/MZ, use the source-preserving writer, which gives `System.json` its locale for the target; check locale-sensitive plugins and name input as described in `references/engine-rpgmaker.md`.
8. Run targeted native checks for affected renderers, windows, triggers and save behavior using `references/playtesting-and-release.md`.
   Record which scenes ran, which fixtures were synthetic and what remains untested.
   A full playthrough or a second tester is optional unless the user requests it; do not spend days grinding routes to finish a text QA task.
9. Re-inject before packaging, verify the payload allowlist and hashes, and test installation in a clean matching game copy.
   For a patch that carries a BepInEx plugin, first run `hook-probes`, start the game once, as a `launch-check` look does, and run `hook-probes --check` (`references/engine-unity-mono.md` Step 6): fix every line it names and check again, then go on and report plainly each line you could not fix.
   Then look at the finished build with `launch-check --step final`, judge what it reports and fix what is the build's; package it whatever the look showed, and say what it showed.
   Tell the user of a problem you could not fix with `launch-check --step final --problem "<sentence>"`, which DazedTL shows beside the build (`references/playtesting-and-release.md`).
   Follow the lifecycle's runtime-only Git scope and keep exports of ignored records.
   Draft a forum post only when requested, using `references/forum-post.md`; publishing requires its own authorization.

Update `progress.json` from saved records after batches/milestones and at least every 10 minutes while working.
Tell the user the completed/discovered count, whether corpus coverage is audited, the current phase, estimated remaining active work, the next milestone and any blocker.
Keep translation, review, image work, injection, QA and packaging separate.
Use measured throughput plus explicit phase estimates; suspend estimates when scope or evidence changes.
Show declined lines, set-aside counts by rule and unresolved extraction alongside progress.
A text bar at 100% never establishes release readiness.

## Engine detection

Look for these indicator files in the game folder:

| Indicator | Engine | Reference | Delivery |
|---|---|---|---|
| `data.win` / `game.unx` with `FORM`, `GEN8`, `STRG` (and `CODE` for VM) | **GameMaker** | **`engine-gamemaker.md`** | UTMT-backed per-literal append-and-redirect archive patch |
| `*_Data/Managed/Assembly-CSharp.dll` (+ `MonoBleedingEdge/`) | **Unity Mono** | `engine-unity-mono.md` | BepInEx 5 Harmony dictionary hook / force-locale |
| ...plus `PlayMaker.dll` and no JP in `Assets/Scripts/` | **Unity Mono + PlayMaker** | `engine-unity-mono.md` | Same, plus a `CsvReader.LoadFromString` prefix for CSV script tables |
| `GameAssembly.dll` + `global-metadata.dat` | **Unity IL2CPP** | `engine-unity-il2cpp.md` | BepInEx 6 IL2CPP Harmony hook |
| `package.json` + `nw.dll` / `www/` / `js/plugins/` | **RPG Maker MV/MZ** | `engine-rpgmaker.md` | Loose `data/*.json` + plugins |
| `Data.wolf` / `*.wolf` / `*.wolfx` | **Wolf RPG** | `engine-wolf.md` | WolfDawn unpack→inject→repack |
| `data/data.rbpack` + `data/bakinengine.dll` | **RPG Developer Bakin** | **`engine-bakin.md`** | `AppDomainManager` hook overlaying the launcher's temp folder |
| `data.dts` + SRPG Studio `game.exe` | **SRPG Studio** | `engine-srpg-studio.md` | Patched exe + loose `Project/` JSON |
| `Engine/` + `*.pak`/`*.utoc`/`*.ucas` | **Unreal** | `engine-unreal.md` | retoc/repak/UAssetGUI → patch pak |
| `*.xp3` | **KiriKiri** | `engine-vn-engines.md` | XP3 unpack, patch.xp3 |
| `Scene.pck` + `Gameexe.dat` + `SiglusEngine.exe` | **Siglus** | `engine-vn-engines.md` | Binary patch Scene.pck + exe + g00 |
| `*.ypf` / `*.ystb` | **YU-RIS** | `engine-vn-engines.md` | YPF/YSTB extract/repack |
| `resources/app.asar` or `app/` + `data/scenario/*.ks` | **TyranoScript/Builder** | **`engine-tyranoscript.md`** | Build-dependent loose override or verified ASAR installer |
| `*.pck` (Godot) | **Godot** | `engine-vn-engines.md` | PCK extract/repack |
| DXA archive + vertical-text images | **Trois** | `engine-vn-engines.md` | Loose-file override + font trick |
| `*.rpgproject` / `*.rmmzproject` / `.rpgmvp` / `.png_` | **RPG Maker MV/MZ (encrypted)** | `engine-rpgmaker.md` | Decrypt then loose `data/` |
| `Data/*.rvdata2` or `Game.rgss3a` | **RPG Maker VX Ace** | `engine-rpgmaker.md` | Ruby Marshal in place (`acetl/rvmarshal.py`), then EXTRACT the archive and move it aside - RGSS3 reads the archive before a loose file |
| `Data/*.rvdata` / `*.rxdata` | **RPG Maker VX / XP** | `engine-rpgmaker.md` | same Marshal round trip; only the class names differ |

If you can't tell, run Detect It Easy (`tools/.NET/die/diec.exe`, a download listed in `tools/THIRD-PARTY.md`) on the main exe, or check for a `_Data` folder (Unity) vs `www`/`data` (RPG Maker) vs a single big archive (VN engine).

## Read only the relevant supporting references

- `references/direct-workflow.md`: direct translation batching, bulk context compilation, compact lossless requests, caching and milestone validation.
- `references/api-batch.md`: agent-managed API preparation, in-conversation cost review and supported provider execution.
- `references/progress-reporting.md`: report schema, provisional/audited denominators, active time, bounded phase estimates and resume invalidation.
- `references/project-lifecycle.md`: source baselines, runtime patch Git scope, checkpointing, original records and delivery.
- `references/review-decisions.md`: the only ways text stays untranslated, disputed decisions, age evidence in translation, restored translations and visible omission counts.
- `references/field-guide.md`: detailed reference-pipeline choices and lessons; search only the relevant engine or failure class.
- `references/tools-catalog.md`: reusable tool paths; `tools/THIRD-PARTY.md` identifies dependencies absent from the bundle.
- `references/glossary-and-prompts.md`, `references/reference-translations.md`: identity, voice, terminology and previous translations.
- `references/text-fitting.md`, `references/sfx-onomatopoeia.md`: layout and sound/voice rendering.
- `references/playtesting-and-release.md`, `references/playtest-instrumentation.md`, `references/save-compatibility.md`: scoped native evidence, diagnosis, saves and clean delivery.
- `references/rpgmaker-mz-native-qa.md`: painted-panel, clipping, read-history and save lifecycle evidence for relevant MZ work.
- `references/image-translation.md`: authorized image work, visual review and verified injection.
- `references/llm-pipeline.md`: historical API adapter examples, only after current API preflight and shared-context requirements are satisfied.
- `references/quality-evaluation.md`: targeted quality assessment after deterministic gates pass; follow the selected API/direct mode.
- `references/version-updates.md`: identity-aware source updates and reuse.
- `references/forum-post.md`: requested release-post drafts.

Related reverse-engineering or IL2CPP skills may help if available; they are not required dependencies of this bundle.
