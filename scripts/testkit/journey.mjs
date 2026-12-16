// The steps of a Guided translation as a user takes them, shared by the live
// test and test scenarios. Each drives the window with clicks; only what a
// user does in a native dialog or with their clipboard goes another way.
import fs from "node:fs";
import path from "node:path";
import { entries } from "../zip.mjs";
import { Page, until } from "./cdp.mjs";
import { model } from "./provider.mjs";

/**
 * Opens `game` from the start screen and chooses a method. The folder
 * dialog is native, so it answers through the main process the way a user's
 * choice would.
 * @param {Page} page
 * @param {{ root: string, inspect: number, game: string }} options
 */
export async function openGame(
  page,
  { root, inspect, game, method = "Guided steps" },
) {
  await chooseFolder({ root, inspect }, game);
  await page.click("Open a game");
  if (method !== "Guided steps") await page.click(new RegExp(`^${method}`));
  await page.click(`Start with ${method}`);
  if (method === "Guided steps") await page.waitText("Set up this game");
  if (method === "Assistant-led") await setVersion(page);
}

/**
 * Sets an Assistant-led game's version on Options, as the user does before
 * copying the starting prompt; the fixture game is untranslated.
 * @param {Page} page
 */
export async function setVersion(page, version = "1.0") {
  await page.click("Set game version");
  // Save waits for the version, and says so on screen.
  await page.waitText("Enter the game version.");
  await page.type("#game-version-version", version);
  await page.click("This game is untranslated");
  await page.click("Save version");
  await page.waitText(`${version} · Untranslated`);
}

/**
 * Makes the next native folder dialog answer `folder`, as a user's choice
 * there would.
 * @param {{ root: string, inspect: number }} app
 */
export async function chooseFolder({ root, inspect }, folder) {
  const main = await Page.connect(inspect, { root, node: true });
  await main.evaluate(
    `process.mainModule.require("electron").dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [${JSON.stringify(folder)}] })`,
  );
  main.close();
}

/**
 * Makes the next native file dialog, to open a file or to save one, answer
 * `file`, as a user's choice there would.
 * @param {{ root: string, inspect: number }} app
 */
export async function chooseFile({ root, inspect }, file) {
  const main = await Page.connect(inspect, { root, node: true });
  await main.evaluate(`(() => {
    const { dialog } = process.mainModule.require("electron");
    dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [${JSON.stringify(file)}] });
    dialog.showSaveDialog = async () => ({ canceled: false, filePath: ${JSON.stringify(file)} });
  })()`);
  main.close();
}

/** Sets up the open game as untranslated, with its version. */
export async function setUp(page, version = "1.0") {
  await page.type("#guided-version", version);
  await page.click("This game is untranslated");
  await page.click("Set up this game");
  await page.waitText("Setup complete.", 5 * 60_000);
}

/**
 * Saves a connection to the stand-in provider at `url` with free rates and
 * checks it, as Settings does, choosing the model `chosen`. With provider
 * "openai", it saves the OpenAI preset, which offers Batch; the app must run
 * with DAZEDTL_TEST_OPENAI_ENDPOINT naming the stand-in, as scenario apps do.
 * With "lmstudio", it saves the keyless LM Studio preset, which
 * DAZEDTL_TEST_LMSTUDIO_ENDPOINT points at the stand-in, and with "mistral"
 * the Mistral preset, which offers Batch at DAZEDTL_TEST_MISTRAL_ENDPOINT.
 * @param {Page} page
 */
export async function connect(page, url, provider = "custom", chosen = model) {
  const saved = await page.call("settings_get");
  // LM Studio's preset takes no key and prices every model at 0 itself.
  const keyless = provider === "lmstudio";
  const name =
    {
      custom: "Stand-in",
      lmstudio: "Stand-in LM Studio",
      mistral: "Stand-in Mistral",
    }[provider] ?? "Stand-in OpenAI";
  // A profile that has one already, such as after an update, keeps it.
  const earlier = saved.connections.find((item) => item.name === name);
  let settings = await page.call("connection_save", {
    revision: saved.revision,
    ...(earlier && { connection_id: earlier.id }),
    provider,
    name,
    secret: keyless ? "" : "stand-in-key",
    endpoint: url,
    protocol: "openai",
    organization: "",
    keyless,
    reuse_secret: false,
  });
  const connection = settings.activeConnectionId;
  settings = await page.call("settings_save", {
    revision: settings.revision,
    connection_id: connection,
    // The values this version keeps, so --from builds an older one too.
    values: { ...settings.values, language: "English", model: chosen },
    model_options: keyless
      ? {}
      : {
          [chosen]: {
            entriesPerRequest: null,
            pricing: "custom",
            inputRate: 0,
            outputRate: 0,
          },
        },
  });
  settings = await page.call("connection_check", {
    revision: settings.revision,
    connection_id: connection,
  });
  const check = settings.connections.find(
    (item) => item.id === connection,
  ).check;
  if (!["reachable", "verified"].includes(check.status))
    throw new Error(`Connection check: ${check.message}`);
}

const nothingToSend = "No new translation requests";

/**
 * Ticks or clears every file a Guided file list shows, with the checkbox in
 * its heading as a user does: a click on a mixed one ticks them all first.
 * @param {Page} page
 * @param {boolean} on
 */
export async function selectShown(page, on) {
  const read = () =>
    page.evaluate(`(() => {
      const box = document.querySelector(".file-browser-heading input[type=checkbox]");
      return box.indeterminate ? "mixed" : box.checked;
    })()`);
  for (let click = 0; (await read()) !== on; click++) {
    if (click === 2)
      throw new Error(
        `The file list's heading checkbox reads ${await read()}.`,
      );
    const before = await read();
    await page.click(/^Select all( matching)?$/);
    await until(
      "the heading checkbox to change",
      async () => (await read()) !== before,
    );
  }
}

/**
 * Runs one Guided translation task live: estimate, approve, wait for the run.
 * With `failed`, a run that fails, as one with lines the provider refuses
 * does, ends the step too. Returns how the run ended, or "No new translation
 * requests" when the estimate found nothing to send, was closed and the run
 * that writes earlier translations ended.
 * @param {Page} page
 * @param {string} task
 */
export async function translateTask(page, task, { failed = false } = {}) {
  await page.click(task);
  // A task whose files hold no line count yet, such as an Ace game's, starts
  // with none selected.
  if (/(^|\n)0 selected/.test(await page.text())) await selectShown(page, true);
  await page.click("Live");
  await page.click("Translate");
  const estimate = await until(
    `${task}'s estimate`,
    async () =>
      (await page.text()).includes(nothingToSend)
        ? nothingToSend
        : (await page.locate("Start Live translation")) && "requests",
    5 * 60_000,
  );
  if (estimate === nothingToSend) {
    await page.click("Close");
    await until(
      `${task}'s estimate to close`,
      async () => !(await page.text()).includes(nothingToSend),
    );
    // The check still writes earlier translations, in a run that sends
    // nothing; its files read Working until it ends.
    await page.idle();
    return nothingToSend;
  }
  await page.click("Start Live translation");
  // "Run finished." alone, or with what it saved and what failed; a failed
  // run's strip says so beside the task's title, or that a request may have
  // been sent when one's outcome is unknown, where releases before the strip
  // said the last run failed.
  const ending = failed
    ? /Run finished\b|Run failed\b|Not sure a request was sent\b|The last run failed/
    : /Run finished\.(?! ·)/;
  return until(
    `${task}'s run to end`,
    async () => ending.exec(await page.text())?.[0],
    5 * 60_000,
  );
}

/**
 * Applies the task's finished translation and waits until its files hold it
 * (`check`) and Apply's follow-up work ends.
 * @param {Page} page
 * @param {string} task
 * @param {() => unknown} [check]
 */
export async function applyTask(page, task, check) {
  // Another task's apply must not confirm this one's.
  if ((await page.text()).includes("Saved translations applied."))
    throw new Error(`${task} reports applied translations before applying.`);
  await page.click(/^Apply \(\d+\)$/);
  await page.click("Apply reviewed files");
  await page.waitText("Saved translations applied.");
  if (check) await until(`${task} to reach the game files`, check);
  // Apply's own follow-up work runs on after the files change, and the app
  // refuses the next action until it ends.
  await page.idle();
}

/** DazedTL's own files, which a release never carries: Ace's JSON export,
 * the project's folder and the game repository's Git files. */
const ownFile = /^(ace_json\/|\.dazedtl\/|\.git|README\.md$)/;

/**
 * Builds a patch ZIP from Release where it suggests, replacing an earlier
 * one, and returns its files' bytes by path. It must hold none of DazedTL's
 * own files.
 * @param {Page} page
 * @returns {Promise<Map<string, Buffer>>}
 */
export async function buildPatch(page) {
  // A started stage also reads "In progress" to screen readers.
  await page.click(/^5Release/);
  await page.click(/^Patch ZIP/);
  const [folder, name] = await page.evaluate(
    `[document.querySelector("[aria-label='Save in']").value, document.querySelector(".guided-package-fields input").value]`,
  );
  const archive = path.join(
    folder,
    name.endsWith(".zip") ? name : `${name}.zip`,
  );
  const earlier = fs.statSync(archive, { throwIfNoEntry: false })?.mtimeMs;
  await page.click("Review & build patch ZIP");
  await page.click(/^(Replace & build|Build) patch ZIP$/);
  await until(
    "the build to finish",
    async () =>
      fs.statSync(archive, { throwIfNoEntry: false })?.mtimeMs !== earlier &&
      !(await page.call("workspace_snapshot")).application.running,
    5 * 60_000,
  );
  const files = new Map(
    [...entries(fs.readFileSync(archive))]
      .filter((entry) => entry.type === "file")
      .map((entry) => [entry.path, entry.data]),
  );
  const own = [...files.keys()].filter((name) => ownFile.test(name));
  if (own.length)
    throw new Error(`The patch ZIP holds DazedTL's own ${own.join(", ")}.`);
  return files;
}

/** The Playtest panel on screen: its state and description. */
export const playtestPanel = (page) =>
  page.evaluate(`(() => {
    const panel = [...document.querySelectorAll("section.status-panel")].find(
      (item) => item.querySelector("h3")?.textContent === "Playtest" && item.getClientRects().length,
    );
    return panel
      ? { state: panel.dataset.state, description: panel.querySelector(".status-panel-header > p")?.textContent || "" }
      : null;
  })()`);
