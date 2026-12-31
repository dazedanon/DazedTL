// Small test games for the live test and test scenarios: a base game from
// tests/fixtures plus variants laid over it, each adding what one kind of
// bug needs. A variant is a folder in tests/fixtures/game-variants whose
// files are copied over the game; its variant.json may add plugins to
// js/plugins.js, values to System.json, fields to database entries or new
// entries (`database`: file, entry ID, fields), maps to MapInfos.json, copies of
// Map001 as further maps (`mapCopies`), events to
// Map001 and commands to the village chief's event there, add random
// pictures, a few of them large, or PNG images, start an empty Git repository, and set the stand-in provider's
// mode, such as lines it refuses; its `eventText` and `engineOptions` are
// the Guided options scenarios save once the game is set up (gameOptions).
// makeRelease builds the developer's next version of a game.
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";
import { execFileSync } from "node:child_process";
import { root, python } from "../dependencies.mjs";
import { kirikiriPlayable } from "./kirikiri.mjs";
import { makePlayable } from "./playable.mjs";
import { makeTyranoPlayable } from "./tyrano.mjs";

const fixtures = path.join(root, "tests/fixtures");
const overlays = path.join(fixtures, "game-variants");

/** Base games, one of which comes first in a variant list. */
const bases = {
  mz: "The RPG Maker MZ fixture game (tests/fixtures/mz-game).",
  mv: "The MZ fixture game laid out as a deployed RPG Maker MV game: its data, js and img in www, NW.js's package.json beside it.",
  ace: "The RPG Maker VX Ace fixture game (tests/fixtures/ace).",
  wolf: "A WOLF RPG Editor game whose pictures sit in Data/Picture.wolf, packed by the bundled WolfDawn: a title screen with lettering and two CGs.",
  tyrano:
    "A TyranoScript game, its runtime a stand-in: data/scenario/first.ks holds a few lines of dialogue, two naming its forest and one an inn's price, and its theme a lettered menu button as a still GIF and a page cursor as an animated one.",
  kirikiri:
    "A KiriKiri game, its runtime a stand-in: an unencrypted data.xp3 holds scenario/first.ks, the TyranoScript game's lines, a title screen with lettering as a BMP, a lettered menu as a TLG and a CG as a PNG.",
  bakin:
    "An RPG Developer Bakin game, its pack and runtime stand-ins, for the steps that only recognize the game, such as operation gameupdate after fresh.",
  unity:
    "A Unity game, its runtime a stand-in: Fixture_Data/StreamingAssets/lines.json holds its dialogue by ID, among it Labyrinth City Asylum's quest reward line, which the game fills with string.Format, and a line of punctuation alone.",
};

/** Draws the TyranoScript game's theme images in the game at argv[1]: a
 * lettered menu button, a still GIF in a palette with a transparent color,
 * and a page cursor, an animated GIF. */
const tyranoTheme = `
import sys
from pathlib import Path
from PIL import Image, ImageDraw

theme = Path(sys.argv[1], "data/others/plugin/theme_kopanda_01/image")
(theme / "button").mkdir(parents=True)
(theme / "system").mkdir()
button = Image.new("P", (70, 30), 0)
button.putpalette([0, 0, 0, 40, 40, 90, 230, 230, 240, 120, 120, 180])
draw = ImageDraw.Draw(button)
draw.rounded_rectangle((1, 1, 68, 28), 6, fill=1, outline=3)
for left in range(14, 56, 12):
    draw.rectangle((left, 10, left + 8, 20), fill=2)
button.save(theme / "button/text_menu.gif", transparency=0)
frames = [Image.new("P", (24, 24), index) for index in (0, 1)]
for frame in frames:
    frame.putpalette([0, 0, 0, 255, 255, 255])
frames[0].save(
    theme / "system/nextpage.gif", save_all=True, append_images=frames[1:], loop=0
)
`;

/** The Unity game's lines by ID, as its assets hold them. */
const unityLines = {
  "guild/welcome": "ギルドへようこそ。",
  "level97/reward": "クエストクリア！\r\n報酬{0}ゴールドをもらった。",
  "level3/dots": "……。",
};

/** The TyranoScript and KiriKiri games' scenario, which Text QA can't read. */
const tyranoScenario = [
  "*start",
  "[cm]",
  "#リリ",
  "エルフの森へようこそ。[p]",
  "#",
  "宿代は100ゴールドだよ。[p]",
  "#リリ",
  "エルフの森はいつも静かなの。[p]",
  "おやすみなさい。[p]",
  "[s]",
  "",
].join("\n");

const u16 = (value) => {
  const bytes = Buffer.alloc(2);
  bytes.writeUInt16LE(value);
  return bytes;
};
const u32 = (value) => {
  const bytes = Buffer.alloc(4);
  bytes.writeUInt32LE(value);
  return bytes;
};
const u64 = (value) => {
  const bytes = Buffer.alloc(8);
  bytes.writeBigUInt64LE(BigInt(value));
  return bytes;
};

/**
 * A KiriKiri XP3 archive of `files` (name to text or bytes), each member
 * zlib-compressed with its checksum, as an unencrypted game ships it.
 * @param {Record<string, string | Buffer>} files
 */
function xp3(files) {
  const magic = Buffer.from("XP3\r\n \n\x1a\x8b\x67\x01", "latin1");
  const start = magic.length + 8;
  const bodies = [];
  const entries = [];
  let size = 0;
  for (const [name, text] of Object.entries(files)) {
    const data = Buffer.from(text);
    const stored = zlib.deflateSync(data);
    const chunks = Buffer.concat(
      [
        [
          "info",
          Buffer.concat([
            u32(0),
            u64(data.length),
            u64(stored.length),
            u16(name.length),
            Buffer.from(name, "utf16le"),
          ]),
        ],
        [
          "segm",
          Buffer.concat([
            u32(1),
            u64(start + size),
            u64(data.length),
            u64(stored.length),
          ]),
        ],
        // zlib ends its stream with the data's Adler-32, big-endian.
        ["adlr", u32(stored.readUInt32BE(stored.length - 4))],
      ].flatMap(([tag, chunk]) => [Buffer.from(tag), u64(chunk.length), chunk]),
    );
    entries.push(Buffer.from("File"), u64(chunks.length), chunks);
    bodies.push(stored);
    size += stored.length;
  }
  const index = Buffer.concat(entries);
  const packed = zlib.deflateSync(index);
  return Buffer.concat([
    magic,
    u64(start + size),
    ...bodies,
    Buffer.from([1]),
    u64(packed.length),
    u64(index.length),
    packed,
  ]);
}

/** The WolfDawn build bundled for this system. */
export const wolfTool = path.join(
  root,
  "backend/dazedtl/engine/util/wolfdawn/bin",
  process.platform === "win32" ? "windows/wolf.exe" : "linux/wolf",
);

const described = (name) => {
  const file = path.join(overlays, name, "variant.json");
  return JSON.parse(fs.readFileSync(file, "utf8")).description;
};

/** Every variant and what it holds. */
export const variants = {
  ...bases,
  ...Object.fromEntries(
    (fs.existsSync(overlays) ? fs.readdirSync(overlays) : [])
      .sort()
      .map((name) => [name, described(name)]),
  ),
  playable:
    "MV and MZ: RPG Maker MV's open-source engine, placeholder images and no sound, so the game runs in the release playtest. TyranoScript: the engine's own open-source release in place of the stand-in runtime. KiriKiri, with loose-movie: KiriKiri Z's own release and KAG3 in place of the stand-in runtime, the game playing its opening on a layer before its lines, without sound; it runs under Wine.",
  encrypted:
    "VX Ace only: the game's Data packed into an encrypted Game.rgss3a, as shipped Ace games are.",
  enigma:
    "MV and MZ: every file of the game packed into Game.exe by Enigma Virtual Box, as some developers ship games, Game.exe's own program a stand-in that doesn't run.",
};

const readJson = (file) => JSON.parse(fs.readFileSync(file, "utf8"));

/** Adds `entries` to the game's js/plugins.js. */
function addPlugins(game, entries) {
  const file = path.join(game, "js/plugins.js");
  const text = fs.readFileSync(file, "utf8");
  const list = JSON.parse(
    text.slice(text.indexOf("["), text.lastIndexOf("]") + 1),
  );
  fs.writeFileSync(
    file,
    `// Generated by RPG Maker.\nvar $plugins =\n[\n${[...list, ...entries]
      .map((entry) => JSON.stringify(entry))
      .join(",\n")}\n];\n`,
  );
}

/** A PNG chunk: its length, type, data and the CRC of type and data. */
function pngChunk(type, data) {
  const head = Buffer.alloc(8);
  head.writeUInt32BE(data.length, 0);
  head.write(type, 4, "latin1");
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(zlib.crc32(Buffer.concat([head.subarray(4), data])));
  return Buffer.concat([head, data, crc]);
}

/** picture()'s pixel at (x, y) as [red, green, blue]. */
const shade = (x, y, index) => [
  (x + index * 7) & 255,
  (y + index * 13) & 255,
  (index * 31) & 255,
];

/** picture()'s pixels as a 24-bit BMP, its rows bottom up. */
function bmp(width, height, index) {
  const stride = (width * 3 + 3) & ~3;
  const data = Buffer.alloc(stride * height);
  for (let y = 0; y < height; y++)
    for (let x = 0; x < width; x++) {
      const [red, green, blue] = shade(x, y, index);
      data.set([blue, green, red], (height - 1 - y) * stride + x * 3);
    }
  const header = Buffer.alloc(54);
  header.write("BM", 0, "latin1");
  header.writeUInt32LE(54 + data.length, 2);
  header.writeUInt32LE(54, 10);
  header.writeUInt32LE(40, 14);
  header.writeInt32LE(width, 18);
  header.writeInt32LE(height, 22);
  header.writeUInt16LE(1, 26);
  header.writeUInt16LE(24, 28);
  header.writeUInt32LE(data.length, 34);
  return Buffer.concat([header, data]);
}

/**
 * picture()'s pixels as KiriKiri's TLG5 with an alpha channel, each block's
 * planes stored uncompressed: every channel's difference from the pixel
 * above, less the left pixel's, blue and red less green's.
 */
function tlg5(width, height, index) {
  const pixel = (x, y) =>
    x < 0 || y < 0 ? [0, 0, 0, 0] : [...shade(x, y, index).reverse(), 255];
  const block = 4;
  const blocks = [];
  const sizes = [];
  for (let top = 0; top < height; top += block) {
    const rows = Math.min(block, height - top);
    const planes = [0, 1, 2, 3].map(() => Buffer.alloc(rows * width));
    for (let y = top; y < top + rows; y++)
      for (let x = 0; x < width; x++) {
        const value = (x, y) =>
          pixel(x, y).map((channel, at) => channel - pixel(x, y - 1)[at]);
        const here = value(x, y);
        const left = value(x - 1, y);
        const delta = here.map((channel, at) => channel - left[at]);
        const at = (y - top) * width + x;
        planes[0][at] = (delta[0] - delta[1]) & 255;
        planes[1][at] = delta[1] & 255;
        planes[2][at] = (delta[2] - delta[1]) & 255;
        planes[3][at] = delta[3] & 255;
      }
    const parts = planes.flatMap((plane) => [
      Buffer.from([1]),
      u32(plane.length),
      plane,
    ]);
    sizes.push(parts.reduce((total, part) => total + part.length, 0));
    blocks.push(...parts);
  }
  return Buffer.concat([
    Buffer.from("TLG5.0\x00raw\x1a", "latin1"),
    Buffer.from([4]),
    u32(width),
    u32(height),
    u32(block),
    ...sizes.map(u32),
    ...blocks,
  ]);
}

/**
 * An RGB PNG with pixels of its own: a gradient keyed on `index` under
 * `noise` rows of random pixels, which no compression shrinks, as a CG's
 * detail does not.
 */
function picture(width, height, index, noise) {
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header[8] = 8; // bits per channel
  header[9] = 2; // RGB
  const stride = width * 3 + 1;
  const raw = Buffer.alloc(stride * height);
  if (noise) crypto.randomFillSync(raw, 0, stride * Math.min(noise, height));
  for (let y = 0; y < height; y++) {
    raw[y * stride] = 0; // no filter
    if (y < noise) continue;
    for (let x = 0; x < width; x++)
      raw.set(shade(x, y, index), y * stride + 1 + x * 3);
  }
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    pngChunk("IHDR", header),
    pngChunk("IDAT", zlib.deflateSync(raw, { level: 1 })),
    pngChunk("IEND", Buffer.alloc(0)),
  ]);
}

/**
 * The Guided engine options the variants in `names` give the game's project
 * once it is set up: each one's `eventText`, the game's own event-text
 * settings as its applied findings save them, and `engineOptions`, other
 * options a user chose, such as source records off. Empty when none does.
 * @param {string[]} names
 */
export function gameOptions(names) {
  return Object.assign(
    {},
    ...names
      .filter((name) => fs.existsSync(path.join(overlays, name)))
      .map((name) => {
        const variant = readJson(path.join(overlays, name, "variant.json"));
        return { ...variant.eventText, ...variant.engineOptions };
      }),
  );
}

/** Lays the variant `name` over the MZ game at `game`, returning what it
 * asks of the stand-in provider. */
export function addVariant(game, name) {
  const folder = path.join(overlays, name);
  if (!fs.existsSync(folder))
    throw new Error(
      `No game variant named ${name}; choose from ${Object.keys(variants).join(", ")}.`,
    );
  const variant = readJson(path.join(folder, "variant.json"));
  fs.cpSync(folder, game, {
    recursive: true,
    filter: (source) => path.basename(source) !== "variant.json",
  });
  if (variant.plugins) addPlugins(game, variant.plugins);
  if (variant.maps) {
    const file = path.join(game, "data/MapInfos.json");
    const infos = readJson(file);
    for (const [id, name] of Object.entries(variant.maps))
      infos[Number(id)] = {
        id: Number(id),
        expanded: false,
        name,
        order: Number(id),
        parentId: 0,
        scrollX: 0,
        scrollY: 0,
      };
    fs.writeFileSync(
      file,
      JSON.stringify(Array.from(infos, (info) => info ?? null)),
    );
  }
  if (variant.mapCopies) {
    // Copies of Map001 after the game's own maps, each named and numbered,
    // as a big game's map list.
    const file = path.join(game, "data/MapInfos.json");
    const infos = readJson(file);
    const { count, name } = variant.mapCopies;
    for (let number = 1; number <= count; number += 1) {
      const id = infos.length;
      infos.push({ ...infos[1], id, name: `${name}${number}`, order: id });
      fs.copyFileSync(
        path.join(game, "data/Map001.json"),
        path.join(game, `data/Map${String(id).padStart(3, "0")}.json`),
      );
    }
    fs.writeFileSync(file, JSON.stringify(infos));
  }
  if (variant.system) {
    const file = path.join(game, "data/System.json");
    fs.writeFileSync(
      file,
      JSON.stringify({ ...readJson(file), ...variant.system }),
    );
  }
  if (variant.database) {
    // Fields of database entries, by file and entry ID, such as a note; an
    // ID the file lacks adds an entry, a copy of its first with that ID.
    for (const [name, entries] of Object.entries(variant.database)) {
      const file = path.join(game, "data", name);
      const rows = readJson(file);
      for (const [id, fields] of Object.entries(entries))
        Object.assign(
          (rows[Number(id)] ??= { ...rows[1], id: Number(id) }),
          fields,
        );
      fs.writeFileSync(file, JSON.stringify(rows));
    }
  }
  if (variant.events) {
    // New events on Map001, numbered after its own.
    const file = path.join(game, "data/Map001.json");
    const map = readJson(file);
    for (const event of variant.events)
      map.events.push({ ...event, id: map.events.length });
    fs.writeFileSync(file, JSON.stringify(map));
  }
  if (variant.chief) {
    // The commands go before the end of the chief's first page.
    const file = path.join(game, "data/Map001.json");
    const map = readJson(file);
    const list = map.events[1].pages[0].list;
    list.splice(
      list.findIndex((command) => command.code === 0),
      0,
      ...variant.chief,
    );
    fs.writeFileSync(file, JSON.stringify(map));
  }
  if (variant.assets) {
    // Random bytes, which no compression shrinks, as images and audio are.
    const folder = path.join(game, "img/pictures");
    fs.mkdirSync(folder, { recursive: true });
    const { files, megabytes, large } = variant.assets;
    const size = Math.floor((megabytes * 1024 * 1024) / files);
    // `large.files` of the pictures, spread evenly among the others, are
    // `large.megabytes` each instead.
    const every = large ? Math.floor(files / (large.files + 1)) : 0;
    for (let index = 0; index < files; index += 1)
      fs.writeFileSync(
        path.join(folder, `picture${String(index).padStart(5, "0")}.png`),
        crypto.randomBytes(
          every && (index + 1) % every === 0 && index + 1 <= every * large.files
            ? large.megabytes * 1024 * 1024
            : size,
        ),
      );
  }
  if (variant.images) {
    // Real PNGs at a game's sizes, each its own pixels, so the Image
    // Manager indexes, previews and groups them as a game's images.
    let index = 0;
    for (const {
      folder,
      name,
      count,
      width,
      height,
      noise = 0,
    } of variant.images) {
      const target = path.join(game, folder);
      fs.mkdirSync(target, { recursive: true });
      for (let number = 0; number < count; number += 1, index += 1)
        fs.writeFileSync(
          path.join(target, `${name}_${String(number).padStart(4, "0")}.png`),
          picture(width, height, index, noise),
        );
    }
  }
  if (variant.emptyRepository)
    // As DazedTL makes it for a record, on its translation branch.
    execFileSync("git", ["-C", game, "init", "-q", "-b", "main"], {
      stdio: "ignore",
    });
  return variant.provider || {};
}

/** The game's folder name, like a Japanese release's. */
export const gameName = (names) =>
  names[0] === "ace" ? "オークの逆襲 体験版" : "魔法少女の冒険 体験版";

/** The folder holding a game's data, js and img: www in a deployed MV game. */
export const contentFolder = (names, game) =>
  names[0] === "mv" ? path.join(game, "www") : game;

/**
 * Runs scripts/testkit/ace_game.py's `command` on the Ace game. A game is
 * built before any profile exists, so it compiles nothing, never into the
 * checkout the user's app may run from.
 */
const aceGame = (command, game) =>
  execFileSync(
    python,
    [
      "-X",
      "utf8",
      "-B",
      path.join(import.meta.dirname, "ace_game.py"),
      command,
      game,
    ],
    { encoding: "utf8" },
  );

/**
 * Packs every file of the game into its Game.exe, as Enigma Virtual Box
 * does, with scripts/testkit/enigma_game.py; built before any profile
 * exists, it compiles nothing.
 */
const enigmaGame = (game) =>
  execFileSync(
    python,
    [
      "-X",
      "utf8",
      "-B",
      path.join(import.meta.dirname, "enigma_game.py"),
      game,
    ],
    { encoding: "utf8" },
  );

/**
 * Builds a game from `names`: a base game first (mz when left out), then
 * variants in order. Returns the stand-in provider's mode the variants ask
 * for, such as lines to refuse.
 * @param {string[]} names
 * @param {string} game the new game folder
 * @param {(data: string) => void} [change] edits the database's JSON folder
 *   before the game is packed or encrypted
 */
export async function makeGame(names, game, change) {
  const [base, ...rest] = names[0] in bases ? names : ["mz", ...names];
  if (base === "wolf") {
    if (rest.length) throw new Error("No variant applies to the WOLF game.");
    if (change) throw new Error("The WOLF game has no database to edit.");
    // Its pictures are packed from a folder beside the game, as the
    // developer's editor packs them.
    const pictures = `${game}.pictures`;
    for (const [index, [name, width, height]] of [
      ["text_title.png", 320, 240],
      ["cg/cg_0000.png", 320, 240],
      ["cg/cg_0001.png", 320, 240],
    ].entries()) {
      fs.mkdirSync(path.dirname(path.join(pictures, name)), {
        recursive: true,
      });
      fs.writeFileSync(
        path.join(pictures, name),
        picture(width, height, index, 0),
      );
    }
    fs.mkdirSync(path.join(game, "Data"), { recursive: true });
    execFileSync(
      wolfTool,
      ["pack", pictures, "-o", path.join(game, "Data/Picture.wolf")],
      { stdio: "ignore" },
    );
    fs.rmSync(pictures, { recursive: true });
    fs.writeFileSync(path.join(game, "Game.exe"), "Game.exe stand-in");
    return {};
  }
  if (base === "tyrano") {
    if (rest.some((name) => !["movies", "playable"].includes(name)))
      throw new Error(
        "Only the movies and playable variants apply to the TyranoScript game.",
      );
    if (change)
      throw new Error("The TyranoScript game has no database to edit.");
    fs.mkdirSync(path.join(game, "data/scenario"), { recursive: true });
    // With movies, the game plays the opening before its first line, from
    // data/video, where the engine's [movie] tag reads it.
    const movies = rest.includes("movies");
    fs.writeFileSync(
      path.join(game, "data/scenario/first.ks"),
      movies
        ? tyranoScenario.replace(
            "*start\n",
            '*start\n[movie storage="opening.webm"]\n',
          )
        : tyranoScenario,
    );
    if (movies)
      fs.cpSync(
        path.join(overlays, "movies/movies"),
        path.join(game, "data/video"),
        { recursive: true },
      );
    fs.mkdirSync(path.join(game, "tyrano"));
    fs.writeFileSync(
      path.join(game, "tyrano/tyrano.js"),
      "// TyranoScript stand-in\n",
    );
    fs.writeFileSync(
      path.join(game, "index.html"),
      '<!doctype html><script src="tyrano/tyrano.js"></script>\n',
    );
    execFileSync(python, ["-I", "-B", "-c", tyranoTheme, game]);
    // The engine goes in last, over the stand-in runtime.
    if (rest.includes("playable")) await makeTyranoPlayable(game);
    return {};
  }
  if (base === "unity") {
    if (rest.length) throw new Error("No variant applies to the Unity game.");
    if (change) throw new Error("The Unity game has no database to edit.");
    const assets = path.join(game, "Fixture_Data/StreamingAssets");
    fs.mkdirSync(assets, { recursive: true });
    fs.writeFileSync(
      path.join(assets, "lines.json"),
      JSON.stringify(unityLines, null, 2),
    );
    fs.writeFileSync(path.join(game, "Fixture.exe"), "Fixture.exe stand-in");
    return {};
  }
  if (base === "bakin") {
    if (rest.length) throw new Error("No variant applies to the Bakin game.");
    if (change) throw new Error("The Bakin game has no database to edit.");
    fs.mkdirSync(path.join(game, "data"), { recursive: true });
    for (const name of ["data/data.rbpack", "data/bakinengine.dll", "Game.exe"])
      fs.writeFileSync(path.join(game, name), `${name} stand-in`);
    return {};
  }
  if (base === "kirikiri") {
    // Only a variant that adds files of its own applies, such as a loose
    // movie: the others edit the MZ game's database, maps and plugins.
    const added = rest.filter((name) => name !== "playable");
    if (
      added.some(
        (name) =>
          !fs.existsSync(path.join(overlays, name)) ||
          Object.keys(readJson(path.join(overlays, name, "variant.json"))).some(
            (key) => key !== "description",
          ),
      )
    )
      throw new Error(
        "Only variants that add files of their own apply to the KiriKiri game.",
      );
    if (change) throw new Error("The KiriKiri game has no database to edit.");
    fs.mkdirSync(game, { recursive: true });
    // With the engine, the game plays the loose movie before its lines.
    const playable = rest.includes("playable")
      ? await kirikiriPlayable(tyranoScenario, "op.mpg")
      : null;
    // KiriKiri picks an image's decoder by its extension.
    fs.writeFileSync(
      path.join(game, "data.xp3"),
      xp3({
        "scenario/first.ks": tyranoScenario,
        "image/text_title.bmp": bmp(320, 240, 0),
        "image/text_menu.tlg": tlg5(160, 90, 1),
        "bgimage/bg_0000.png": picture(320, 240, 2, 0),
        ...playable?.data,
      }),
    );
    fs.writeFileSync(path.join(game, "Game.exe"), "Game.exe stand-in");
    for (const name of added) addVariant(game, name);
    // The engine goes in last, over the stand-in runtime.
    playable?.install(game);
    return {};
  }
  if (base === "ace") {
    // Besides encrypted, only a variant that adds images applies: the
    // others edit the MZ game's database and plugins.
    const added = rest.filter((name) => name !== "encrypted");
    if (
      added.some((name) =>
        Object.keys(readJson(path.join(overlays, name, "variant.json"))).some(
          (key) => !["description", "images"].includes(key),
        ),
      )
    )
      throw new Error(
        "Only the encrypted variant and those adding images apply to the Ace game.",
      );
    // The fixture's other folders are the conversion tests' expected output.
    fs.cpSync(path.join(fixtures, "ace/Data"), path.join(game, "Data"), {
      recursive: true,
    });
    fs.writeFileSync(
      path.join(game, "Game.ini"),
      "[Game]\r\nRTP=RPGVXAce\r\nLibrary=System\\RGSS301.dll\r\nScripts=Data\\Scripts.rvdata2\r\nTitle=オークの逆襲\r\n",
    );
    // Stand-ins for what runs the game, which a release ships and a patch
    // leaves out.
    fs.mkdirSync(path.join(game, "System"));
    fs.writeFileSync(path.join(game, "Game.exe"), "Game.exe stand-in");
    fs.writeFileSync(path.join(game, "System/RGSS301.dll"), "RGSS stand-in");
    if (change) {
      // Edited as JSON, then saved back as the editor saves it.
      aceGame("extract", game);
      change(path.join(game, "ace_json"));
      aceGame("pack", game);
    }
    if (rest.includes("encrypted")) aceGame("encrypt", game);
    for (const name of added) addVariant(game, name);
    return {};
  }
  if (rest.includes("encrypted"))
    throw new Error("The encrypted variant applies to the Ace game only.");
  // Packed last, over every other variant's files.
  const packs = rest.includes("enigma");
  if (base === "mv") {
    // Deployed, MV keeps the game in www and NW.js's package.json beside it.
    const www = contentFolder(names, game);
    const mode = await makeGame(
      ["mz", ...rest.filter((name) => name !== "enigma")],
      www,
      change,
    );
    const manifest = readJson(path.join(www, "package.json"));
    fs.writeFileSync(
      path.join(game, "package.json"),
      JSON.stringify({ ...manifest, name: "", main: "www/index.html" }),
    );
    // A playable game has no MZ project file left.
    for (const name of ["package.json", "game.rmmzproject"])
      fs.rmSync(path.join(www, name), { force: true });
    if (packs) enigmaGame(game);
    return mode;
  }
  if (packs && base !== "mz")
    throw new Error("The enigma variant applies to the MV and MZ games only.");
  fs.cpSync(path.join(fixtures, "mz-game"), game, { recursive: true });
  const mode = {};
  for (const name of rest)
    if (!["playable", "enigma"].includes(name))
      Object.assign(mode, addVariant(game, name));
  change?.(path.join(game, "data"));
  // The engine goes in last, over every variant's data.
  if (rest.includes("playable")) await makePlayable(game);
  if (packs) enigmaGame(game);
  return mode;
}

/** Edits the JSON database file `name` in the folder `data`. */
function edit(data, name, change) {
  const file = path.join(data, name);
  const value = readJson(file);
  change(value);
  fs.writeFileSync(file, JSON.stringify(value));
}

/** What version 1.1 changes: a profile the translation changed gets a new
 * second line, and the first armor a description no one translated yet. */
export const release = {
  version: "1.1",
  profile: "森の村に住む元気な女の子。\n伝説の杖を探している。",
  description: "軽くて丈夫な木の盾。",
};

/**
 * Builds the developer's version 1.1 (`release`) of the game `names` builds,
 * at `folder`, laid out and encrypted as the game is. With `patch`, an
 * encrypted game's release is its new Game.rgss3a alone, as Ace updates
 * usually are.
 * @param {string[]} names
 * @param {string} folder
 * @param {{ patch?: boolean }} [options]
 */
export async function makeRelease(names, folder, { patch = false } = {}) {
  if (patch && !names.includes("encrypted"))
    throw new Error(
      "Only an encrypted Ace game's release comes as its archive.",
    );
  await makeGame(names, folder, (data) => {
    edit(data, "Actors.json", (actors) => {
      actors[1].profile = release.profile;
    });
    edit(data, "Armors.json", (armors) => {
      // The MZ game has no armor yet, and VX Ace's packing only changes the
      // records a game has, so the Ace armor gets a description it lacked.
      armors[1] ??= {
        id: 1,
        atypeId: 1,
        description: "",
        etypeId: 2,
        traits: [],
        iconIndex: 128,
        name: "木の盾",
        note: "",
        params: [0, 0, 0, 5, 0, 0, 0, 0],
        price: 50,
      };
      armors[1].description = release.description;
    });
  });
  if (patch)
    for (const name of fs.readdirSync(folder))
      if (name !== "Game.rgss3a")
        fs.rmSync(path.join(folder, name), { recursive: true });
}
