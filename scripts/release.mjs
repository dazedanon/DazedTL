// Publishes a DazedTL release from the dev branch: prints the commits and
// notes it ships (shipping), runs the release check (release-check.mjs), signs
// a manifest of every file, tags it, pushes it with dev to every mirror and
// reads each mirror back (publish). A stable release
// fast-forwards main to dev and commits there, once CI's full run on Windows
// has passed for that commit on GitHub (requireCI), files release/notes.md
// under its version in CHANGELOG.md and publishes them as the tag's GitHub
// Release; a prerelease such as 2.1.0-beta.1 is tagged on dev for the beta
// channel and leaves the notes pending. It holds the landing lock
// (scripts/land-lock.mjs) throughout, so no landing moves dev meanwhile.
//
//   node scripts/release.mjs key               create the signing key, once
//   node scripts/release.mjs 2.0.0 [--local] [--head <commit>]
//                                              release; --local skips pushing;
//                                              --head, dev's whole hash, exits
//                                              3 if dev moved past it
//   node scripts/release.mjs publish 2.0.0     finish v2.0.0 once tagged: push
//                                              it to every mirror, read them
//                                              back, publish its GitHub Release
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync, spawn, spawnSync } from "node:child_process";
import { setTimeout as sleep } from "node:timers/promises";
import {
  githubReader,
  githubWriter,
  ghToken,
  listRuns,
  plainJob,
  skippedJobs,
  waitForCI,
  withOneRerun,
  workflow,
} from "./ci-wait.mjs";
import { root } from "./dependencies.mjs";
import { devMoved, gitIn, withLock } from "./land-lock.mjs";
import {
  CHANGELOG,
  NOTES,
  addRelease,
  formatSections,
  notesTemplate,
  parseChangelog,
  parseNotes,
} from "./changelog.mjs";
import {
  compare,
  isVersion,
  mirrors,
  trustedKeys,
  verifyArchive,
} from "./update.mjs";

const keyFile =
  process.env.DAZEDTL_RELEASE_KEY ||
  path.join(
    process.platform === "win32"
      ? process.env.APPDATA || os.homedir()
      : process.env.XDG_CONFIG_HOME || path.join(os.homedir(), ".config"),
    "dazedtl-release",
    "signing-key.pem",
  );
const remote = "all";

const git = (...args) =>
  execFileSync("git", args, { cwd: root, encoding: "utf8" }).trim();
function step(command, args) {
  const result = spawnSync(command, args, { cwd: root, stdio: "inherit" });
  if (result.status !== 0)
    throw new Error(`${[path.basename(command), ...args].join(" ")} failed.`);
}
/** The public key's bytes, from a public key or the private key it pairs with. */
const der = (key) =>
  (key instanceof crypto.KeyObject && key.type === "public"
    ? key
    : crypto.createPublicKey(key)
  ).export({ type: "spki", format: "der" });

function createKey() {
  if (fs.existsSync(keyFile))
    throw new Error(`A signing key already exists at ${keyFile}.`);
  const { privateKey, publicKey } = crypto.generateKeyPairSync("ed25519");
  const name = crypto
    .createHash("sha256")
    .update(der(publicKey))
    .digest("hex")
    .slice(0, 16);
  const file = path.join("release", "keys", `${name}.pem`);
  fs.mkdirSync(path.join(root, "release", "keys"), { recursive: true });
  fs.writeFileSync(
    path.join(root, file),
    publicKey.export({ type: "spki", format: "pem" }),
  );
  fs.mkdirSync(path.dirname(keyFile), { recursive: true, mode: 0o700 });
  fs.writeFileSync(
    keyFile,
    privateKey.export({ type: "pkcs8", format: "pem" }),
    { mode: 0o600, flag: "wx" },
  );
  console.log(
    [
      `Created the signing key at ${keyFile}.`,
      "Back it up somewhere safe: installs only accept releases signed by a key they trust.",
      `Commit ${file} so installs trust it.`,
    ].join("\n"),
  );
}

/** The signing key, after checking that committed installs trust it. */
function signingKey() {
  if (!fs.existsSync(keyFile))
    throw new Error(
      `No signing key at ${keyFile}. Run: node scripts/release.mjs key`,
    );
  const key = crypto.createPrivateKey(fs.readFileSync(keyFile));
  const committed = new Set(git("ls-files", "release/keys").split("\n"));
  const trusted = fs
    .readdirSync(path.join(root, "release", "keys"))
    .some(
      (name) =>
        committed.has(`release/keys/${name}`) &&
        der(fs.readFileSync(path.join(root, "release", "keys", name))).equals(
          der(key),
        ),
    );
  if (!trusted)
    throw new Error(
      "Commit the signing key's public half in release/keys first.",
    );
  return key;
}

/**
 * Names a repository by its site and path, so the SSH and HTTPS addresses of
 * one mirror match: git@ssh.gitgud.io:DazedAnon/DazedTL.git and
 * https://gitgud.io/DazedAnon/DazedTL both give gitgud.io/dazedanon/dazedtl.
 */
export function repository(url) {
  const scp = /^[^@/]+@([^:/]+):(.+)$/.exec(url);
  let host = scp?.[1];
  let pathname = scp?.[2];
  if (!scp)
    try {
      ({ hostname: host, pathname } = new URL(url));
    } catch {
      return "";
    }
  const site = String(host).split(".").slice(-2).join(".");
  const name = String(pathname)
    .replace(/\.git$/, "")
    .split("/")
    .filter(Boolean)
    .slice(-2)
    .join("/");
  return `${site}/${name}`.toLowerCase();
}

/**
 * Where each mirror release/mirrors.json names is pushed: the "all" remote's
 * push URL for it, which holds the SSH address, or else, with `configured`
 * false, the URL mirrors.json names.
 * @param {import("./land-lock.mjs").Git} gitAt runs Git in `dir`
 * @param {string} dir the checkout whose mirrors.json and remote to read
 */
export function mirrorTargets(gitAt, dir) {
  const got = gitAt(["remote", "get-url", "--push", "--all", remote]);
  const pushUrls =
    got.status === 0 ? got.stdout.split("\n").filter(Boolean) : [];
  return mirrors(dir).map((/** @type {{ name: string, url: string }} */ m) => {
    const pushUrl = pushUrls.find(
      (url) => repository(url) === repository(m.url),
    );
    return {
      name: m.name,
      url: pushUrl ?? m.url,
      configured: Boolean(pushUrl),
    };
  });
}

/** Every mirror must be a push URL of the "all" remote. */
function checkRemote() {
  const missing = mirrorTargets(gitIn(root), root).filter(
    (target) => !target.configured,
  );
  if (missing.length)
    throw new Error(
      [
        `Add every mirror as a push URL of the "${remote}" remote, for example:`,
        "",
        `  git remote add ${remote} git@github.com:dazedanon/DazedTL.git`,
        `  git remote set-url --add --push ${remote} git@github.com:dazedanon/DazedTL.git`,
        `  git remote set-url --add --push ${remote} git@ssh.gitgud.io:DazedAnon/DazedTL.git`,
        `  git remote set-url --add --push ${remote} git@git-ssh.dazedtl.dev:dazed/DazedTL.git`,
        "",
        `Missing: ${missing.map((mirror) => mirror.url).join(", ")}`,
      ].join("\n"),
    );
}

/** The GitHub mirror's address and its owner/name, as the API names it. */
function githubMirror() {
  const site = mirrors(root).find((mirror) => mirror.type === "github");
  if (!site) throw new Error("release/mirrors.json names no GitHub mirror.");
  return {
    url: site.url.replace(/\/$/, ""),
    repository: new URL(site.url).pathname.replace(/^\/|\.git$|\/$/g, ""),
  };
}

/**
 * The runs of CI that a release counts: those started by hand on dev, which
 * run every job on Windows, where a push runs the checks alone.
 * @param {string} commit
 */
const fullRuns = (commit) => ({
  sha: commit,
  branch: "dev",
  event: "workflow_dispatch",
});
/** How many times, and how far apart, a refused start of CI is sent. */
const startTries = 3;
const startPause = 5000;

/**
 * Requires CI's full run on Windows (fullRuns) to have passed on GitHub for
 * `commit`, so main only moves to commits whose checks, live test and upgrade
 * test passed on Windows. A full run of the commit already there, from
 * an earlier try of this release or started by hand, stands, so a commit's
 * full run runs once; else it starts one on dev, pushing dev to `commit`
 * there first when GitHub's dev is elsewhere. A run still going is waited
 * for; a first failed attempt gets one rerun of its failed jobs, and a
 * second failure, a cancelled run or one that left a job out stops the
 * release.
 * @param {string} commit
 * @param {boolean} push
 * @param {{
 *   read?: (route: string) => Promise<any>,
 *   write?: (route: string, request?: { body?: unknown }) => Promise<unknown>,
 *   wait?: (ms: number) => Promise<unknown>,
 *   now?: () => number,
 *   pushDev?: () => void,
 *   log?: (line: string) => void,
 * }} [deps]
 */
export async function requireCI(commit, push, deps = {}) {
  const { repository } = githubMirror();
  const short = commit.slice(0, 7);
  const token = deps.read ? "" : ghToken();
  const {
    log = console.log,
    read = githubReader({ token, log }),
    write = githubWriter({ token }),
    pushDev = () => step("git", ["push", remote, "dev"]),
    wait = sleep,
    now,
  } = deps;
  const runs = await listRuns(read, repository, fullRuns(commit));
  if (!runs.length) {
    // A run started on dev builds whatever dev holds on GitHub then.
    const dev = await read(`repos/${repository}/git/ref/heads/dev`);
    if (dev?.object?.sha !== commit) {
      if (!push)
        throw new Error(`Push dev to GitHub so CI can test ${short} first.`);
      pushDev();
    }
    await startFullRun(repository, write, wait);
    log(`Started CI's full run on Windows for ${short}.`);
  }
  const result = await withOneRerun({
    wait: (rerun) =>
      waitForCI({
        ...fullRuns(commit),
        repository,
        read,
        rerun,
        wait,
        now,
        log,
      }),
    write,
    repository,
    log,
  });
  if (result.ok) {
    const { run } = result;
    if (run.head_sha !== commit)
      throw new Error(
        `CI was cancelled for ${short} and passed only for ${run.head_sha.slice(0, 7)} after it, so nothing was released: ${run.html_url}`,
      );
    const skipped = await skippedJobs(read, repository, run);
    if (skipped.length)
      throw new Error(
        `CI for ${short} left out ${skipped.map(plainJob).join(", ")}, so nothing was released: ${run.html_url}`,
      );
    log(`CI passed for ${short}.`);
    return;
  }
  // CI that did not start or finish is no red build.
  if (result.reason)
    throw new Error(`${result.reason} ${result.run?.html_url ?? ""}`.trim());
  const { run } = result;
  throw new Error(
    [
      `CI ${run.conclusion === "failure" ? "failed" : `ended as ${run.conclusion}`} for ${short}${result.failed.length ? `: ${result.failed.join(", ")}` : ""}.`,
      run.html_url,
      `Read the log with: gh run view ${run.id} --repo ${repository} --log-failed`,
      // The release takes the commit's newest full run again, so a cancelled
      // one stands until another starts.
      run.conclusion === "cancelled"
        ? "Nothing was released. Start a fresh full run with: gh workflow run CI --ref dev, then release again."
        : "This release owns the red build: fix it forward on dev or revert the commit that broke it, then release again.",
    ].join("\n"),
  );
}

/**
 * Starts CI's full run on dev as GitHub holds it. GitHub can refuse with 422
 * for a branch pushed a moment ago, so a refusal is sent again a few times.
 * @param {string} repository
 * @param {(route: string, request?: { body?: unknown }) => Promise<unknown>} write
 * @param {(ms: number) => Promise<unknown>} wait
 */
async function startFullRun(repository, write, wait) {
  for (let attempt = 1; ; attempt++)
    try {
      await write(
        `repos/${repository}/actions/workflows/${path.basename(workflow)}/dispatches`,
        { body: { ref: "dev" } },
      );
      return;
    } catch (error) {
      const refused = / 422 /.test(
        error instanceof Error ? error.message : String(error),
      );
      if (attempt >= startTries || !refused) throw error;
      await wait(startPause);
    }
}

/**
 * Publishes the GitHub Release of a pushed stable tag, named like the tag
 * message, with the version's CHANGELOG.md entry as its notes, and marks it
 * the latest release. A rerun updates the Release the tag already has
 * instead of adding another. Resolves the Release's page.
 * @param {{
 *   version: string,
 *   changelog: string,
 *   repository: string,
 *   read: (route: string) => Promise<any>,
 *   write: (route: string, request: { method?: string, body?: unknown }) => Promise<any>,
 * }} options `changelog` is CHANGELOG.md as the tag holds it.
 */
export async function publishRelease({
  version,
  changelog,
  repository,
  read,
  write,
}) {
  const tag = `v${version}`;
  const entry = parseChangelog(changelog).find(
    (release) => release.version === version,
  );
  if (!entry?.sections.length)
    throw new Error(`${CHANGELOG} at ${tag} has no notes for ${version}.`);
  // Creating a Release for a tag GitHub lacks would make a new tag there.
  if (!(await read(`repos/${repository}/git/ref/tags/${tag}`)))
    throw new Error(`GitHub does not have ${tag}; push it first.`);
  const release = {
    name: `DazedTL ${version}`,
    body: formatSections(entry.sections).trimEnd(),
    draft: false,
    prerelease: false,
    make_latest: "true",
  };
  const existing = await read(`repos/${repository}/releases/tags/${tag}`);
  const published = existing
    ? await write(`repos/${repository}/releases/${existing.id}`, {
        method: "PATCH",
        body: release,
      })
    : await write(`repos/${repository}/releases`, {
        body: { tag_name: tag, ...release },
      });
  return published?.html_url ?? "";
}

/**
 * Publishes `version`'s GitHub Release from its tag, the last step of a
 * stable release and the command that retries it.
 * @param {string} version
 */
async function publishGitHubRelease(version) {
  const tag = `v${version}`;
  const token = ghToken();
  const url = await publishRelease({
    version,
    changelog: git("show", `${tag}:${CHANGELOG}`),
    repository: githubMirror().repository,
    read: githubReader({ token, log: console.log }),
    write: githubWriter({ token }),
  });
  console.log(`Published the GitHub Release for ${tag}: ${url}`);
}

/** A ref as people name it: main, dev or v2.0.0. */
const refName = (/** @type {string} */ ref) =>
  ref.replace(/^refs\/(?:heads|tags)\//, "");
/** Names joined as a sentence says them: "a, b and c". */
const listed = (/** @type {string[]} */ names) =>
  names.length < 2
    ? names.join("")
    : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;

/**
 * Pushes `refs` of the checkout at `dir` to every mirror (mirrorTargets),
 * then reads each mirror back. Resolves a line for each mirror that does not
 * hold every ref exactly as `dir` does, with Git's words on why its push or
 * read failed, if one did; none once every mirror matches.
 * @param {import("./land-lock.mjs").Git} gitAt runs Git in `dir`
 * @param {string} dir
 * @param {string[]} refs whole ref names, such as refs/heads/dev
 */
export function pushMirrors(gitAt, dir, refs) {
  const local = new Map(
    refs.map((ref) => [
      ref,
      gitAt(["rev-parse", "--verify", "--quiet", ref]).stdout.trim(),
    ]),
  );
  /**
   * What Git said of a failed run: all of its own lines, the cause first and
   * each ref turned down, and no more than 8 of the server's.
   */
  const said = (/** @type {{ stdout: string, stderr: string }} */ run) => {
    let server = 0;
    return `${run.stderr}\n${run.stdout}`
      .split("\n")
      .filter((line) => line.trim())
      .filter((line) => !line.startsWith("remote:") || ++server <= 8)
      .map((line) => `    ${line.trimEnd()}`);
  };
  const problems = [];
  for (const target of mirrorTargets(gitAt, dir)) {
    const pushed = gitAt(["push", "--quiet", target.url, ...refs]);
    const read = gitAt(["ls-remote", target.url, ...refs]);
    const why =
      pushed.status !== 0 ? said(pushed) : read.status !== 0 ? said(read) : [];
    const held = new Map(
      read.stdout
        .split("\n")
        .filter(Boolean)
        .map((line) => line.split("\t").reverse()),
    );
    const differ = refs.filter((ref) => held.get(ref) !== local.get(ref));
    if (read.status !== 0)
      problems.push(
        `  ${target.name} (${target.url}) could not be read`,
        ...why,
      );
    else if (differ.length)
      problems.push(
        `  ${target.name} (${target.url}) lacks ${listed(differ.map(refName))} as this checkout has ${differ.length === 1 ? "it" : "them"}`,
        ...why,
      );
  }
  return problems;
}

/**
 * Finishes a tagged release: pushes its tag with dev, and for a stable
 * release main, to every mirror, checks that each holds them, then publishes
 * a stable release's GitHub Release. Each step can run again, so a release
 * stopped after tagging is finished by running this again.
 * @param {string} version
 */
async function publish(version) {
  const tag = `v${version}`;
  const stable = !version.includes("-");
  const finish = `node scripts/release.mjs publish ${version}`;
  checkRemote();
  const refs = [
    ...(stable ? ["refs/heads/main"] : []),
    "refs/heads/dev",
    `refs/tags/${tag}`,
  ];
  const names = listed(refs.map(refName));
  console.log(`Pushing ${names} to every mirror.`);
  const problems = pushMirrors(gitIn(root), root, refs);
  if (problems.length)
    throw new Error(
      [
        `Tagged ${version}, but some mirrors did not accept it:`,
        ...problems,
        `Once they can be reached, finish the release with: ${finish}`,
      ].join("\n"),
    );
  console.log(`Every mirror has ${names} as this checkout has them.`);
  if (stable)
    await publishGitHubRelease(version).catch((error) => {
      throw new Error(
        [
          `${version} is released, but its GitHub Release was not published: ${error instanceof Error ? error.message : error}`,
          `Publish it with: ${finish}`,
        ].join("\n"),
      );
    });
  console.log(`Released ${version}.`);
}

/**
 * Runs the release check (release-check.mjs) on this checkout, its report
 * shown as it goes, without holding up the landing lock's renewal.
 */
async function releaseCheck() {
  console.log("Running the release check, which takes a few minutes.");
  const code = await new Promise((resolve) =>
    spawn(process.execPath, [path.join("scripts", "release-check.mjs")], {
      cwd: root,
      stdio: "inherit",
    })
      .on("error", () => resolve(1))
      .on("close", resolve),
  );
  if (code !== 0)
    throw new Error(
      "The release check failed, so nothing was released: fix what its table above names on dev, then release again.",
    );
  console.log("The release check passed.");
}

/** Hashes the staged blobs, which are exactly what the mirrors archive. */
function manifestFor(version) {
  const rows = execFileSync("git", ["ls-files", "-s", "-z"], { cwd: root })
    .toString("utf8")
    .split("\0")
    .filter(Boolean)
    .map((row) => {
      const [meta, name] = row.split("\t");
      const [mode, blob] = meta.split(" ");
      return { mode, blob, name };
    })
    .filter((row) => !row.name.startsWith("release/manifest."));
  const link = rows.find((row) => row.mode === "120000");
  if (link) throw new Error(`Releases cannot hold links: ${link.name}`);
  const output = execFileSync("git", ["cat-file", "--batch"], {
    cwd: root,
    input: rows.map((row) => row.blob).join("\n") + "\n",
    maxBuffer: 1 << 30,
  });
  const files = {};
  let offset = 0;
  for (const row of rows) {
    const end = output.indexOf(10, offset);
    const size = Number(output.toString("utf8", offset, end).split(" ")[2]);
    const content = output.subarray(end + 1, end + 1 + size);
    files[row.name] = crypto.createHash("sha256").update(content).digest("hex");
    offset = end + 1 + size + 1;
  }
  return {
    format: 1,
    version,
    files,
    executables: rows
      .filter((row) => row.mode === "100755")
      .map((row) => row.name),
  };
}

/** Today's date where the release is made, as Keep a Changelog writes it. */
function today() {
  const now = new Date();
  return [now.getFullYear(), now.getMonth() + 1, now.getDate()]
    .map((part) => String(part).padStart(2, "0"))
    .join("-");
}

/** Where a changelog entry's version heading links: its changes on GitHub. */
function compareLink(version, previous) {
  const base = githubMirror().url;
  return previous
    ? `${base}/compare/v${previous}...v${version}`
    : `${base}/releases/tag/v${version}`;
}

function setVersion(version) {
  for (const file of ["app/package.json", "app/package-lock.json"]) {
    const target = path.join(root, file);
    const data = JSON.parse(fs.readFileSync(target, "utf8"));
    data.version = version;
    if (data.packages?.[""]) data.packages[""].version = version;
    fs.writeFileSync(target, `${JSON.stringify(data, null, 2)}\n`);
  }
}

/** Thrown, for exit code devMoved, when dev moved past the approved --head. */
export class DevMoved extends Error {}

/**
 * Runs `task` holding the landing lock, first refusing with DevMoved when
 * `head` is given and dev moved past that commit, so a landing that took the
 * lock ahead of the release is never shipped unapproved. `task` gets the
 * approved commit, which the release checks again before it ships.
 * @template T
 * @param {import("./land-lock.mjs").Git} gitAt
 * @param {string} worktree
 * @param {string | undefined} head
 * @param {(approved: string | undefined) => Promise<T>} task
 * @param {{ log?: (line: string) => void }} [options]
 */
export function lockedRelease(gitAt, worktree, head, task, options) {
  return withLock(
    gitAt,
    { branch: "release", worktree },
    () => task(head === undefined ? undefined : requireHead(gitAt, head)),
    options,
  );
}

function requireHead(
  /** @type {import("./land-lock.mjs").Git} */ gitAt,
  /** @type {string} */ head,
) {
  const commit = (/** @type {string} */ name) => {
    const result = gitAt([
      "rev-parse",
      "--verify",
      "--quiet",
      `${name}^{commit}`,
    ]);
    return result.status === 0 ? result.stdout.trim() : null;
  };
  // A name such as dev would always match, and a short hash can be ambiguous;
  // only a whole hash that resolves to itself pins what was approved.
  const approved = head.toLowerCase();
  if (!/^(?:[0-9a-f]{40}|[0-9a-f]{64})$/.test(approved))
    throw new Error(`--head needs dev's whole commit hash, not "${head}".`);
  if (commit(approved) !== approved)
    throw new Error(`--head ${head} is not a commit here.`);
  const dev = commit("refs/heads/dev");
  if (dev === approved) return approved;
  const behind =
    dev !== null &&
    gitAt(["merge-base", "--is-ancestor", approved, dev]).status === 0;
  if (!behind)
    throw new Error(
      `--head ${approved.slice(0, 8)} is not on dev; nothing was released.`,
    );
  throw new DevMoved(
    `dev moved to ${dev.slice(0, 8)} since ${approved.slice(0, 8)} was approved; nothing was released.`,
  );
}

/**
 * The phase line that opens a release: the commits since the last stable
 * release `head` contains and the pending notes it ships, so whoever runs it
 * sees what ships now, not what was pending when the user said yes. On
 * 2026-12-02 a yes to ship one fix came six hours later and shipped three.
 * @param {import("./land-lock.mjs").Git} gitAt
 * @param {string} version
 * @param {string} head
 * @param {import("./changelog.mjs").Section[]} notes
 */
export function shipping(gitAt, version, head, notes) {
  const run = (/** @type {string[]} */ args) => {
    const result = gitAt(args);
    if (result.status !== 0)
      throw new Error(result.stderr.trim() || `git ${args[0]} failed.`);
    return result.stdout.trim();
  };
  const previous = run(["tag", "--list", "v*", "--merged", head])
    .split("\n")
    .map((tag) => tag.slice(1))
    .filter((tag) => isVersion(tag) && !tag.includes("-"))
    .sort(compare)
    .at(-1);
  const at = head.slice(0, 8);
  const count = Number(
    run(["rev-list", "--count", previous ? `v${previous}..${head}` : head]),
  );
  const commits = `${count} commit${count === 1 ? "" : "s"}`;
  const since = previous
    ? `${commits} since v${previous} (v${previous}..${at})`
    : `${commits}, the first release`;
  return notes.length
    ? `Releasing ${version} from dev at ${at}, ${since}, with these notes:\n${formatSections(notes).trimEnd()}`
    : `Releasing ${version} from dev at ${at}, ${since}, with no notes.`;
}

async function release(version, push, approved) {
  if (!isVersion(version))
    throw new Error(
      `Give a version such as 2.0.0 or 2.1.0-beta.1, not "${version}".`,
    );
  if (git("branch", "--show-current") !== "dev")
    throw new Error("Release from the dev branch.");
  if (git("status", "--porcelain"))
    throw new Error("Commit or stash your changes first.");
  const released = git("tag", "--list", "v*")
    .split("\n")
    .map((tag) => tag.slice(1))
    .filter(isVersion);
  const newer = released.filter((tag) => compare(tag, version) >= 0);
  if (newer.length)
    throw new Error(
      `Version ${version} must be newer than ${newer.join(", ")}.`,
    );
  const stable = !version.includes("-");
  const notes = parseNotes(fs.readFileSync(path.join(root, NOTES), "utf8"));
  if (stable && !notes.length)
    throw new Error(
      `Write what changed for users in ${NOTES} first; see docs/development.md#release-notes.`,
    );
  const key = signingKey();
  if (push) checkRemote();

  // main moves to exactly the commit the release check and CI passed.
  const checked = git("rev-parse", "HEAD");
  console.log(shipping(gitIn(root), version, checked, notes));
  await releaseCheck();
  // The lock can be taken over while the check runs longer than it lasts.
  const head = git("rev-parse", "HEAD");
  if (head !== checked || (approved && head !== approved))
    throw new DevMoved(
      `dev moved to ${head.slice(0, 8)} during the release check; nothing was released.`,
    );
  if (stable) await requireCI(checked, push);
  const tag = `v${version}`;
  const touched = [
    "app/package.json",
    "app/package-lock.json",
    CHANGELOG,
    NOTES,
    "release/manifest.json",
    "release/manifest.sig",
  ];
  if (stable) {
    const exists =
      spawnSync(
        "git",
        ["rev-parse", "--verify", "--quiet", "refs/heads/main"],
        { cwd: root },
      ).status === 0;
    git("switch", ...(exists ? ["main"] : ["-c", "main"]));
  }
  try {
    if (stable) git("merge", "--ff-only", checked);
    setVersion(version);
    git("add", "app/package.json", "app/package-lock.json");
    if (stable) {
      const changelog = path.join(root, CHANGELOG);
      const previous = released
        .filter((tag) => !tag.includes("-"))
        .sort(compare)
        .at(-1);
      fs.writeFileSync(
        changelog,
        addRelease(
          fs.existsSync(changelog) ? fs.readFileSync(changelog, "utf8") : "",
          {
            version,
            date: today(),
            sections: notes,
            link: compareLink(version, previous),
          },
        ),
      );
      fs.writeFileSync(path.join(root, NOTES), notesTemplate);
      git("add", CHANGELOG, NOTES);
    }
    const manifest = Buffer.from(
      `${JSON.stringify(manifestFor(version), null, 2)}\n`,
    );
    fs.writeFileSync(path.join(root, "release/manifest.json"), manifest);
    fs.writeFileSync(
      path.join(root, "release/manifest.sig"),
      `${crypto.sign(null, manifest, key).toString("base64")}\n`,
    );
    git("add", "release/manifest.json", "release/manifest.sig");
    git(
      "commit",
      "-m",
      [
        `chore(release): ${version}`,
        "",
        `- Set the version to ${version}`,
        ...(stable ? [`- File the release notes in ${CHANGELOG}`] : []),
        "- Sign the release manifest",
      ].join("\n"),
    );
    // Verbatim keeps the notes' "###" headings, which Git strips as comments.
    git(
      "tag",
      "-a",
      tag,
      "--cleanup=verbatim",
      "-m",
      [`DazedTL ${version}`, ...(notes.length ? [formatSections(notes)] : [])]
        .join("\n\n")
        .trimEnd(),
    );
  } catch (error) {
    spawnSync("git", ["restore", "--staged", "--worktree", "--", ...touched], {
      cwd: root,
    });
    for (const file of touched)
      if (!git("ls-files", file))
        fs.rmSync(path.join(root, file), { force: true });
    git("switch", "dev");
    throw error;
  }

  if (stable) git("switch", "dev");
  // Prove that an install accepts the tag exactly as a mirror will serve it.
  const archive = execFileSync(
    "git",
    [
      "-c",
      "core.autocrlf=false",
      "-c",
      "core.eol=lf",
      "archive",
      "--format=tar.gz",
      `--prefix=DazedTL-${version}/`,
      tag,
    ],
    { cwd: root, maxBuffer: 1 << 30 },
  );
  verifyArchive(archive, version, trustedKeys(root));
  // dev carries the release commit too, so every mirror's dev has it.
  if (stable) git("merge", "--ff-only", "main");
  console.log(
    `Tagged ${tag} at ${git("rev-parse", "HEAD").slice(0, 8)} on ${stable ? "main and dev" : "dev"}; an install accepts its archive.`,
  );
  if (push) await publish(version);
  else
    console.log(
      `Tagged ${version} locally. Publish it with: node scripts/release.mjs publish ${version}`,
    );
}

if (import.meta.main)
  try {
    const args = process.argv.slice(2);
    const [command] = args;
    if (command === "key") createKey();
    else if (command === "publish") {
      const version = args[1] ?? "";
      if (!isVersion(version))
        throw new Error(
          `Give the version to finish publishing, such as 2.0.0, not "${version}".`,
        );
      if (!git("tag", "--list", `v${version}`))
        throw new Error(
          `There is no tag v${version} here; release it with: node scripts/release.mjs ${version}`,
        );
      // No landing pushes dev meanwhile.
      const finish = () => publish(version);
      await lockedRelease(gitIn(root), root, undefined, finish, {
        log: console.log,
      });
    }
    // Landings wait until the release has moved dev and main.
    else {
      const at = args.indexOf("--head");
      await lockedRelease(
        gitIn(root),
        root,
        at < 0 ? undefined : (args[at + 1] ?? ""),
        (approved) =>
          release(command ?? "", !args.includes("--local"), approved),
        { log: console.log },
      );
    }
  } catch (error) {
    console.error(error instanceof Error ? error.message : error);
    process.exitCode = error instanceof DevMoved ? devMoved : 1;
  }
