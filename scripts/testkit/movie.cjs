// Plays a movie of an RPG Maker MV game the testkit made playable
// (playable.mjs) through the game's own Play Movie event, with this
// checkout's Electron, and prints what DazedTL's movie subtitles
// (DazedTL_MovieSubtitles.js) showed over it, for the movie scenarios.
//
//   electron scripts/testkit/movie.cjs <game folder> <movie name>
//
// It starts a new game on the start map, starts the event there whose Play
// Movie command plays `movie`, and samples every frame until the movie has
// ended and the event finished: the movie's time and the subtitle on
// screen, kept where either changes. Its last line is the JSON
// { duration, samples, after, errors }: `after` says whether the subtitle
// element is still in the page once the movie ended, and `errors` holds
// the page's console errors. The game folder is served read-only, and the
// game runs muted in a session with no network, as render.cjs runs it.
"use strict";

const { app, BrowserWindow, net, protocol, session } = require("electron");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

const [game, movie] = process.argv.slice(-2);
// The screen of an MV game, which the playable game keeps.
const SCREEN = { width: 816, height: 624 };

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

/** Plays the movie and returns what the frames showed. */
const play = `
  await until(() => SceneManager._scene instanceof Scene_Title, "the title screen");
  DataManager.setupNewGame();
  $gamePlayer.reserveTransfer($dataSystem.startMapId, $dataSystem.startX, $dataSystem.startY);
  SceneManager.goto(Scene_Map);
  await until(() => SceneManager._scene instanceof Scene_Map && SceneManager._scene.isActive() &&
    !$gamePlayer.isTransferring() && !SceneManager._scene._fadeDuration, "the map");
  const event = $gameMap.events().find((item) => item.event().pages.some((page) =>
    page.list.some((command) => command.code === 261 && command.parameters[0] === ${JSON.stringify(movie)})));
  if (!event) throw new Error("No event on the start map plays " + ${JSON.stringify(movie)} + ".");
  const samples = [];
  let last = null;
  let sampling = true;
  const sample = () => {
    const video = Graphics._video;
    const box = document.getElementById("DazedTLMovieSubtitles");
    const text = box && getComputedStyle(box).display !== "none" ? box.textContent : "";
    const key = text + "|" + !!box;
    if (key !== last && video && Graphics._isVideoVisible()) {
      samples.push({ t: +video.currentTime.toFixed(3), text, box: !!box });
      last = key;
    }
    if (sampling) requestAnimationFrame(sample);
  };
  sample();
  event.start();
  await until(() => Graphics._isVideoVisible(), "the movie to show");
  const duration = Graphics._video.duration;
  await until(() => !Graphics.isVideoPlaying() && !$gameMap.isEventRunning(), "the movie to end", 60000);
  await frames(10);
  sampling = false;
  return {
    duration,
    samples,
    after: { box: !!document.getElementById("DazedTLMovieSubtitles"), videoVisible: Graphics._isVideoVisible() },
  };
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
    await window.loadURL("game://game/index.html");
    const seen = await run(window, play);
    console.log(JSON.stringify({ ...seen, errors }));
    app.exit(0);
  } catch (error) {
    console.error(error.stack || error);
    app.exit(1);
  }
});
