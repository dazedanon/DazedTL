// A stand-in Git for a scenario app, slow to start a repository: `git init`
// makes .git, waits, then goes on, so the folder is there without its HEAD
// for that long, as it is for a moment on a slow disk or under a virus
// scanner. DazedTL starts a game's repository in the background as it opens
// the game, to record its original files, so this holds open the moment in
// which requests and operations meet a repository still being made. Every
// other Git command runs as it is.
import fs from "node:fs";
import path from "node:path";
import { execFileSync } from "node:child_process";

/**
 * Writes the stand-in into `folder` and returns the folder, which goes ahead
 * of the app's PATH (startApp's `ahead`). `seconds` is how long `git init`
 * waits. It is a shell script, so Windows, whose Git is an .exe, has none.
 * @param {string} folder
 * @param {number} seconds
 */
export function slowGit(folder, seconds) {
  if (process.platform === "win32")
    throw new Error("A slow git init needs a shell, so not Windows.");
  if (!(seconds > 0))
    throw new Error("Give --slow-git-init its wait in seconds, such as 0.5.");
  const git = execFileSync("sh", ["-c", "command -v git"], {
    encoding: "utf8",
  }).trim();
  fs.mkdirSync(folder, { recursive: true });
  fs.writeFileSync(
    path.join(folder, "git"),
    `#!/bin/sh
# Written by scripts/testkit/slow-git.mjs.
folder=.
option=
for word; do
  if [ -n "$option" ]; then
    [ "$option" = -C ] && folder=$word
    option=
    continue
  fi
  case $word in
    -C | -c) option=$word ;;
    -*) ;;
    init)
      mkdir -p "$folder/.git" && sleep ${seconds}
      break
      ;;
    *) break ;;
  esac
done
exec '${git.replaceAll("'", `'\\''`)}' "$@"
`,
    { mode: 0o755 },
  );
  return folder;
}
