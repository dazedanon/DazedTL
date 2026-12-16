// Gives the TyranoScript test game TyranoScript's own engine in place of
// its stand-in runtime, so a movie scenario plays the game's movies as a
// player's copy does (movie.cjs): the engine's open-source release (MIT),
// its page, engine folder and system settings. Nothing from a game is used,
// and the engine downloads once into .runtime instead of living in the
// repository.
import fs from "node:fs";
import path from "node:path";
import { runtime } from "../dependencies.mjs";
import { download } from "../setup.mjs";
import { entries, relative } from "../tar.mjs";

// TyranoScript 6.00.
const commit = "4868f30bca2d9bfdfd8239d9d1471e0ce7381730";
const release = {
  url: `https://codeload.github.com/ShikemokuMK/tyranoscript/tar.gz/${commit}`,
  hash: "6039d47a44552403defc76a476ff2074a6a55356fef618e421ad228bab63ada0",
};
/** What a game needs of the release: the rest is its sample game and tools. */
const kept = (name) =>
  name === "index.html" ||
  name === "LICENCE.txt" ||
  name.startsWith("tyrano/") ||
  name.startsWith("data/system/");

/** The engine's files, unpacked once from the pinned release. */
async function engine() {
  const folder = path.join(runtime, `tyranoscript-${commit.slice(0, 12)}`);
  if (fs.existsSync(path.join(folder, "index.html"))) return folder;
  const archive = await download(release, "TyranoScript");
  const partial = `${folder}.partial`;
  fs.rmSync(partial, { recursive: true, force: true });
  for (const entry of entries(archive)) {
    const name = entry.type === "file" ? relative(entry.path, 1) : null;
    if (!name || !kept(name)) continue;
    fs.mkdirSync(path.dirname(path.join(partial, name)), { recursive: true });
    fs.writeFileSync(path.join(partial, name), entry.data);
  }
  fs.renameSync(partial, folder);
  return folder;
}

/** Puts the engine in the TyranoScript game at `game`, over its stand-in. */
export async function makeTyranoPlayable(game) {
  fs.rmSync(path.join(game, "tyrano"), { recursive: true, force: true });
  fs.cpSync(await engine(), game, { recursive: true });
}
