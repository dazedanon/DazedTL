// Plays a movie of a game on its real engine, with this checkout's
// Electron, and prints what DazedTL's movie subtitles
// (DazedTL_MovieSubtitles.js) showed over it, for the movie scenarios:
// - an RPG Maker MV game the testkit made playable (playable.mjs), through
//   the game's own Play Movie event;
// - a TyranoScript game on TyranoScript's own engine (tyrano.mjs), whose
//   first scenario plays the movie with its [movie] tag.
//
//   electron scripts/testkit/movie.cjs <game folder> <movie> [<shot.png>]
//
// `movie` is the name the game plays it by: Play Movie's name in an MV
// game, the file in data/video in a TyranoScript game. It samples every
// frame until the movie has ended and the game went on: the movie's time
// and the subtitle on screen, kept where either changes. Its last line is
// the JSON { duration, samples, after, errors }: `after` says whether a
// subtitle element is still in the page once the movie ended, and `errors`
// holds the page's console errors. With `shot.png` it saves the game's
// picture the first time a line shows. The game folder is served read-only,
// and the game runs muted in a session with no network, as render.cjs runs
// it.
"use strict";

const { app, BrowserWindow, net, protocol, session } = require("electron");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

const [game, movie, shot] = process.argv.slice(
  process.argv.findIndex((arg) => arg.endsWith("movie.cjs")) + 1,
);
const tyrano = fs.existsSync(path.join(game, "tyrano"));
// The screen of an MV game, which the playable game keeps, or TyranoScript's.
const SCREEN = tyrano
  ? { width: 1280, height: 720 }
  : { width: 816, height: 624 };

protocol.registerSchemesAsPrivileged([
  {
    scheme: "game",
    // A movie streams in ranges.
    privileges: {
      standard: true,
      secure: true,
      supportFetchAPI: true,
      stream: true,
    },
  },
]);
app.commandLine.appendSwitch("force-device-scale-factor", "1");
app.disableHardwareAcceleration();

/** Runs `script`, an async function body, in the page and returns its value. */
const run = (window, script) =>
  window.webContents.executeJavaScript(`(async () => {
    const until = async (check, what, timeout = 30000) => {
      const end = Date.now() + timeout;
      for (;;) {
        const value = check();
        if (value) return value;
        if (Date.now() > end) throw new Error("Timed out waiting for " + what);
        await new Promise((resolve) => requestAnimationFrame(resolve));
      }
    };
    const frames = (count) => new Promise((resolve) => {
      const step = () => (count-- > 0 ? requestAnimationFrame(step) : resolve());
      step();
    });
    ${script}
  })()`);

/** Serves the game folder read-only to the game's session. */
function serve(gameSession, folder) {
  gameSession.protocol.handle("game", (request) => {
    const relative = decodeURIComponent(new URL(request.url).pathname);
    const file = path.resolve(folder, `.${relative}`);
    if (!file.startsWith(path.resolve(folder) + path.sep))
      return new Response("Outside the game.", { status: 403 });
    if (!fs.existsSync(file)) return new Response("Not found", { status: 404 });
    return net.fetch(pathToFileURL(file).href, { headers: request.headers });
  });
  gameSession.webRequest.onBeforeRequest((details, callback) =>
    callback({ cancel: !details.url.startsWith("game:") }),
  );
}

/**
 * Samples the movie from the frame `shown()` first holds until `ended()`
 * does, and returns what the frames showed. `video()` is the game's video
 * element and `shown()` whether the game shows the movie in it.
 */
const watch = `
  const boxes = () => [...document.querySelectorAll(".DazedTLMovieSubtitles")];
  const samples = [];
  let last = null;
  let sampling = true;
  const sample = () => {
    const element = video();
    const box = boxes()[0];
    const text = box && getComputedStyle(box).display !== "none" ? box.textContent : "";
    const key = text + "|" + !!box;
    if (key !== last && element && shown()) {
      samples.push({ t: +element.currentTime.toFixed(3), text, box: !!box });
      last = key;
      if (text && !window.dazedtlShot) window.dazedtlShot = "wanted";
    }
    if (sampling) requestAnimationFrame(sample);
  };
  sample();
  await start();
  await until(shown, "the movie to show");
  const duration = await until(() => video().duration, "the movie's length");
  await until(ended, "the movie to end", 60000);
  await frames(10);
  sampling = false;
  return { duration, samples, after: { box: boxes().length > 0, videoVisible: shown() } };
`;

/** Plays the movie through an MV game's Play Movie event. */
const playMv = `
  await until(() => SceneManager._scene instanceof Scene_Title, "the title screen");
  DataManager.setupNewGame();
  $gamePlayer.reserveTransfer($dataSystem.startMapId, $dataSystem.startX, $dataSystem.startY);
  SceneManager.goto(Scene_Map);
  await until(() => SceneManager._scene instanceof Scene_Map && SceneManager._scene.isActive() &&
    !$gamePlayer.isTransferring() && !SceneManager._scene._fadeDuration, "the map");
  const event = $gameMap.events().find((item) => item.event().pages.some((page) =>
    page.list.some((command) => command.code === 261 && command.parameters[0] === ${JSON.stringify(movie)})));
  if (!event) throw new Error("No event on the start map plays " + ${JSON.stringify(movie)} + ".");
  const video = () => Graphics._video;
  const shown = () => Graphics._isVideoVisible();
  const start = () => event.start();
  const ended = () => !Graphics.isVideoPlaying() && !$gameMap.isEventRunning();
  ${watch}
`;

/** Follows the movie a TyranoScript game's scenario plays by itself. */
const playTyrano = `
  const wanted = ${JSON.stringify(`/data/video/${movie}`)};
  let found = null;
  const video = () => found || (found = [...document.querySelectorAll("video")].find((item) =>
    decodeURIComponent(item.currentSrc || item.src).endsWith(wanted)) || null);
  const shown = () => !!video() && document.documentElement.contains(found) && found.offsetWidth > 0;
  const start = () => until(video, "the game to play " + wanted);
  const ended = () => !document.documentElement.contains(found);
  ${watch}
`;

app.whenReady().then(async () => {
  try {
    const gameSession = session.fromPartition("movie-game");
    serve(gameSession, game);
    const window = new BrowserWindow({
      show: false,
      useContentSize: true,
      ...SCREEN,
      webPreferences: {
        offscreen: true,
        session: gameSession,
        backgroundThrottling: false,
      },
    });
    window.webContents.setAudioMuted(true);
    const errors = [];
    window.webContents.on("console-message", (event) => {
      if (event.level === "error") errors.push(event.message);
    });
    // The game's picture the first time a line shows.
    const picture = async () => {
      const page = window.webContents;
      if ((await page.executeJavaScript("window.dazedtlShot")) !== "wanted")
        return;
      await page.executeJavaScript('window.dazedtlShot = "taken"');
      fs.writeFileSync(shot, (await page.capturePage()).toPNG());
    };
    const shots = shot
      ? setInterval(() => void picture().catch(() => {}), 50)
      : null;
    await window.loadURL("game://game/index.html");
    const seen = await run(window, tyrano ? playTyrano : playMv);
    clearInterval(shots);
    console.log(JSON.stringify({ ...seen, errors }));
    app.exit(0);
  } catch (error) {
    console.error(error.stack || error);
    app.exit(1);
  }
});
