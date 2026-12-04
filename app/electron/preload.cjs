const { contextBridge, ipcRenderer } = require("electron");
// Electron prefixes an error a handler throws with its channel name; only the
// handler's own message is meant for the user.
const invoke = (channel, ...args) =>
  ipcRenderer.invoke(channel, ...args).catch((error) => {
    throw new Error(
      String(error?.message ?? error).replace(
        /^Error invoking remote method '[^']*': (?:[A-Za-z]*Error: )?/,
        "",
      ),
    );
  });
const homeArgument = "--dazedtl-home=";
contextBridge.exposeInMainWorld("dazedtl", {
  home: (
    process.argv.find((value) => value.startsWith(homeArgument)) || ""
  ).slice(homeArgument.length),
  call: (version, method, params = {}) =>
    invoke("dazedtl:call", version, method, params),
  ready: () => invoke("dazedtl:ready"),
  copyText: (text) => invoke("dazedtl:copy-text", text),
  copyDiagnostics: () => invoke("dazedtl:copy-diagnostics"),
  copyProblemReport: (context) =>
    invoke("dazedtl:copy-problem-report", context),
  copyFixTask: (context) => invoke("dazedtl:copy-fix-task", context),
  toolFeedback: (context, feedback) =>
    invoke("dazedtl:tool-feedback", context, feedback),
  saveToolFeedback: (name, text) =>
    invoke("dazedtl:save-tool-feedback", name, text),
  reportRendererError: (failure) => invoke("dazedtl:renderer-error", failure),
  reloadInterface: () => invoke("dazedtl:reload-interface"),
  chooseFolder: () => invoke("dazedtl:choose-folder"),
  chooseEditor: () => invoke("dazedtl:choose-editor"),
  chooseTranslationFile: () => invoke("dazedtl:choose-translation-file"),
  saveTranslationFile: (name) => invoke("dazedtl:save-translation-file", name),
  saveDiagnostics: (name) => invoke("dazedtl:save-diagnostics", name),
  openFolder: (kind, target) => invoke("dazedtl:open-folder", kind, target),
  notify: (message) => invoke("dazedtl:notify", message),
  phone: (message) => invoke("dazedtl:phone", message),
  guide: {
    read: () => invoke("dazedtl:guide-read"),
    image: (source) => invoke("dazedtl:guide-image", source),
    open: (href) => invoke("dazedtl:guide-open", href),
  },
  sound: {
    read: () => invoke("dazedtl:sound-read"),
    choose: () => invoke("dazedtl:sound-choose"),
    save: (sound) => invoke("dazedtl:sound-save", sound),
    clear: () => invoke("dazedtl:sound-clear"),
  },
  onClose: (handler, cancelled) => {
    let activeToken = 0;
    const respond = async (token) => {
      activeToken = token;
      let error = "";
      try {
        await handler();
      } catch (value) {
        error = value instanceof Error ? value.message : String(value);
      }
      try {
        await invoke("dazedtl:close-ready", { token, error });
      } catch {
        // Without a reply, the main process shows its close-timeout choice.
      }
    };
    const listener = (_event, token) => void respond(token);
    const cancelListener = (_event, token) => {
      if (token !== activeToken) return;
      activeToken = 0;
      cancelled();
    };
    ipcRenderer.on("dazedtl:closing", listener);
    ipcRenderer.on("dazedtl:close-cancelled", cancelListener);
    return () => {
      ipcRenderer.removeListener("dazedtl:closing", listener);
      ipcRenderer.removeListener("dazedtl:close-cancelled", cancelListener);
    };
  },
  updates: {
    state: () => invoke("dazedtl:updates"),
    check: () => invoke("dazedtl:update-check"),
    channel: (channel) => invoke("dazedtl:update-channel", channel),
    revert: () => invoke("dazedtl:update-revert"),
    keep: () => invoke("dazedtl:update-keep"),
    restart: () => invoke("dazedtl:update-restart"),
    onState: (handler) => {
      const listener = (_event, state) => handler(state);
      ipcRenderer.on("dazedtl:update-state", listener);
      return () => ipcRenderer.removeListener("dazedtl:update-state", listener);
    },
  },
  onStopped: (handler) => {
    const listener = (_event, message) => handler(message);
    ipcRenderer.on("dazedtl:stopped", listener);
    return () => ipcRenderer.removeListener("dazedtl:stopped", listener);
  },
});
