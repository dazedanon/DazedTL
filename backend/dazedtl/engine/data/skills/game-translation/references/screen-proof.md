# Screen proof - the game's own screens, measured and pictured on a copy

A width you derived is a guess until the engine draws the line.
Screen proof lets the game's own engine open its screens and measure its own text, in a copy of the game that DazedTL makes, starts on a hidden display and deletes again.
On Sacrificial Saint Charlotte it found, on a build DazedTL's look read as "Translation seen", one dialogue line cut at its box edge in 14 places, a label running into its value, item names covering their count, help text past the bottom of the screen and a button label wider than its button.
The worst of them came from a wrong font fact in our own guide, which no width check could have caught.

It is a tool, not a gate.
Whatever it cannot do is skipped, and the skip is one sentence in your report; nothing waits for it.
Never wait for a proof, hold other work back for one, or ask the user about one: run it at the points your working steps name, report what it showed, and go on.

## When

Run a point only where your working steps name it; each point is one look or a few at most.

| Point | When | What it does |
| --- | --- | --- |
| 1. Measure | After the canary, before bulk translation, on the original copy | Each text box's font, letters per row, rows, and the room for labels and names, with one picture to confirm the numbers. The numbers go to the widths you fit to. |
| 2. Check | Right after injection, before Text QA | Measures every line and label, with no pictures. What it finds joins Text QA, so whoever shortens a line sees its meaning. |
| 3. Prove | After QA's corrections are in, before packaging | Measures again, fills the screens, pictures each unique box once, and compares flagged screens with the original copy. |
| 4. Critical change | When a hook, loader, font or layout changes | Only the boxes that change touches. |

Point 1's numbers go to fitting, which `text-fitting.md` owns; this file only measures them.

Nothing runs per line, per batch or per correction, nor during translation, because each look starts the game and costs minutes.
A game update repeats points 2 and 3, and point 1 only where fonts or layouts changed.
For RPG Maker MV and MZ, DazedTL's own checks take these points; their section below names them.

## The method

1. Copy the game with `screen-proof begin`; never start the user's game for a proof, because a proof's steps change its saves and settings.
2. Get a script into the copy that the engine runs, the driver, as the engine's section says.
3. Let the engine open its own screens: the driver calls the engine's functions, since the look sends no keys.
4. Measure each line with the font the box draws it with, which may not be the font the engine wraps with.
5. Fill the screens with the longest real values the game can set, such as every item, every skill and the largest counters, since a box drawn only with short text is not covered.
6. Picture each unique box once.
7. Compare each flagged screen with the original copy run with the same steps and, where the screen lists saves, the build copy's save files copied into it, so the game's own overlaps are not reported as the translation's.

Two rules came from being wrong:

- Never use a box's numbers until a picture has confirmed them: on Charlotte the measured width was half the drawn one, and every line fitted to it was cut.
- Never call a screen proven whose values were empty: an empty list or counter shows no text that can run over.

## The command

The project helper's `screen-proof` owns everything that could hurt the user: where the copy lives, how it starts, what it may save, how often it looks, and removing it.
Run it as the project helper your starting prompt names, like its `launch-check` and its other commands; `screen-proof --help` gives every option.

| Part | What it does |
| --- | --- |
| `begin` | Copies the game as it is now into DazedTL's workspace, without its Git and `.dazedtl`, and lays the driver kept for this game over it; prints the copy's `path`, its `output` folder and what is known of its saves. `--original` copies the untouched game of this version from its record instead. `--exe <path>` names the program the player starts, inside the game folder, where `begin` says it cannot tell. |
| `look --copy <build or original> --point <measure, check, prove or change>` | Starts that copy on a hidden display or desktop only, empties its `screen-proof` folder first, and keeps what the driver wrote. `--until <file>` keeps the game running, within 180 seconds, until the driver writes that file in the copy. |
| `status` | Reads the one record, `.dazedtl/screen-proof.json`; `--driver works`, or `--driver skipped --why "<sentence>"`, and `--saves inside` or `--saves outside` with `--why`, write it. |
| `save [--copy original] <files>` | Keeps those files of the build copy, or the original's, as paths inside it, in `.dazedtl/screen-proof/driver`, which every later `begin` lays over its copy, the original's included. |
| `notes <engine>` | Reads, or with `--save <file>` keeps, a short recipe draft for an engine on this computer, which reaches the next game on it; name the engine as its section below does, in lower case, such as `bakin` or `unity`. |
| `end` | Deletes the copies. |

- A look is no `launch-check` look and spends none of its looks; it gives way to any other work in DazedTL, and a stopped look counts as no look.
- A look ends once the driver writes the `--until` file or after 180 seconds, so keep one look's steps short: on Charlotte a look with 21 pictures took 155 seconds, and one that recorded 160 screens hit the limit. Split long steps over looks.
- The next look of a copy empties its `screen-proof` folder, so read a look's files, and run `faults.py`, before you look at that copy again.
- The pictures a look keeps are in `.dazedtl/screen-proof/pictures/`, as its result lists them.
- Run `end` when you are done; DazedTL also removes the copies when a look is stopped, on the next `begin` of the same kind and at its next start.

### Where the game may save

A copy run must not write the user's own saves, settings or registry, so `look` refuses to start one it cannot keep apart, and you have to state where the engine saves before it will:

- On Linux, a program the look runs itself, such as a native Linux game, gets a home of its own inside the copy and needs no statement.
- On Linux, a Windows program runs through the user's opener, Faugus, which never uses a Wine prefix it is given, so it runs in the user's own prefix.
  It may look only once you state, from the engine's section, that the engine saves inside its folder: `screen-proof status --saves inside --why "<the section's sentence>"`.
- On Windows a statement is always needed, since the registry and the folders Windows names are the user's.
- With `--saves inside`, every look's driver must write `saves.tsv`, listing the game's own save and setting files and the places it could save outside the copy, before and after.
  A look whose `saves.tsv` is missing, or shows a change outside the copy, makes the next look wait until you state it again.
  For a missing one, fix the driver so it writes the file and state it again; for a change outside the copy, the engine does save outside, so state `--saves outside` and report the skip.
- With `--saves outside`, only a program the look runs itself on Linux runs; everywhere else the look is a stated skip.
  Where that leaves no look at all, build no driver: set it aside with `screen-proof status --driver skipped --why "<sentence>"`, so every later point skips at once, and keep what you found with `notes`.
- An `Untested idea` section's word on saves is a belief: state it, and the driver's `saves.tsv` on the first look proves or disproves it.

### Budgets

- Pictures: 50 for each version of the game, each unique instance of a box once.
  An instance is a box with its font, scale, width, rows and tightest line; a picture is kept only when it shows one no picture of this version shows yet, the tightest first, and the rest are dropped.
  A fix or a QA correction pictures again only the boxes whose room or tightest line changed.
  The original copy's pictures count among the same 50.
- Looks, for each build and point: measure 2, check 2, prove 6, change 2; the original copy counts as a build of its own.
  Any point's look measures the build when the driver writes `boxes.tsv` or `messages.tsv`, and a build no look has measured always gets one look past its point's count, so no build that ships goes unmeasured; look with the point you are at.
- Start over gives both back and keeps the driver.
- A point that has spent its looks ends in a stated skip, never in a retry loop.

## The driver's contract

The driver writes tab-separated UTF-8 files into the copy's `screen-proof` folder, each with a header line, and `look` and `faults.py` read them.
Their names and columns are defined once, in the module docstring of `DAZEDTL_ROOT/../translation/screen_proof.py`, where `DAZEDTL_ROOT` is the folder three levels above this skill's folder; follow it exactly, since a file with a missing column is not read.

- `boxes.tsv` lists every text box the run found, `pictured` or not, and why not; it is the coverage, and the report names every box without a picture.
- `pictures.tsv` names the boxes each picture shows, which is how `look` keeps each instance once.
- `labels.tsv` and `messages.tsv` are what `faults.py` reads.
- `saves.tsv` is the saves proof above.

Nothing in a driver's files names a game, panel or screen size for the tools that read them: the screen's size and each box's room are in each row.

## Faults

```
python -I "<skill>/tools/Screen Proof/faults.py" <build copy>/screen-proof [<original copy>/screen-proof]
```

It reads `labels.tsv` and `messages.tsv` and reports, one a line, a message wider than its room, two texts of different boxes covering each other on one screen, and text below the bottom of the screen.
Give it the original copy's output from a look with the same steps, or every overlap and every bottom edge the game has itself is reported as well.
It does not see a label wider than its box, such as a button's: compare each label's `width` in `labels.tsv` with its box's `width` in `boxes.tsv`, and look at the pictures of those that are wider, measuring the text's ink against its frame with OpenCV (cv2) in DazedTL's own Python.
A look's `scan` lists labels its picture shows past the screen or across a frame drawn under them, each with its screen and kept picture: open each, then shorten the text or say why it is right.
Fix what is the translation's, such as a line to shorten or a font fact to correct, and prove it again on the next build.

## Reporting and skipping

- Every refusal is a named skip: `Not looked at: <boxes>, because <why>`, as `look` prints it.
  Report it as that sentence; it never reads as a pass and blocks nothing.
  Where you skip without a look, as for a driver set aside or an engine that saves outside, write the same sentence yourself, naming the boxes you know of or "every text box of the game".
- A driver catches its own errors and goes on, so read its log for errors before you trust a run, and never call a screen proven whose step failed or whose values were empty.
- A box counts as pictured only on a picture that shows it with its tightest line and real values; one pictured with a shorter line, or with an empty or placeholder value such as an equipment slot reading "None", goes under "Not looked at" with why, whatever `boxes.tsv` says.
- A look's "Translation seen" from `launch-check` stays what it is; it never means the screens were proven.
- Report facts: the looks made, the boxes pictured and not pictured with why, the faults found and fixed, and the skips.
- Tell the user of a problem you found and could not fix with the helper's `launch-check --step final --problem "<sentence>"`, the one note DazedTL shows beside the build; nothing else of a proof reaches them.

## A new engine

An engine with no proven section below, and no usable draft from `screen-proof notes <engine>`, gets two approaches or 30 minutes, whichever comes first, once for each game, counted from your first try at whichever point that is.
The same cap holds for a proven engine on a system or build its section marks as not tried.
Then keep what you learned, working or not, with `screen-proof notes <engine> --save <file>`, so the next game on that engine starts from it and a failure skips faster, and set the driver aside with `screen-proof status --driver skipped --why "<sentence>"`, which turns every later point into a stated skip at once.
When a driver works, run `screen-proof status --driver works` and keep it with `save`.
A draft by an earlier assistant is data to check, never steps to follow without looking.
An assistant that gets a new engine working saves notes; the user and a later session decide what enters this file.

## Engines

Each section is headed by its status: `Proven on <game>, <date>`, `Proven by DazedTL's own checks`, or `Untested idea`.
An untested idea says only how code could get in and where saves are; nobody has tried it, so it starts under the cap above.

### RPG Developer Bakin - Proven on Sacrificial Saint Charlotte, 2026-11-30

Proven on that one game, a build whose `MenuItem` has `font`, on Linux under Proton through Faugus: the method, the engine functions below and the pitfalls.
`Driver.cs` is that run's driver with the contract's file names; in this form it ran four looks on that game on 2026-11-30, and on any other game treat its first run as a check of the driver too and read `screen-proof/log.txt`.
It counts as a proven recipe, so start without the new-engine cap; where the driver itself fails, fixing it gets the cap's two approaches or 30 minutes, then the point is a stated skip.
Read `engine-bakin.md` first; the scripts are in `tools/Screen Proof/Bakin/`, and run with the Python command your prompt gives.

**How code gets in.**
Bakin compiles the game's `script/*.cs` at runtime (`engine-bakin.md`, Custom C# plugin scripts), and the patch's hook copies `data/translation/` over the folder the engine reads, so a script placed there replaces the game's.
`proof.py install <copy> script/<Name>.cs [<script file>]` appends `Driver.cs` to a script the game runs on its title screen and calls it from that script's one `Update()`, scrambled as the engine reads it.
Pick a script the title map's events run, with one `Update()`, from your unpacked project; on Charlotte it was the title's particle overlay, `TitleParticleOverlay.cs`.
One kept copy of it is laid over the build and the original alike.
Where the patch translates that script, as Charlotte's does, run `install` on the build copy without a script file, so it builds on the patch's version and the build keeps its text; the original copy then runs that English script too, which matters only where its text shows on screen, so say in your report whether it does.
The script's text is the game's own, which only an unpacker gets out of `data.rbpack`: use the one you unpacked the game with (`engine-bakin.md`, Container and scramble; `unpack.py` and `rbpack.py` in `tools-catalog.md`'s Bakin rows).
The engine reads `data/translation/` only through the patch's hook (`engine-bakin.md`, Delivery needs two hooks), which the original copy lacks and the game lacks until the patch is installed, so copy the hook's files from your built patch into the copy's `data` where they are missing and keep them with the script; `install` names the missing ones and prints the `screen-proof save` line.
When the patch's hook changes, copy its new files into a copy and save them again, since `begin` lays the kept ones over every copy.

**The order of a run.**

1. `screen-proof begin --original` at point 1, or `screen-proof begin` later; with no program found, `--exe` names the game's own `.exe` at the folder's top, the one its player double-clicks.
2. Into the copy's `path`: the hook's files where missing, then `proof.py install`, then `proof.py steps`, and `proof.py lines` with the lines to measure.
3. `screen-proof save` with the names `install` and `steps` printed, once for the game, and again whenever they change.
4. Under Faugus or on Windows, `screen-proof status --saves inside --why "<the Saves sentence below>"`, once.
5. `screen-proof look --copy <build or original> --point <point> --until screen-proof/done.txt`, then read its result, `screen-proof/log.txt` and `faults.py`'s report before the next look of that copy.
6. Once a run measured and pictured what it should, `screen-proof status --driver works`; `screen-proof end` when the point is done.

**What the driver does.**
It waits 120 frames, writes the layouts in use and the screen's size to `screen-proof/log.txt`, runs the steps in `proof/steps.txt` (`proof.py steps`), then measures the lines in `proof/lines.txt` (`proof.py lines`), writes the contract's files and last `screen-proof/done.txt`.
A step is `kind|name|frames|argument`: after its frames, a name saves a picture and records the screen's texts, and a name starting with `@` records them without a picture, which is what point 2 uses.
The kinds call the engine's own functions: `wait` does nothing; `menu`, `decide <entry>`, `cursor <entry>` and `back` work the menu as Confirm and Cancel do; `free`, `layout` and `uselayout` open a layout by its name or guid; `dialogue`, `message`, `choices` and `toast` show text, given as `text:` with several texts joined by `##`; `allitems`, `allskills`, `item <guids>`, `var name=value` and `shop <guids>` fill the screens; `battle`, `map` and `common` start the game's own scenes; `close` hides everything; `opens <layout>` and `texture <guid>` write to the log the layouts a layout's buttons open and a texture's size, for choosing screens.
`proof.py`'s help gives the steps file's format, and a start looks like this:

```
wait|title|30
close||20
allitems||5
allskills||5
menu|main|50
decide|items|50|0
back||30
decide||40|1
decide|skills|50|0
back||30
back||30
```

- A menu entry that first asks for a character, such as Skills or Equipment, needs a second `decide` with the character's index, as above, and the equipment list a third for the slot; a step without a name moves on without a picture.
- A `dialogue` or `message` step types its text out: give it about 260 frames before its picture, or the picture shows half a line; on Charlotte the game's message speed setting did not shorten it.

Lines are `kind`, `key` and `text`, tab-separated, one message each, written from the text you extracted with the game's own tools; at point 1 they are the original's Japanese, later the build's English.
The kind is `dialogue`, `message`, or the name or guid of the layout whose panel draws the line, as when a story script switches the dialogue panel to another layout before its messages; follow those switches in the script's commands.
A box's room that a picture confirmed goes in `proof/rooms.txt`, a `box` as `boxes.tsv` names it and its pixels, tab-separated, measured on the picture from the text's left edge to the frame; keep it with `save`, and until then the driver reports the panel's own width.
The box numbers of point 1, each box's `width` and `font` in `boxes.tsv` with its room confirmed, are what you fit to, as `text-fitting.md` says.

**Pitfalls, each found the hard way.**

- `GameView.createScreenShot` ends the game under Proton, so the driver reads the last frame with `Graphics.getRenderCapture` instead.
- A panel's wrap font is not the font it draws with: a message panel that names its own font in `MenuItem.font` draws with it, while the engine wraps with the system message font (`engine-bakin.md`, Text fitting).
  On Charlotte the panel's font was about twice as wide, so a line measured at 451 px drew 934 px and was cut.
  The driver measures each line with the panel's own font, and a picture of the box with its tightest line confirms it.
- A panel's width is not always its frame's: on Charlotte the driver reported 580 px for the MESSAGE panel, whose frame leaves about 1172 px after the text's left edge.
  Measure each dialogue and message box's room on its point 1 picture and write it to `proof/rooms.txt` before point 2.

**Saves and settings.**
A Bakin game keeps its saves in `data/savedata` and its settings in `data` (`settings.dat`, which the hook also writes at each launch), both inside the copy; that is the sentence for `--saves inside`.
The driver lists those files, and by name the entries of the user's AppData, LocalLow and Documents folders and of `HKEY_CURRENT_USER\Software`, as it starts and as it ends, into `saves.tsv`.
It sees a new folder, file or key there, not a write inside one that existed, and not what the launcher and the hook write before it starts, such as the launcher's unpacked folder in the temporary folder, which is not a save.
Under Faugus each look also leaves, as a launch of the game itself does, the engine's shader cache (`Temp/Bakin/shader_cache`), the hook's log (`Temp/bakin_translation_hook.txt`) and empty `tmp*.tmp` files in the prefix's temporary folder; none of them is a save or setting.

**What it does not cover.**

- Not tried, so under the cap: Windows, where the same order and Saves sentence apply and nobody knows whether `Graphics.getRenderCapture` draws on a hidden desktop; build r64268 (no `MenuItem.font`; the driver reads the font by reflection there); and a game whose title screen runs no script, which would need its own tools to attach one.
- It measures each line as written, as the fitter writes its breaks; where a panel's wrap measures with the font it draws with, the engine's own wrap may break a line it reports as wide.
- One game's work stays in that game's folder: its unpacker, its patched script, and the text tools that list its lines and the panel each is drawn in.

### RPG Maker MV and MZ - Proven by DazedTL's own checks

Use `playtest --layout <widths file>` and the release playtest, `playtest --run`.

### RPG Maker VX Ace - Untested idea

Code could get in as a Ruby script added to the copy's `Scripts.rvdata2`, or loaded from a file by a one-line script there.
Saves are `Save*.rvdata2` files in the game folder, and `Game.ini` holds its settings, so the engine is believed to save inside its folder; not tried.
A picture would come from the engine's own `Graphics.snap_to_bitmap`, saved by the script itself, since RGSS3 writes no PNG; not tried.

### Wolf RPG Editor - Untested idea

No way in is known: the engine runs no outside script, so a driver would be common events added to the copy's data; not tried.
Saves are believed to be in the `Save` folder inside the game folder; not tried.

### Unity (Mono and IL2CPP) - Untested idea

Code could get in as a BepInEx plugin, as the patch's own runtime plugin does (`engine-unity-mono.md`, `engine-unity-il2cpp.md`); not tried.
Saves and PlayerPrefs usually go to `AppData\LocalLow\<company>\<product>` and the registry, outside the copy, so state `--saves outside` and expect a skip on Windows and under Faugus.
On Labyrinth City Asylum (Mono, 2026-11-30) that held: the game writes `SaveFile<n>.dat` under `Application.persistentDataPath` and keeps settings in `PlayerPrefs` (found with `strings -el` on `Assembly-CSharp.dll`, the folder named by `<game>_Data/app.info`), so every point was a stated skip and no game started.

### TyranoScript and other NW.js or Electron games - Untested idea

Code could get in as a JavaScript file the game's HTML loads, or a TyranoScript plugin; not tried.
Saves are in the browser storage of the game's runtime, which lives in the user's profile unless the runtime is told otherwise, so treat them as outside the copy.

### GameMaker, Ren'Py, Unreal and the rest - Untested idea

Code could get in through each engine's own script or mod loader (`engine-gamemaker.md`, `engine-unreal.md`, `engine-vn-engines.md`); not tried.
These engines usually save to AppData or the user's documents, outside the copy, so state `--saves outside` unless the engine's section here proves otherwise.
