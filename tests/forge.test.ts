import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import vm from "node:vm";
import { root } from "../scripts/dependencies.mjs";

const forge = path.join(root, "backend/dazedtl/engine/util/forge");
const quickLoad = fs.readFileSync(path.join(forge, "quick_load.js"), "utf8");
const bootstrap = fs.readFileSync(path.join(forge, "bootstrap.js"), "utf8");

type Settings = {
  shortcuts?: Record<string, { keyStr?: string; enabled?: boolean }>;
  config?: { showLauncher?: boolean };
};

/** A game folder whose starts run the bootstrap of a Forge installed with a
 * panel key, each start returning the settings Forge then reads; `save`
 * writes what the player's changes in Forge's own settings save. */
function forgeGame(t: test.TestContext) {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-forge-"));
  t.after(() => fs.rmSync(folder, { recursive: true, force: true }));
  fs.writeFileSync(path.join(folder, "index.html"), "");
  const file = path.join(folder, ".dazedtl", "forge-config.json");
  const read = () => JSON.parse(fs.readFileSync(file, "utf8")) as Settings;
  const panel = () => {
    const { shortcuts, config } = read();
    return { ...shortcuts?.toggle_ui, showLauncher: config?.showLauncher };
  };
  return {
    folder,
    start(installedKey: string) {
      const context: Record<string, unknown> = {
        require: createRequire(import.meta.url),
        location: {
          protocol: "file:",
          pathname: path.join(folder, "index.html"),
        },
        localStorage: { length: 0, getItem: () => null, removeItem() {} },
      };
      context.window = context;
      vm.runInNewContext(bootstrap, context);
      (context.dazedForgeBootstrap as (key: string) => void)(installedKey);
      return panel();
    },
    save(change: (settings: Settings) => void) {
      const settings = read();
      change(settings);
      fs.writeFileSync(file, JSON.stringify(settings));
    },
  };
}

test("a player's panel key and launcher choice outlast the game's next start", (t) => {
  // Every start put the installed key and the hidden launcher back, so a key
  // rebound or a launcher shown in Forge's settings was lost on each launch.
  const game = forgeGame(t);
  // A game that came with upstream Forge starts from the installed values.
  fs.writeFileSync(
    path.join(game.folder, "forge-config.json"),
    JSON.stringify({
      shortcuts: { toggle_ui: { keyStr: "ctrl c", enabled: false } },
      config: { showLauncher: true, uiScale: 120 },
    }),
  );
  const installed = { keyStr: "f10", enabled: true, showLauncher: false };
  assert.deepEqual(game.start("f10"), installed);

  game.save((settings) => {
    settings.shortcuts!.toggle_ui = { keyStr: "ctrl c", enabled: true };
    settings.config!.showLauncher = true;
  });
  const chosen = { keyStr: "ctrl c", enabled: true, showLauncher: true };
  assert.deepEqual(game.start("f10"), chosen);
  // A key the translator changes later replaces the installed one only.
  assert.deepEqual(game.start("f9"), chosen);
  game.save((settings) => (settings.shortcuts!.toggle_ui!.keyStr = "f9"));
  assert.deepEqual(game.start("f8"), { ...chosen, keyStr: "f8" });

  // Forge's "restore defaults" drops its saved keys: the installed key is the
  // default again, and the launcher stays as the player set it.
  game.save((settings) => delete settings.shortcuts);
  assert.equal(game.start("f8").showLauncher, true);

  // With the launcher hidden, the key is the only way to the panel, so a key
  // turned off or cleared comes back at the next start.
  game.save((settings) => {
    settings.shortcuts = { toggle_ui: { keyStr: "ctrl c", enabled: false } };
    settings.config!.showLauncher = false;
  });
  assert.deepEqual(game.start("f8"), {
    keyStr: "ctrl c",
    enabled: true,
    showLauncher: false,
  });
  game.save((settings) => (settings.shortcuts!.toggle_ui!.keyStr = ""));
  assert.deepEqual(game.start("f8"), { ...installed, keyStr: "f8" });
  // Beside a shown launcher, a key turned off stays off.
  game.save((settings) => {
    settings.shortcuts!.toggle_ui!.enabled = false;
    settings.config!.showLauncher = true;
  });
  assert.equal(game.start("f8").enabled, false);
});

/** Forge's quick load in a game whose scene manager changes scene only when
 * `change` runs, as a frame does once the old scene has stopped. */
function game() {
  class Scene_Base {
    initialize() {}
    create() {}
    start() {}
    addChild() {}
  }
  class Scene_Map extends Scene_Base {}
  const SceneManager = {
    _scene: new Scene_Map() as Scene_Base,
    _nextScene: null as Scene_Base | null,
    _stack: [] as (new () => Scene_Base)[],
    push(scene: new () => Scene_Base) {
      this._stack.push(this._scene.constructor as new () => Scene_Base);
      this.goto(scene);
    },
    pop() {
      this.goto(this._stack.pop()!);
    },
    goto(scene: new () => Scene_Base) {
      this._nextScene = new scene();
    },
    isSceneChanging() {
      return !!this._nextScene;
    },
    snapForBackground() {},
    backgroundBitmap: () => null,
    change() {
      this._scene = this._nextScene!;
      this._nextScene = null;
      this._scene.create();
      this._scene.start();
    },
  };
  const context: Record<string, unknown> = {
    Scene_Base,
    Sprite: class {},
    SceneManager,
    Promise,
  };
  context.window = context;
  vm.runInNewContext(quickLoad, context);
  const loads: string[] = [];
  /** Forge's own quick load: it replaces the game objects, then goes to the
   * map unless the save failed to load. */
  const load = (loaded: boolean) => (slot: number) => {
    loads.push(`${slot} in ${SceneManager._scene.constructor.name}`);
    if (loaded) SceneManager.goto(Scene_Map);
  };
  const start = context.__dazedForgeQuickLoad as (
    slot: number,
    load: (slot: number) => void,
  ) => void;
  const settle = () => new Promise((resolve) => setImmediate(resolve));
  return { SceneManager, Scene_Map, start, load, loads, settle };
}

test("quick load replaces the game objects only once the map scene has stopped", async () => {
  // Forge loaded the save while the map scene kept updating for its fade, so
  // the map ran the loaded objects against the old map and the game crashed.
  const { SceneManager, Scene_Map, start, load, loads, settle } = game();
  start(1, load(true));
  start(1, load(true));
  await settle();
  assert.deepEqual(loads, []);
  SceneManager.change();
  await settle();
  assert.deepEqual(loads, ["1 in QuickLoadScene"]);
  assert.ok(SceneManager._nextScene instanceof Scene_Map);

  // A save that fails to load returns to the scene quick load left.
  SceneManager.change();
  start(2, load(false));
  SceneManager.change();
  await settle();
  assert.deepEqual(loads.at(-1), "2 in QuickLoadScene");
  assert.ok(SceneManager._nextScene instanceof Scene_Map);
});
