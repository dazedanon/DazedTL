// Gives the KiriKiri test game KiriKiri's own engine in place of its
// stand-in runtime, and plays it under Wine, so a movie scenario sees the
// game's movie as a player does: KiriKiri Z's release (free to
// redistribute under its own licence) and KAG3 for KiriKiri Z (free to
// modify and distribute). Nothing from a game is used, and both download
// once into .runtime instead of living in the repository.
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";
import { runtime } from "../dependencies.mjs";
import { download } from "../setup.mjs";
import { entries, relative } from "../tar.mjs";
import { screenshotDisplay } from "./display.mjs";
import { spawnGroup, stopGroup } from "./group.mjs";

// KiriKiri Z 1.4.0 r2.
const engineRelease = {
  url: "https://github.com/krkrz/krkrz/releases/download/1.4.0r2/krkrz_20171225r2.7z",
  hash: "a58da24a2e14eac102f0fd8bf66106b22ad238d17a317b8d44b65d68efb574df",
};
/** What a KAG3 game needs of the release: the engine and KAG's plugins. */
const engineFiles = {
  "krkrz_20171225/tvpwin32.exe": "Game.exe",
  "krkrz_20171225/plugin/menu.dll": "plugin/menu.dll",
  "krkrz_20171225/plugin/KAGParser.dll": "plugin/KAGParser.dll",
  "krkrz_20171225/license.txt": "license.txt",
};
// KAG3 for KiriKiri Z.
const kagCommit = "1f3ab309106d210e3169bbbe0fb4e066ae463b42";
const kagRelease = {
  url: `https://codeload.github.com/krkrz/kag3/tar.gz/${kagCommit}`,
  hash: "06e98999d8e57f820f21e4a690dea391c378a9092eff4144de0c73e2aa6d1d65",
};

/** The first of `names` on the PATH, or null. */
function tool(...names) {
  for (const name of names)
    for (const folder of (process.env.PATH || "").split(path.delimiter))
      if (
        folder &&
        fs
          .statSync(path.join(folder, name), { throwIfNoEntry: false })
          ?.isFile()
      )
        return path.join(folder, name);
  return null;
}

/** The engine's files, unpacked once from the pinned release, which is a
 * 7z archive that libarchive's bsdtar or 7z unpacks. */
async function engine() {
  const folder = path.join(runtime, "kirikiriz-1.4.0r2");
  if (fs.existsSync(path.join(folder, "Game.exe"))) return folder;
  const unpacker = tool("bsdtar", "7z", "7za");
  if (!unpacker)
    throw new Error(
      "The playable KiriKiri game needs bsdtar or 7z on the PATH to unpack KiriKiri Z's release.",
    );
  const partial = `${folder}.partial`;
  fs.rmSync(partial, { recursive: true, force: true });
  fs.mkdirSync(path.join(partial, "unpacked"), { recursive: true });
  const archive = path.join(partial, "release.7z");
  fs.writeFileSync(archive, await download(engineRelease, "KiriKiri Z"));
  const unpacked = spawnSync(
    unpacker,
    path.basename(unpacker) === "bsdtar"
      ? ["-xf", archive, "-C", path.join(partial, "unpacked")]
      : ["x", "-y", `-o${path.join(partial, "unpacked")}`, archive],
    { encoding: "utf8" },
  );
  if (unpacked.status !== 0)
    throw new Error(
      `KiriKiri Z's release did not unpack: ${(unpacked.stderr || unpacked.stdout || "").trim().split("\n").slice(-3).join(" ")}`,
    );
  for (const [from, to] of Object.entries(engineFiles)) {
    fs.mkdirSync(path.dirname(path.join(partial, to)), { recursive: true });
    fs.renameSync(path.join(partial, "unpacked", from), path.join(partial, to));
  }
  fs.rmSync(path.join(partial, "unpacked"), { recursive: true });
  fs.rmSync(archive);
  fs.renameSync(partial, folder);
  return folder;
}

/** KAG3's own scripts by their name in a game's data archive. */
async function kag() {
  const files = {};
  for (const entry of entries(await download(kagRelease, "KAG3"))) {
    const name = entry.type === "file" ? relative(entry.path, 2) : null;
    if (
      name &&
      entry.path.split("/")[1] === "data" &&
      (name === "startup.tjs" || name.startsWith("system/"))
    )
      files[name] = entry.data;
  }
  return files;
}

// Samples what the game shows over its opening when it is started with
// -samples=yes: every 50 ms the movie's time and the subtitle text on
// screen, which is a visible layer of DazedTL's inside the movie's layer
// whose pixels hold lettering. Once the movie ended it saves them, with
// what is left of the subtitles, and ends the game.
const sampler = `class MovieSampler
{
	var timer;
	var lines = [];
	var marked = false;
	function MovieSampler()
	{
		timer = new Timer(this, "onTimer");
		timer.interval = 50;
		timer.enabled = true;
	}
	function finalize()
	{
		invalidate timer;
	}
	function shown(target)
	{
		for(var i = 0; i < target.children.count; i++)
		{
			var layer = target.children[i];
			if(layer.name != "DazedTL_MovieSubtitles" || !layer.visible) continue;
			// Lettering is opaque and near white, with a dark edge.
			var lit = 0;
			for(var y = 0; y < layer.imageHeight; y++)
			{
				for(var x = 0; x < layer.imageWidth; x++)
				{
					var pixel = layer.getMainPixel(x, y);
					if(layer.getMaskPixel(x, y) > 200 && (pixel & 0xFF) > 200 && ((pixel >> 8) & 0xFF) > 200 && ((pixel >> 16) & 0xFF) > 200) lit++;
				}
			}
			if(lit < 40) return "";
			var shows = global.DazedTLMovieSubtitles.shows;
			for(var j = 0; j < shows.count; j++) return shows[j].text;
		}
		return "";
	}
	function onTimer()
	{
		var text = shown(kag.fore.layers[0]);
		lines.add("sample\\t" + kag.movies[0].position + "\\t" + text.replace(/\\n/g, " / "));
		if(text != "" && !marked)
		{
			marked = true;
			[text].save(System.exePath + "movie-line.txt");
		}
	}
	function done()
	{
		timer.enabled = false;
		// A game without subtitles holds no script of DazedTL's.
		var open = typeof global.DazedTLMovieSubtitles == "undefined" ? 0 : global.DazedTLMovieSubtitles.shows.count;
		lines.add("after\\t" + kag.fore.layers[0].children.count + "\\t" + open);
		lines.save(System.exePath + "movie-samples.txt");
		System.exit();
	}
}
var movieSampler;
var movieSamples = System.getArgument("-samples") == "yes";
`;

/**
 * The game's scenario: its opening, `movie`, played on a layer as a KAG
 * game does that draws over its movies, then the lines of `scenario`.
 */
const playing = (scenario, movie) =>
  [
    "[wait time=300]",
    "[layopt layer=message0 page=fore visible=false]",
    "[video visible=true mode=layer]",
    "[videolayer channel=1 page=fore layer=0]",
    "[layopt layer=0 page=fore visible=true left=0 top=0]",
    `[playvideo storage="${movie}"]`,
    '[eval exp="global.movieSampler = new MovieSampler()" cond="movieSamples"]',
    "[wv]",
    "[stopvideo]",
    "[wait time=200]",
    '[eval exp="movieSampler.done()" cond="movieSamples"]',
    "[layopt layer=0 page=fore visible=false]",
    "[layopt layer=message0 page=fore visible=true]",
    scenario,
  ].join("\n");

/**
 * What makes the KiriKiri game at `game` one KiriKiri's own engine runs:
 * the files of its data archive, with `scenario` after an opening that
 * plays `movie` from the game's video folder, and `install`, which puts
 * the engine in the game and takes the sound out of that movie, since
 * Wine passes an MPEG-1 movie's sound only with a GStreamer parser a
 * machine may lack, and a scenario plays no sound.
 */
export async function kirikiriPlayable(scenario, movie) {
  const folder = await engine();
  return {
    data: {
      ...(await kag()),
      "system/AfterInit.tjs": sampler,
      "scenario/first.ks": playing(scenario, movie),
    },
    install(game) {
      fs.cpSync(folder, game, { recursive: true });
      const file = path.join(game, "video", movie);
      if (!fs.existsSync(file)) return;
      const ffmpeg = tool("ffmpeg");
      if (!ffmpeg)
        throw new Error("The playable KiriKiri game needs ffmpeg on the PATH.");
      const silent = `${file}.silent.mpg`;
      const made = spawnSync(
        ffmpeg,
        ["-v", "error", "-y", "-i", file, "-an", "-c:v", "copy", silent],
        { encoding: "utf8" },
      );
      if (made.status !== 0)
        throw new Error(`ffmpeg did not copy ${movie}: ${made.stderr.trim()}`);
      fs.renameSync(silent, file);
    },
  };
}

/** Wine's own folder for the test game, made on its first run. */
const prefix = path.join(runtime, "kirikiri-wine");

/**
 * Plays the opening of a copy of the playable KiriKiri game at `game`, as
 * a player's copy holds it, under Wine on the private display `display`,
 * and returns what its sampler saw, as movie.cjs does for a game that is a
 * page: { duration, samples, after, errors }, each sample a change of the
 * text over the movie at `t` seconds. The copy goes to `folder`, and the
 * display's picture with the first line on screen to `shot`.
 * @param {{ game: string, folder: string, display: { display: string, env: Record<string, string> }, shot: string }} options
 */
export async function playKirikiri({ game, folder, display, shot }) {
  if (process.platform !== "linux" || !tool("wine"))
    throw new Error(
      "Playing the KiriKiri game needs Linux with Wine on the PATH.",
    );
  if (!display)
    throw new Error("Playing the KiriKiri game needs a private display.");
  fs.rmSync(folder, { recursive: true, force: true });
  fs.cpSync(game, folder, {
    recursive: true,
    // What a player's copy holds: no checkpoints and none of DazedTL's work.
    filter: (source) =>
      ![".git", ".dazedtl"].includes(
        path.relative(game, source).split(path.sep)[0],
      ),
  });
  const env = {
    WINEPREFIX: prefix,
    WINEDEBUG: "-all",
    // No prompts to install Mono or Gecko, and no menu entries.
    WINEDLLOVERRIDES: "mscoree,mshtml=;winemenubuilder.exe=d",
    DISPLAY: display.display,
    // Unset, Wine would draw on the desktop's own Wayland display.
    WAYLAND_DISPLAY: display.env.WAYLAND_DISPLAY,
  };
  const log = path.join(folder, "wine.log");
  const output = fs.openSync(log, "w");
  const child = spawnGroup(
    "env",
    [
      `--chdir=${folder}`,
      ...Object.entries(env).map(([name, value]) => `${name}=${value}`),
      "wine",
      "Game.exe",
      "-samples=yes",
    ],
    { stdio: ["ignore", output, output] },
  );
  fs.closeSync(output);
  let exited = false;
  child.on("exit", () => (exited = true));
  const samples = path.join(folder, "movie-samples.txt");
  const line = path.join(folder, "movie-line.txt");
  try {
    // Wine's first start makes its folder, which takes a while.
    const deadline = Date.now() + 4 * 60_000;
    let pictured = false;
    while (!fs.existsSync(samples)) {
      if (!pictured && fs.existsSync(line)) {
        screenshotDisplay(display.display, shot);
        pictured = true;
      }
      if (exited || Date.now() > deadline)
        throw new Error(
          `The KiriKiri game ${exited ? "ended" : "ran four minutes"} without playing its opening to the end; ${log} holds what Wine said.`,
        );
      await delay(40);
    }
  } finally {
    spawnSync("wineserver", ["-k"], {
      env: { ...process.env, ...env },
      timeout: 20_000,
    });
    await stopGroup(child.pid);
  }
  // KiriKiri saves text as UTF-16 with its mark.
  const raw = fs.readFileSync(samples);
  const text =
    raw[0] === 0xff && raw[1] === 0xfe
      ? raw.subarray(2).toString("utf16le")
      : raw.toString("utf8");
  const rows = text
    .split(/\r?\n/)
    .filter(Boolean)
    .map((row) => row.split("\t"));
  const changes = [];
  let duration = 0;
  for (const [kind, time, shown = ""] of rows) {
    if (kind !== "sample") continue;
    duration = Number(time) / 1000;
    if (shown !== (changes.at(-1)?.text ?? ""))
      changes.push({ t: duration, text: shown });
  }
  const after = rows.find(([kind]) => kind === "after");
  return {
    duration,
    samples: changes,
    after: { box: !after || Number(after[1]) > 0 || Number(after[2]) > 0 },
    errors: [],
  };
}
