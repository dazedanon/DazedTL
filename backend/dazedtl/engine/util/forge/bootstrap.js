// Where Forge keeps a player's settings in a game DazedTL installed it in, and
// the values they start from. The installer puts this ahead of Forge's own
// code and calls it with the panel key the translator chose.
function dazedForgeBootstrap(toggleKey) {
  // Forge persists settings through NW.js. Resolve the file from the loaded
  // game rather than process.cwd(), which depends on how the executable was
  // launched. Keep it with DazedTL's other ignored per-game metadata.
  window.__dazedForgeConfigPath = ".dazedtl/forge-config.json";
  var forgeNativeFs = null;
  try {
    var forgeNw =
      typeof nw !== "undefined" ? nw : window.nw || null;
    var forgeRequire =
      typeof window.require === "function"
        ? window.require
        : typeof require === "function"
        ? require
        : forgeNw && typeof forgeNw.require === "function"
        ? forgeNw.require.bind(forgeNw)
        : null;
    var forgeFs = forgeRequire && forgeRequire("fs");
    var forgePath = forgeRequire && forgeRequire("path");
    var forgeProcess =
      (forgeRequire && forgeRequire("process")) ||
      (typeof process !== "undefined" ? process : null);
    forgeNativeFs = forgeFs || null;
    if (forgeFs && forgePath) {
      var pageDir = "";
      if (
        window.location &&
        String(window.location.protocol || "").toLowerCase() === "file:"
      ) {
        var pagePath = decodeURIComponent(window.location.pathname || "");
        if (/^\/[A-Za-z]:\//.test(pagePath)) pagePath = pagePath.slice(1);
        pageDir = pagePath ? forgePath.dirname(pagePath) : "";
      }

      // Packaged NW.js games use a chrome-extension:// URL, whose pathname is
      // merely /index.html. Resolve those games from NW/Node process paths and
      // select the first candidate that actually contains an RPG Maker entry.
      var forgeRootCandidates = [];
      function addForgeRoot(candidate) {
        if (!candidate) return;
        try {
          var resolved = forgePath.resolve(String(candidate));
          if (forgeRootCandidates.indexOf(resolved) < 0) {
            forgeRootCandidates.push(resolved);
          }
        } catch (e) {}
      }
      addForgeRoot(pageDir);
      addForgeRoot(forgeNw && forgeNw.App && forgeNw.App.startPath);
      if (forgeProcess) {
        if (forgeProcess.mainModule && forgeProcess.mainModule.filename) {
          addForgeRoot(forgePath.dirname(forgeProcess.mainModule.filename));
        }
        if (forgeProcess.execPath) {
          addForgeRoot(forgePath.dirname(forgeProcess.execPath));
        }
        if (forgeProcess.cwd) addForgeRoot(forgeProcess.cwd());
      }

      var gameRoot = "";
      for (var forgeRootIndex = 0; forgeRootIndex < forgeRootCandidates.length; forgeRootIndex++) {
        var rootCandidate = forgeRootCandidates[forgeRootIndex];
        if (String(forgePath.basename(rootCandidate)).toLowerCase() === "www") {
          rootCandidate = forgePath.dirname(rootCandidate);
        }
        if (
          forgeFs.existsSync(forgePath.join(rootCandidate, "index.html")) ||
          forgeFs.existsSync(forgePath.join(rootCandidate, "www", "index.html"))
        ) {
          gameRoot = rootCandidate;
          break;
        }
      }
      if (!gameRoot) gameRoot = forgeRootCandidates[0] || ".";
      var forgeDir = forgePath.join(gameRoot, ".dazedtl");
      var forgeConfig = forgePath.join(forgeDir, "forge-config.json");
      window.__dazedForgeConfigPath = forgeConfig;
      if (!forgeFs.existsSync(forgeDir)) forgeFs.mkdirSync(forgeDir);

      // Preserve settings from the upstream root-level and www locations and
      // the old relative-path patch (which could land under www for MV games).
      var legacyForgeConfigs = [
        forgePath.join(gameRoot, "forge-config.json"),
        forgePath.join(gameRoot, "www", "forge-config.json"),
        forgePath.resolve("forge-config.json")
      ];
      if (pageDir) {
        legacyForgeConfigs.push(
          forgePath.join(pageDir, ".dazedtl", "forge-config.json")
        );
      }
      for (var forgeIndex = 0; forgeIndex < legacyForgeConfigs.length; forgeIndex++) {
        var legacyForgeConfig = legacyForgeConfigs[forgeIndex];
        if (
          forgePath.resolve(legacyForgeConfig) !== forgePath.resolve(forgeConfig) &&
          forgeFs.existsSync(legacyForgeConfig) &&
          !forgeFs.existsSync(forgeConfig)
        ) {
          forgeFs.renameSync(legacyForgeConfig, forgeConfig);
        }
      }
    }
  } catch (e) {}
  // Some NW.js builds do not expose Node as window.require, and games can also
  // live in read-only folders. Prefer the per-game JSON, but retain settings in
  // a path-scoped browser fallback whenever that file cannot be used.
  var forgeFallbackKey =
    "dazedtl:forge-config:" +
    String((window.location && window.location.pathname) || "game") +
    ":" +
    String(window.__dazedForgeConfigPath);
  function forgeFallbackRead() {
    try {
      return localStorage.getItem(forgeFallbackKey);
    } catch (e) {
      return null;
    }
  }
  function forgeNativeExists(file) {
    try {
      return !!(forgeNativeFs && forgeNativeFs.existsSync(file));
    } catch (e) {
      return false;
    }
  }
  window.__dazedForgeFs = {
    existsSync: function (file) {
      return forgeFallbackRead() !== null || forgeNativeExists(file);
    },
    readFileSync: function (file, encoding) {
      var fallback = forgeFallbackRead();
      if (fallback !== null) return fallback;
      if (forgeNativeFs) return forgeNativeFs.readFileSync(file, encoding);
      throw new Error("Forge settings storage is unavailable");
    },
    writeFileSync: function (file, data, encoding) {
      var nativeError = null;
      if (forgeNativeFs) {
        try {
          forgeNativeFs.writeFileSync(file, data, encoding);
          try {
            localStorage.removeItem(forgeFallbackKey);
          } catch (e) {}
          return;
        } catch (e) {
          nativeError = e;
        }
      }
      try {
        localStorage.setItem(forgeFallbackKey, String(data));
        return;
      } catch (fallbackError) {
        throw nativeError || fallbackError;
      }
    },
    // Forge rereads its settings when the file's modification time changes.
    // The browser fallback has no file, so it reports a fixed time.
    statSync: function (file) {
      if (forgeFallbackRead() === null && forgeNativeExists(file)) {
        return forgeNativeFs.statSync(file);
      }
      return { mtimeMs: 0, mtime: new Date(0) };
    }
  };
  // Seed the consolidated store on boot and migrate every legacy forge:* key.
  // This also guarantees that a writable packaged game gets its JSON before
  // the first settings interaction.
  try {
    var forgeInitialConfig = {};
    if (window.__dazedForgeFs.existsSync(window.__dazedForgeConfigPath)) {
      try {
        forgeInitialConfig = JSON.parse(
          window.__dazedForgeFs.readFileSync(
            window.__dazedForgeConfigPath,
            "utf8"
          )
        );
      } catch (e) {
        forgeInitialConfig = {};
      }
    }
    function forgeDecodeSetting(value) {
      if (typeof value !== "string") return value;
      try {
        return JSON.parse(value);
      } catch (e) {
        return value;
      }
    }
    function forgeSettingObject(value) {
      value = forgeDecodeSetting(value);
      return value && typeof value === "object" && !Array.isArray(value)
        ? value
        : {};
    }
    for (var forgeConfigKey of Object.keys(forgeInitialConfig)) {
      if (forgeConfigKey.indexOf("forge:") === 0) {
        var normalizedForgeKey = forgeConfigKey.slice(6);
        if (!(normalizedForgeKey in forgeInitialConfig)) {
          forgeInitialConfig[normalizedForgeKey] = forgeDecodeSetting(
            forgeInitialConfig[forgeConfigKey]
          );
        }
        delete forgeInitialConfig[forgeConfigKey];
      }
    }
    try {
      for (var forgeStorageIndex = 0; forgeStorageIndex < localStorage.length; forgeStorageIndex++) {
        var legacyForgeKey = localStorage.key(forgeStorageIndex);
        if (legacyForgeKey && legacyForgeKey.indexOf("forge:") === 0) {
          var migratedForgeKey = legacyForgeKey.slice(6);
          if (!(migratedForgeKey in forgeInitialConfig)) {
            forgeInitialConfig[migratedForgeKey] = forgeDecodeSetting(
              localStorage.getItem(legacyForgeKey)
            );
          }
        }
      }
    } catch (e) {}
    // The installed panel key and the hidden launcher are where a game starts
    // from; what the player then sets in Forge's own settings stays. The key
    // last installed is kept beside Forge's settings, so a key the translator
    // changes later replaces that one and never a key the player chose.
    var forgeInstalled = forgeSettingObject(forgeInitialConfig.dazedtl);
    var forgeFirstStart = typeof forgeInstalled.toggleKey !== "string";
    var forgeShortcuts = forgeSettingObject(forgeInitialConfig.shortcuts);
    var forgeToggle = forgeSettingObject(forgeShortcuts.toggle_ui);
    var forgeSettings = forgeSettingObject(forgeInitialConfig.config);
    if (forgeFirstStart) {
      forgeToggle.enabled = true;
      forgeSettings.showLauncher = false;
    }
    if (
      forgeFirstStart ||
      typeof forgeToggle.keyStr !== "string" ||
      forgeToggle.keyStr === forgeInstalled.toggleKey
    ) {
      forgeToggle.keyStr = toggleKey;
    }
    // Without the launcher the key is the only way to the panel, so one the
    // player turned off or cleared is put back.
    if (
      forgeSettings.showLauncher !== true &&
      (forgeToggle.enabled === false || !forgeToggle.keyStr)
    ) {
      forgeToggle.keyStr = forgeToggle.keyStr || toggleKey;
      forgeToggle.enabled = true;
    }
    forgeShortcuts.toggle_ui = forgeToggle;
    forgeInitialConfig.shortcuts = forgeShortcuts;
    forgeInitialConfig.config = forgeSettings;
    forgeInstalled.toggleKey = toggleKey;
    forgeInitialConfig.dazedtl = forgeInstalled;
    window.__dazedForgeFs.writeFileSync(
      window.__dazedForgeConfigPath,
      JSON.stringify(forgeInitialConfig, null, 2),
      "utf8"
    );
  } catch (e) {}
}
