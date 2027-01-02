"""Players' GameUpdate asks GitGud for the newest patch the way GitGud's
admin asks apps to: since 2026-11-02 its Cloudflare rule answers a request
without one of the headers it looks for, such as X-Gitlab-Token, with a
challenge page (HTTP 403), which broke every GitGud game's GameUpdate. When
the forge's API or archive download fails anyway, GameUpdate reads the branch
from Git's ref advertisement and fetches it with Git's own protocol."""

import ast
import base64
import hashlib
import io
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from gameupdate.gameupdate import enigma
from gameupdate.gameupdate.enigma.__main__ import unpack_game

from tests import enigma_packing

ROOT = Path(__file__).resolve().parents[1]
GAMEUPDATE = ROOT / "backend/dazedtl/engine/gameupdate"
SHA = "c" * 40
CONFIG = "forge=gitlab\nhost=gitgud.io\nusername=Owner\nrepo=Game\nbranch=main\n"
GIT = shutil.which("git")

# A stand-in curl that answers as curl does (-f fails on an HTTP error, -w
# prints the status, 000 when nothing answered) with what each environment
# variable sets: API (GitGud's challenge without the header by default),
# ARCHIVE ("ok", a status, "corrupt" or "lfs") and REFS (a status, or a file holding
# the ref advertisement); "offline" for any of them answers nothing.
CURL = """
import json, os, sys, zipfile
args = sys.argv[1:]
url = next(arg for arg in args if arg.startswith("https://"))
headers = [args[i + 1] for i, arg in enumerate(args) if arg == "-H"]
fail = any(arg[:1] == "-" and arg[1:2] != "-" and "f" in arg for arg in args)
out = args[args.index("-o") + 1] if "-o" in args else None
status = "-w" in args

def answer(code, body=b""):
    if code == "offline":
        sys.stderr.write("curl: (7) Failed to connect\\n")
        print("000" if status else "", end="")
        sys.exit(7)
    code = int(code)
    if code >= 400 and fail:
        sys.stderr.write(f"curl: (22) The requested URL returned error: {code}\\n")
        sys.exit(22)
    if out:
        with open(out, "wb") as file:
            file.write(body)
    else:
        sys.stdout.buffer.write(body)
    print(code if status else "", end="")
    sys.exit(0)

if "/info/refs" in url:
    refs = os.environ.get("REFS", "403")
    if os.path.isfile(refs):
        answer(200, open(refs, "rb").read())
    answer(refs)
if "/repository/branches/" in url:
    named = any(header.lower().startswith("x-gitlab-token:") for header in headers)
    answer(os.environ.get("API", "200" if named else "403"), json.dumps({"commit": {"id": "SHA"}}).encode())
if "/repository/archive.zip" in url:
    archive = os.environ.get("ARCHIVE", "ok")
    if archive == "corrupt":
        answer(200, b"PK not really a ZIP")
    if archive not in ("ok", "lfs"):
        answer(archive)
    with zipfile.ZipFile(out, "w") as zipped:
        zipped.writestr("Game-SHA/www/data/Map001.json", '{"translated": true}')
        if archive == "lfs":
            # As GitHub's zipballs carry a file kept in Git LFS.
            zipped.writestr("Game-SHA/img/Title.png", LFS_POINTER)
    answer(200, open(out, "rb").read())
answer(404)
""".replace("SHA", SHA).replace(
    "LFS_POINTER",
    repr(
        "version https://git-lfs.github.com/spec/v1\noid sha256:"
        + "0" * 64
        + "\nsize 9\n"
    ),
)

POSIX_TOOLS = sys.platform != "win32" and all(
    shutil.which(tool) for tool in ("bash", "git", "jq", "unzip")
)
# Windows ships Windows PowerShell; PowerShell 7 goes first where installed.
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
# What GameUpdate.bat runs.
WINDOWS_POWERSHELL = shutil.which("powershell")
# Both, for what differs between them, such as file access.
SHELLS = sorted({POWERSHELL, WINDOWS_POWERSHELL or POWERSHELL})
PACKAGE_MANAGERS = {"apt-get", "dnf", "pacman", "zypper", "pkg", "steamos-readonly"}


def git_env(home: Path, **config: str) -> dict[str, str]:
    """An environment whose Git reads only *config*, never the user's."""
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": str(home / "gitconfig"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_COUNT": str(len(config)),
    }
    for index, (key, value) in enumerate(config.items()):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    return env


def advertisement(refs):
    """A Git smart HTTP ref advertisement of *refs*, (sha, ref) pairs."""

    def pkt(line):
        return f"{len(line.encode()) + 4:04x}".encode() + line.encode()

    lines = [
        pkt(f"{sha} {ref}" + ("" if index else "\0multi_ack side-band-64k") + "\n")
        for index, (sha, ref) in enumerate(refs)
    ]
    return pkt("# service=git-upload-pack\n") + b"0000" + b"".join(lines) + b"0000"


def shell_env(shell: str, env) -> dict[str, str]:
    """*env* for *shell*: PowerShell 7's module path, as CI's steps set it,
    hides Windows PowerShell's own modules."""
    if shell == POWERSHELL:
        return dict(env)
    return {key: value for key, value in env.items() if key.upper() != "PSMODULEPATH"}


def fresh_namespaces() -> bool:
    """Whether this user can start processes in a fresh process namespace."""
    return (
        shutil.which("unshare") is not None
        and subprocess.run(
            ["unshare", "-rpf", "--mount-proc", "true"],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


def long_paths_enabled() -> bool:
    """Whether Windows lets programs that ask for them use long paths."""
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem"
        ) as key:
            return winreg.QueryValueEx(key, "LongPathsEnabled")[0] == 1
    except OSError:
        return False


def snapshot(folder: Path) -> dict[str, bytes | None]:
    """Every file's bytes and every folder (None) under *folder*, a game, but
    for the lock patch.sh leaves for the next run."""
    return {
        path.relative_to(folder).as_posix(): None
        if path.is_dir()
        else path.read_bytes()
        for path in folder.rglob("*")
        if path.relative_to(folder).as_posix() != "gameupdate/gameupdate.lock"
    }


class GameUpdateRequestTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "gitconfig").write_text("", encoding="utf-8")
        self.bin = self.root / "bin"
        self.bin.mkdir()

    def game(self, name="game"):
        game = self.root / name
        shutil.copytree(GAMEUPDATE / "gameupdate", game / "gameupdate")
        (game / "gameupdate/patch-config.txt").write_text(CONFIG, encoding="utf-8")
        return game

    def patch_repository(self, lfs=False, files=None):
        """A bare repository standing in for the patch repository on the
        forge, whose newest commit holds a translated map and DazedTL's
        export-ignored settings, *files* (path: text), and with *lfs* an
        image kept in Git LFS; returns the Git settings that send GitGud's
        address to it, and that commit."""
        work = self.root / "work"
        env = git_env(self.root)

        def run(*args, cwd=work):
            return subprocess.run(
                ["git", *args],
                cwd=cwd,
                env=env,
                check=True,
                capture_output=True,
                encoding="utf-8",
            ).stdout.strip()

        (work / "www/data").mkdir(parents=True)
        (work / "www/data/Map001.json").write_text(
            '{"translated": true}\n', encoding="utf-8"
        )
        (work / ".dazedtl").mkdir()
        (work / ".dazedtl/settings.json").write_text("{}", encoding="utf-8")
        (work / ".gitattributes").write_text(
            "/.dazedtl export-ignore\n", encoding="utf-8"
        )
        for name, text in (files or {}).items():
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text(text, encoding="utf-8")
        if lfs:
            (work / "img").mkdir()
            (work / "img/Title.png").write_text(
                "version https://git-lfs.github.com/spec/v1\noid sha256:"
                + "0" * 64
                + "\nsize 9\n",
                encoding="utf-8",
            )
            (work / "img/.gitattributes").write_text(
                "*.png filter=lfs diff=lfs merge=lfs -text\n", encoding="utf-8"
            )
        run("-c", "init.defaultBranch=main", "init", "-q")
        run("add", "-A")
        run("-c", "user.name=T", "-c", "user.email=t@t", "commit", "-qm", "patch")
        run(
            "clone",
            "-q",
            "--bare",
            str(work),
            str(self.root / "Game.git"),
            cwd=self.root,
        )
        url = (self.root / "Game.git").as_uri()
        return {f"url.{url}.insteadOf": "https://gitgud.io/Owner/Game.git"}, run(
            "rev-parse", "HEAD"
        )

    def stand_in_curl(self):
        (self.bin / "curl.py").write_text(CURL, encoding="utf-8")
        self.command("curl", f'exec "{sys.executable}" "{self.bin / "curl.py"}" "$@"\n')

    def without_git(self):
        """A PATH with every command but Git and the package managers."""
        return self.path_without({"git"} | PACKAGE_MANAGERS)

    def path_without(self, names):
        """A PATH with every command but *names*."""
        tools = self.root / "tools"
        tools.mkdir()
        for folder in os.environ["PATH"].split(os.pathsep):
            if not os.path.isdir(folder):
                continue
            for name in os.listdir(folder):
                if name not in names and not (tools / name).exists(
                    follow_symlinks=False
                ):
                    (tools / name).symlink_to(Path(folder) / name)
        return f"{self.bin}{os.pathsep}{tools}"

    def command(self, name, script="exit 0\n"):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + script, encoding="utf-8")
        path.chmod(0o755)

    def patch_sh(self, game, env, path=None):
        return subprocess.run(
            ["bash", "gameupdate/patch.sh"],
            cwd=game,
            env={
                **env,
                "PATH": path or f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                "GAMEUPDATE_DL_ATTEMPTS": "1",
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=120,
        )

    def assert_applied(self, game, output, sha):
        state = game / "gameupdate/previous_patch_sha.txt"
        self.assertTrue(state.is_file(), output)
        self.assertEqual(state.read_text(encoding="utf-8").strip(), sha)
        self.assertEqual(
            json.loads((game / "www/data/Map001.json").read_text(encoding="utf-8")),
            {"translated": True},
        )

    def check_packed_copy(self, run, sha):
        """A player's copy packed in its exe shows the patch *sha* that
        *run*, a whole GameUpdate run on a game, applies, and so does the
        game's next version, packed as well, put over it."""
        game = self.game()
        exe, kept = game / "Game.exe", game / "Game.exe.packed.bak"
        script, save = game / "www/js/plugins.js", game / "www/save/global.rpgsave"
        save.parent.mkdir(parents=True)
        save.write_bytes(b"the player's")
        for version in (b"first", b"second", b"stopped while swapping the exe"):
            packed = enigma_packing.packed(
                {
                    "www/data/Map001.json": b'{"translated": false}',
                    "www/js/plugins.js": version,
                    "www/save/global.rpgsave": b"the developer's",
                }
            )
            exe.write_bytes(packed)
            if version.startswith(b"stopped"):
                exe.replace(kept)
                staged = game / "gameupdate/unpacking/Game.exe"
                staged.parent.mkdir()
                staged.write_bytes(enigma_packing.program())
            output = run(game)
            self.assert_applied(game, output, sha)
            self.assertFalse(enigma.is_packed(exe), output)
            self.assertEqual(kept.read_bytes(), packed)
            self.assertEqual(script.read_bytes(), version)
            self.assertEqual(save.read_bytes(), b"the player's")
            self.assertFalse((game / "gameupdate/unpacking").exists())
        # An exe the player renamed is no stopped run: the old version's files
        # were put back over the game's.
        exe.replace(game / "Play.exe")
        before = snapshot(game)
        output = run(game)
        self.assertEqual(snapshot(game), before, output)

    @unittest.skipUnless(
        POSIX_TOOLS,
        "patch.sh runs where bash, git, jq and unzip do; Windows players run patch.ps1",
    )
    def test_patch_sh_unpacks_a_packed_copy_so_the_patch_shows(self):
        # A packed exe reads its own files and ignores a patch's beside it,
        # so players installed the patch and the game stayed in Japanese.
        self.stand_in_curl()

        def run(game):
            result = self.patch_sh(game, os.environ)
            return result.stdout + result.stderr

        self.check_packed_copy(run, SHA)

    @unittest.skipUnless(
        POSIX_TOOLS and sys.platform.startswith("linux"),
        "patch.sh runs UberWolfCli under wine on Linux only",
    )
    def test_patch_sh_unpacks_a_packed_wolf_game_under_wine(self):
        # UberWolfCli read a Unix path as a switch and unpacked nothing, so a
        # Linux player's packed WOLF game never showed the patch.
        self.stand_in_curl()
        game = self.game()
        for name in ("Game.exe", "Data.wolf", "gameupdate/UberWolfCli.exe"):
            (game / name).write_bytes(b"x")
        self.command(
            "winepath",
            '[ "$1" = -w ] && printf "Z:%s\\n" "$2" | tr / "\\\\\\\\"\n',
        )
        self.command(
            "wine",
            'eval "target=\\${$#}"\n'
            'case "$target" in Z:*) ;; *) exit 106 ;; esac\n'
            'root=$(printf "%s" "${target#Z:}" | tr "\\\\\\\\" /)\n'
            'mkdir -p "$(dirname "$root")/Data/BasicData"\n'
            'touch "$(dirname "$root")/Data/BasicData/CommonEvent.dat"\n',
        )
        result = self.patch_sh(game, os.environ)
        output = result.stdout + result.stderr
        self.assertTrue((game / "Data/BasicData/CommonEvent.dat").is_file(), output)
        self.assertTrue((game / "Data.wolf.bak").is_file(), output)

    def test_a_packed_exe_that_hides_nothing_or_cant_be_read_stays(self):
        # Unpacking every packed exe would change games whose translation
        # already shows, and a failed one must still leave a game that runs.
        whole = enigma_packing.packed({"www/js/main.js": b"run", "nw.dll": b"x" * 9999})
        for raw, loose, done in (
            (whole, "www/js/other.js", True),
            (whole[:-2000], "www/js/main.js", False),
        ):
            with self.subTest(loose=loose):
                game = self.game(f"game-{done}")
                (game / "www/js").mkdir(parents=True)
                (game / loose).write_bytes(b"loose")
                (game / "Game.exe").write_bytes(raw)
                before = snapshot(game)
                with redirect_stdout(io.StringIO()) as said:
                    self.assertEqual(unpack_game(game), done)
                self.assertEqual(
                    "couldn't unpack Game.exe" in said.getvalue(), not done
                )
                self.assertEqual(snapshot(game), before)
        # A run that ended while swapping the exe left the game without one.
        game = self.game("game-stopped")
        (game / "www/js").mkdir(parents=True)
        (game / "www/js/main.js").write_bytes(b"patched")
        (game / "Game.exe.packed.bak").write_bytes(whole)
        (game / "gameupdate/unpacking").mkdir()
        (game / "gameupdate/unpacking/Game.exe").write_bytes(enigma_packing.program())
        with redirect_stdout(io.StringIO()):
            self.assertTrue(unpack_game(game))
        self.assertTrue((game / "Game.exe").is_file())
        self.assertFalse(enigma.is_packed(game / "Game.exe"))
        # Without a config GameUpdate can't apply the patch again over a new
        # version's files, and a player was left in Japanese, told nothing.
        game = self.game("game-again")
        (game / "gameupdate/patch-config.txt").unlink()
        (game / "www/js").mkdir(parents=True)
        for version in (1, 2):
            (game / "www/js/main.js").write_bytes(b"patched")
            (game / "Game.exe").write_bytes(whole)
            with redirect_stdout(io.StringIO()) as said:
                self.assertTrue(unpack_game(game))
            self.assertEqual("Extract its patch" in said.getvalue(), version == 2)
        # Linux players run it with their own Python, often years old.
        for path in (GAMEUPDATE / "gameupdate/enigma").glob("*.py"):
            ast.parse(path.read_text(encoding="utf-8"), feature_version=(3, 9))

    @unittest.skipUnless(
        POSIX_TOOLS,
        "patch.sh runs where bash, git, jq and unzip do; Windows players run patch.ps1",
    )
    def test_patch_sh_reaches_gitgud_and_applies_its_newest_patch(self):
        game = self.game()
        self.stand_in_curl()
        result = self.patch_sh(game, os.environ)
        self.assert_applied(game, result.stdout + result.stderr, SHA)

    @unittest.skipUnless(
        POSIX_TOOLS,
        "patch.sh runs where bash, git, jq and unzip do; Windows players run patch.ps1",
    )
    def test_patch_sh_fetches_the_patch_with_git_when_the_forge_refuses_it(self):
        self.stand_in_curl()
        config, head = self.patch_repository()
        env = git_env(self.root, **config)
        # The API refused, or only the archive download, or an archive that
        # does not unpack.
        for name, refused in (
            ("api", {"API": "403"}),
            ("archive", {"ARCHIVE": "403"}),
            ("corrupt", {"ARCHIVE": "corrupt"}),
        ):
            with self.subTest(name):
                game = self.game(name=name)
                result = self.patch_sh(game, {**env, **refused})
                self.assert_applied(game, result.stdout + result.stderr, head)
                # The files a forge's archive carries, not the repository's own.
                self.assertFalse((game / ".dazedtl").exists())
                self.assertFalse((game / ".git").exists())

    @unittest.skipUnless(
        POSIX_TOOLS,
        "patch.sh runs where bash, git, jq and unzip do; Windows players run patch.ps1",
    )
    def test_patch_sh_tells_players_without_git_how_to_install_it(self):
        self.stand_in_curl()
        path = self.without_git()
        newer = self.root / "refs"
        newer.write_bytes(advertisement([("b" * 40, "refs/heads/main")]))
        # SteamOS's read-only system needs more than pacman; and a newer
        # version read from the ref advertisement still needs Git to fetch.
        for name, manager, install, answers in (
            ("dnf", "dnf", "sudo dnf install git", {"API": "403"}),
            (
                "steamos",
                "steamos-readonly",
                "sudo steamos-readonly disable",
                {"API": "403"},
            ),
            (
                "advertised",
                "dnf",
                "sudo dnf install git",
                {"API": "403", "REFS": str(newer)},
            ),
        ):
            with self.subTest(name):
                game = self.game(name=name)
                self.command(manager)
                result = self.patch_sh(game, {**os.environ, **answers}, path=path)
                (self.bin / manager).unlink()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(install, result.stdout)
                self.assertFalse((game / "gameupdate/previous_patch_sha.txt").exists())

    @unittest.skipUnless(
        POSIX_TOOLS,
        "patch.sh runs where bash, git, jq and unzip do; Windows players run patch.ps1",
    )
    def test_patch_sh_answers_from_the_ref_advertisement_without_git(self):
        # No Git and no package manager: anything that needed Git would say
        # how to install it instead.
        self.stand_in_curl()
        path = self.without_git()
        refs = self.root / "refs"
        refs.write_bytes(
            advertisement(
                [
                    ("a" * 40, "HEAD"),
                    ("a" * 40, "refs/heads/old"),
                    (SHA, "refs/heads/main"),
                ]
            )
        )
        cases = (
            ("current", {"API": "403", "REFS": str(refs)}, "Already up to date"),
            (
                "missing",
                {"API": "404", "REFS": "401"},
                "was not found or is not public",
            ),
            (
                "offline",
                {"API": "offline", "REFS": "offline"},
                "Could not reach gitgud.io",
            ),
            ("down", {"API": "502", "REFS": "502"}, "gitgud.io is having problems"),
        )
        for name, answers, said in cases:
            with self.subTest(name):
                game = self.game(name=name)
                (game / "gameupdate/previous_patch_sha.txt").write_text(
                    SHA + "\n", encoding="utf-8"
                )
                result = self.patch_sh(game, {**os.environ, **answers}, path=path)
                self.assertIn(said, result.stdout, result.stdout + result.stderr)
                self.assertNotIn("Install it with", result.stdout)
                # The script's own error tags stay out of what players read.
                self.assertNotIn("PATCH_ERR", result.stdout)
                self.assertEqual(name == "current", result.returncode == 0)

    @unittest.skipUnless(
        POSIX_TOOLS,
        "patch.sh runs where bash, git, jq and unzip do; Windows players run patch.ps1",
    )
    def test_patch_sh_refuses_a_patch_kept_in_git_lfs(self):
        # Git, and a forge's archive that leaves LFS out, bring only LFS's
        # pointer files, which break the game.
        self.stand_in_curl()
        config, _head = self.patch_repository(lfs=True)
        env = git_env(self.root, **config)
        for name, answers in (("git", {"API": "403"}), ("archive", {"ARCHIVE": "lfs"})):
            with self.subTest(name):
                game = self.game(name=name)
                result = self.patch_sh(game, {**env, **answers})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Git LFS", result.stdout)
                self.assertFalse((game / "img").exists())
                self.assertFalse((game / "www").exists())
                self.assertFalse((game / "gameupdate/previous_patch_sha.txt").exists())

    @unittest.skipUnless(
        POSIX_TOOLS,
        "patch.sh runs where bash, git, jq and unzip do; Windows players run patch.ps1",
    )
    def test_patch_sh_leaves_the_game_as_it_was_when_a_copy_fails(self):
        # The second file the patch writes into the game fails after part of
        # it: the first file used to stay, half patching the game.
        self.stand_in_curl()
        config, _head = self.patch_repository(files={"img/pictures/Title.png": "new"})
        env = {**git_env(self.root, **config), "API": "403"}
        mv = shutil.which("mv")
        for name, fail in (
            (
                "full disk",
                """echo "cp: error writing '$target': No space left on device" >&2\n""",
            ),
            ("closed terminal", "sleep 0.5\n"),
            # Again while the game is put back.
            ("ctrl+c twice", "kill -INT $PPID; sleep 0.2\n"),
            # The next run puts it back, before it asks for the patch.
            ("killed", "kill -KILL $PPID\n"),
        ):
            with self.subTest(name):
                game = self.game(name=name.replace(" ", "-"))
                (game / "www/data").mkdir(parents=True)
                (game / "www/data/Map001.json").write_text("{}", encoding="utf-8")
                (game / "gameupdate/previous_patch_sha.txt").write_text(
                    "a" * 40 + "\n", encoding="utf-8"
                )
                before = snapshot(game)
                writes = self.root / f"{game.name}-writes"
                self.command(
                    "cp",
                    "for target; do :; done\n"
                    f'case "$target" in "{game}"/*)\n'
                    f'    count=$(cat "{writes}" 2>/dev/null || echo 0)\n'
                    f'    echo $((count + 1)) > "{writes}"\n'
                    '    if [ "$count" -eq 1 ]; then\n'
                    '        : > "$target"\n'
                    f"        {fail}"
                    "        exit 1\n"
                    "    fi\n"
                    "esac\n"
                    f'exec "{shutil.which("cp")}" "$@"\n',
                )
                self.command(
                    "mv",
                    f'case "$*" in *"/gameupdate/undo/"*" {game}/"*) '
                    + (
                        "kill -INT $PPID; sleep 0.2;; "
                        if name == "ctrl+c twice"
                        else ";; "
                    )
                    + f'esac\nexec "{mv}" "$@"\n',
                )
                if name == "closed terminal":
                    output = self.patch_sh_in_a_terminal_closed_at(game, env, writes)
                else:
                    result = self.patch_sh(game, env)
                    output = result.stdout + result.stderr
                    self.assertNotEqual(result.returncode, 0)
                if name == "killed":
                    self.assertNotEqual(snapshot(game), before, output)
                    (self.bin / "cp").unlink()
                    result = self.patch_sh(
                        game, {**env, "REFS": "offline", "API": "offline"}
                    )
                    output = result.stdout + result.stderr
                if name != "closed terminal":
                    self.assertIn("left as it was", output)
                self.assertEqual(snapshot(game), before, output)

    @unittest.skipUnless(
        POSIX_TOOLS and shutil.which("flock"),
        "patch.sh locks with flock where it has it",
    )
    def test_patch_sh_lets_one_gameupdate_run_at_a_time(self):
        # A second run's undo of the first run's journal while that run
        # copied left the game half patched; so did a third run, once the
        # second locked a lock file an ending run had removed.
        import fcntl

        self.stand_in_curl()
        without_flock = self.path_without({"flock"})
        for name in ("held", "opened as a run ended", "held without flock"):
            with self.subTest(name):
                game = self.game(name=name.replace(" ", "-"))
                lock = game / "gameupdate/gameupdate.lock"
                path = None
                with open(lock, "ab") as other:
                    if name == "opened as a run ended":
                        (game / "gameupdate/previous_patch_sha.txt").write_text(
                            SHA, encoding="utf-8"
                        )
                        ended = self.patch_sh(game, os.environ)
                        self.assertIn("Already up to date", ended.stdout)
                    if name == "held without flock":
                        path = without_flock
                        # A process that reads as patch.sh's.
                        holder = subprocess.Popen(
                            [
                                sys.executable,
                                "-c",
                                "import time; time.sleep(60)",
                                "patch.sh",
                            ],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        self.addCleanup(holder.wait)
                        self.addCleanup(holder.kill)
                        (game / "gameupdate/gameupdate.pid").write_text(
                            f"{holder.pid}\n", encoding="utf-8"
                        )
                    undo = game / "gameupdate/undo"
                    undo.mkdir()
                    (undo / "journal.txt").write_text("added a.txt\n", encoding="utf-8")
                    (game / "a.txt").write_text("being copied", encoding="utf-8")
                    before = snapshot(game)
                    fcntl.flock(other, fcntl.LOCK_EX)
                    result = self.patch_sh(game, os.environ, path=path)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Another GameUpdate is already running", result.stdout)
                self.assertEqual(snapshot(game), before)

    @unittest.skipUnless(
        POSIX_TOOLS,
        "patch.sh runs where bash, git, jq and unzip do; Windows players run patch.ps1",
    )
    def test_patch_sh_takes_over_the_lock_a_killed_run_left_without_flock(self):
        self.stand_in_curl()
        path = self.path_without({"flock"})
        # A killed run's process number, which may since be another
        # program's.
        ended = subprocess.Popen(["true"])
        ended.wait()
        other = subprocess.Popen(
            ["sleep", "60"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        for name, holder in (("ended", ended.pid), ("reused", other.pid)):
            with self.subTest(name):
                game = self.game(name=name)
                (game / "gameupdate/previous_patch_sha.txt").write_text(
                    SHA, encoding="utf-8"
                )
                (game / "gameupdate/gameupdate.pid").write_text(
                    f"{holder}\n", encoding="utf-8"
                )
                result = self.patch_sh(game, os.environ, path=path)
                output = result.stdout + result.stderr
                self.assertIn("Already up to date", result.stdout, output)
                self.assertFalse((game / "gameupdate/gameupdate.pid").exists())

    @unittest.skipUnless(
        POSIX_TOOLS,
        "patch.sh runs where bash, git, jq and unzip do; Windows players run patch.ps1",
    )
    def test_patch_sh_keeps_the_mode_of_a_game_file_it_replaces(self):
        # A launcher the player made executable stopped starting after an
        # update whose patch keeps it as a plain file.
        self.stand_in_curl()
        config, _head = self.patch_repository(files={"Game.sh": "new"})
        game = self.game()
        (game / "Game.sh").write_text("old", encoding="utf-8")
        (game / "Game.sh").chmod(0o755)
        result = self.patch_sh(game, {**git_env(self.root, **config), "API": "403"})
        output = result.stdout + result.stderr
        self.assertEqual((game / "Game.sh").read_text(encoding="utf-8"), "new", output)
        self.assertEqual((game / "Game.sh").stat().st_mode & 0o777, 0o755)

    @unittest.skipUnless(
        POSIX_TOOLS,
        "patch.sh runs where bash, git, jq and unzip do; Windows players run patch.ps1",
    )
    def test_patch_sh_puts_back_its_own_game_whatever_folder_it_runs_from(self):
        # Run from gameupdate/, a stopped run's undo moved the game's files
        # there instead.
        self.stand_in_curl()
        game = self.game()
        (game / "Game.ini").write_text("original", encoding="utf-8")
        before = snapshot(game)
        undo = game / "gameupdate/undo"
        undo.mkdir()
        (game / "Game.ini").replace(undo / "0")
        (game / "Game.ini").write_text("patched", encoding="utf-8")
        (undo / "journal.txt").write_text("moved 0 Game.ini\n", encoding="utf-8")
        result = subprocess.run(
            ["bash", "patch.sh"],
            cwd=game / "gameupdate",
            env={
                **os.environ,
                "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                "API": "offline",
                "REFS": "offline",
                "GAMEUPDATE_DL_ATTEMPTS": "1",
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=120,
        )
        self.assertIn("left as it was", result.stdout, result.stdout + result.stderr)
        self.assertEqual(snapshot(game), before)

    @unittest.skipUnless(
        POSIX_TOOLS and fresh_namespaces(),
        "a fresh process namespace needs unshare and user namespaces",
    )
    def test_patch_sh_takes_over_a_lock_holding_its_own_process_number(self):
        # In a fresh process namespace each run is process 1, so a killed
        # run's gameupdate.pid named the new run itself.
        self.stand_in_curl()
        game = self.game()
        (game / "gameupdate/previous_patch_sha.txt").write_text(SHA, encoding="utf-8")
        (game / "gameupdate/gameupdate.pid").write_text("1\n", encoding="utf-8")
        result = subprocess.run(
            ["unshare", "-rpf", "--mount-proc", "bash", "gameupdate/patch.sh"],
            cwd=game,
            env={**os.environ, "PATH": self.path_without({"flock"})},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=120,
        )
        self.assertIn(
            "Already up to date", result.stdout, result.stdout + result.stderr
        )

    @unittest.skipUnless(
        POSIX_TOOLS,
        "patch.sh runs where bash, git, jq and unzip do; Windows players run patch.ps1",
    )
    def test_patch_sh_refuses_a_folder_where_the_game_has_a_file(self):
        # Its undo used to remove the game's file as a folder the patch added.
        self.stand_in_curl()
        config, _head = self.patch_repository(files={"img/pictures/Title.png": "new"})
        game = self.game()
        (game / "img").mkdir()
        (game / "img/pictures").write_text("the game's own", encoding="utf-8")
        before = snapshot(game)
        result = self.patch_sh(game, {**git_env(self.root, **config), "API": "403"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("a folder where the game has a file: img/pictures", result.stdout)
        self.assertEqual(snapshot(game), before, result.stdout + result.stderr)

    def patch_sh_in_a_terminal_closed_at(self, game, env, written):
        """Runs patch.sh in a terminal that closes once *written* says patch.sh
        failed to write its second game file; returns what it showed."""
        import pty
        import select

        pid, terminal = pty.fork()
        if pid == 0:
            os.chdir(game)
            os.execve(
                shutil.which("bash"),
                ["bash", "gameupdate/patch.sh"],
                {
                    **env,
                    "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                    "GAMEUPDATE_DL_ATTEMPTS": "1",
                },
            )
        output = b""
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not (
            written.exists() and written.read_text(encoding="utf-8").strip() == "2"
        ):
            if select.select([terminal], [], [], 0.05)[0]:
                output += os.read(terminal, 65536)
        os.close(terminal)
        os.waitpid(pid, 0)
        return output.decode(errors="replace")

    @unittest.skipUnless(
        POSIX_TOOLS,
        "patch.sh runs where bash, git, jq and unzip do; Windows players run patch.ps1",
    )
    def test_the_linux_launcher_removes_its_script_copy_when_closed(self):
        # A patch.sh that closes the terminal mid-run.
        game = self.game()
        shutil.copy(GAMEUPDATE / "GameUpdate_linux.sh", game)
        (game / "gameupdate/patch.sh").write_text(
            "kill -HUP $PPID\nsleep 0.2\n", encoding="utf-8"
        )
        subprocess.run(
            ["bash", str(game / "GameUpdate_linux.sh")],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=60,
        )
        self.assertFalse((game / "gameupdate/patch2.sh").exists())

    @unittest.skipUnless(
        POSIX_TOOLS,
        "patch.sh runs where bash, git, jq and unzip do; Windows players run patch.ps1",
    )
    def test_patch_sh_removes_its_temporary_files_when_stopped(self):
        # A Git stopped mid-fetch, as by a closed terminal.
        game = self.game()
        self.stand_in_curl()
        config, _head = self.patch_repository()
        self.command(
            "git",
            f'case " $* " in *" fetch "*) kill -TERM $PPID; sleep 0.2; exit 1;; esac\nexec "{GIT}" "$@"\n',
        )
        temporary = self.root / "tmp"
        temporary.mkdir()
        result = self.patch_sh(
            game,
            {**git_env(self.root, **config), "API": "403", "TMPDIR": str(temporary)},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(temporary.iterdir()), [], result.stdout + result.stderr)
        self.assertFalse((game / "repo.zip").exists())

    def test_patch_ps1_pins_the_mingit_dazedtl_installs(self):
        lock = (ROOT / "scripts/runtimes.lock").read_text(encoding="utf-8")
        sha, url = re.search(
            r"^([0-9a-f]{64})  (\S*/MinGit-\S+\.zip)$", lock, re.MULTILINE
        ).groups()
        script = (GAMEUPDATE / "gameupdate/patch.ps1").read_text(encoding="utf-8")
        self.assertIn(f"$MinGitUrl = '{url}'", script)
        self.assertIn(f"$MinGitSha256 = '{sha}'", script)


@unittest.skipUnless(
    sys.platform == "win32" and GIT,
    "patch.ps1 runs on Windows, with its cmd.exe",
)
class PatchPs1Tests(unittest.TestCase):
    """patch.ps1's own functions, read from the script so its main block does
    not run, with stand-ins for what reaches the network."""

    setUp = GameUpdateRequestTests.setUp
    game = GameUpdateRequestTests.game
    patch_repository = GameUpdateRequestTests.patch_repository
    assert_applied = GameUpdateRequestTests.assert_applied
    check_packed_copy = GameUpdateRequestTests.check_packed_copy

    def powershell(self, body, env=None, shell=POWERSHELL):
        script = (
            "$ErrorActionPreference = 'Stop'; "
            "$ast = [System.Management.Automation.Language.Parser]::ParseFile("
            f"'{GAMEUPDATE / 'gameupdate/patch.ps1'}', [ref]$null, [ref]$null); "
            "foreach ($function in $ast.EndBlock.Statements | Where-Object { "
            "$_ -is [System.Management.Automation.Language.FunctionDefinitionAst] }) { "
            ". ([scriptblock]::Create($function.Extent.Text)) }; "
            "$MinGitUrl = 'https://example.invalid/MinGit.zip'; "
            "$MinGitSha256 = $env:PINNED; "
            "try { "
            + body
            + " } catch { Write-Output ('ERROR ' + $_.Exception.Message); exit 3 }"
        )
        result = subprocess.run(
            [
                shell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            env=shell_env(
                shell, {**os.environ, "GAMEUPDATE_DL_ATTEMPTS": "1", **(env or {})}
            ),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=120,
        )
        return result.stdout + result.stderr

    def update(self, game, stand_ins, env, shell=POWERSHELL):
        """Runs Invoke-PatchDownloadExtract on *game* after *stand_ins*,
        PowerShell that replaces some of its functions, and prints its
        result."""
        config = game / "gameupdate/patch-config.txt"
        state = game / "gameupdate/previous_patch_sha.txt"
        return self.powershell(
            stand_ins
            + f"$resolved = Resolve-PatchForge -Cfg (Read-PatchConfig -ConfigPath '{config}'); "
            f"Write-Output ('RESULT ' + (Invoke-PatchDownloadExtract -Root '{game}' "
            f"-StateFilePath '{state}' -Resolved $resolved -BundleRoot '{game / 'gameupdate'}'))",
            env,
            shell,
        )

    def serve(self, files):
        """PowerShell standing in for the forge, whose newest patch holds
        *files* (path: text) under an archive's root folder."""
        archive = self.root / "served.zip"
        with zipfile.ZipFile(archive, "w") as zipped:
            for name, text in files.items():
                zipped.writestr(f"Game-{SHA}/{name}", text)
        return (
            f"function Get-PatchLatestSha {{ '{SHA}' }}; "
            "function Invoke-PatchArchiveDownload { param($Url, $OutFile) "
            f"Copy-Item -LiteralPath '{archive}' -Destination $OutFile }}; "
        )

    def test_patch_ps1_names_gameupdate_to_gitgud(self):
        output = self.powershell(
            "foreach ($kind in 'gitlab', 'github') { "
            "$headers = New-PatchApiHeaders -Resolved @{ kind = $kind }; "
            "Write-Output ($kind + '=' + [string]$headers['X-Gitlab-Token']) }"
        )
        named = dict(line.split("=", 1) for line in output.split() if "=" in line)
        self.assertTrue(named["gitlab"], output)
        self.assertEqual(named["github"], "")

    def test_patch_ps1_lets_windows_powershell_offer_tls_1_3(self):
        # GitGud takes nothing below TLS 1.3, and the script allowed Windows
        # PowerShell, GameUpdate.bat's fallback, only 1.2: no request got
        # through, and GameUpdate stopped at "Could not reach gitgud.io".
        game = self.game()
        (game / "gameupdate/previous_patch_sha.txt").write_text(
            SHA + "\n", encoding="utf-8"
        )
        output = self.update(
            game,
            "function Get-PatchLatestSha { Write-Host "
            "('OFFERS ' + [Net.ServicePointManager]::SecurityProtocol + ' END'); "
            f"'{SHA}' }}; ",
            {},
            WINDOWS_POWERSHELL,
        )
        self.assertIn("RESULT 10", output)
        offered = re.search(r"OFFERS (.*) END", output)
        self.assertTrue(offered, output)
        self.assertEqual(
            {name.strip() for name in offered.group(1).split(",")},
            {"Tls12", "Tls13"},
        )

    def test_patch_ps1_fetches_the_patch_with_git_when_the_forge_refuses_it(self):
        config, head = self.patch_repository()
        env = git_env(self.root, **config)
        api = f"function Get-PatchLatestSha {{ '{head}' }}; "
        cases = {
            # The API refused, and the ref advertisement answered a challenge.
            "api": "function Get-PatchLatestSha { throw '403' }; "
            "function Invoke-PatchHttpGet { @{ Status = 403 } }; ",
            "archive": api + "function Invoke-PatchArchiveDownload { "
            "throw 'The remote server returned an error: (403) Forbidden.' }; ",
            "corrupt": api
            + "function Invoke-PatchArchiveDownload { param($Url, $OutFile) "
            "[IO.File]::WriteAllText($OutFile, 'PK not really a ZIP') }; ",
        }
        for name, stand_ins in cases.items():
            with self.subTest(name):
                game = self.game(name=name)
                output = self.update(game, stand_ins, env)
                self.assertIn("RESULT 0", output)
                self.assert_applied(game, output, head)
                self.assertFalse((game / ".dazedtl").exists())

    def test_patch_ps1_fetches_with_git_over_openssl_when_windows_tls_fails(self):
        # Windows 10's TLS has no 1.3, which GitGud requires: the failed
        # handshake read as offline ("Could not reach gitgud.io"), and Git,
        # on Windows' TLS by default, would have failed the same way.
        config, head = self.patch_repository()
        env = git_env(self.root, **config)
        log = self.root / "git-args.txt"
        wrapper = self.root / "git.cmd"
        wrapper.write_text(
            f'@echo off\r\n>>"{log}" echo %*\r\n"{GIT}" %*\r\nexit /b %errorlevel%\r\n',
            encoding="utf-8",
        )
        refused = (
            "function Get-PatchLatestSha { throw 'refused' }; "
            f"function Get-PatchGit {{ '{wrapper}' }}; "
        )
        cases = {
            # Each PowerShell's own error for a handshake Windows cannot make.
            "tls": "function Invoke-WebRequest { "
            "if ($PSVersionTable.PSEdition -eq 'Core') { throw "
            "[Net.Http.HttpRequestException]::new('The SSL connection could not be established, see inner exception.', "
            "[Security.Authentication.AuthenticationException]::new('Authentication failed, see inner exception.')) } "
            "throw (New-Object Net.WebException('The request was aborted: Could not create SSL/TLS secure channel.', "
            "$null, 'SecureChannelFailure', $null)) }; ",
            # A challenge page: Windows' TLS works, so Git keeps its own.
            "challenge": "function Invoke-WebRequest { [pscustomobject]@{ "
            "StatusCode = 403; RawContentStream = New-Object IO.MemoryStream } }; ",
        }
        for shell in SHELLS:
            for name, stand_ins in cases.items():
                with self.subTest(shell=shell, case=name):
                    log.unlink(missing_ok=True)
                    game = self.game(name=f"{name}-{Path(shell).stem}")
                    output = self.update(game, refused + stand_ins, env, shell)
                    self.assertIn("RESULT 0", output)
                    self.assert_applied(game, output, head)
                    calls = log.read_text(encoding="utf-8")
                    if name == "tls":
                        self.assertIn("asking with Git instead", output)
                        self.assertIn("http.sslBackend=openssl", calls)
                    else:
                        self.assertNotIn("sslBackend", calls)

    def test_patch_ps1_answers_from_the_ref_advertisement_before_any_git(self):
        refs = base64.b64encode(
            advertisement([("a" * 40, "HEAD"), (SHA, "refs/heads/main")])
        ).decode()
        no_git = (
            "function Get-PatchGit { throw 'Git was asked for' }; "
            "function Get-PatchLatestSha { throw '404' }; "
        )
        cases = (
            (
                "current",
                (
                    "function Invoke-PatchHttpGet { "
                    f"@{{ Status = 200; Bytes = [Convert]::FromBase64String('{refs}') }} }}; "
                ),
                "RESULT 10",
            ),
            (
                "missing",
                "function Invoke-PatchHttpGet { @{ Status = 401 } }; ",
                "was not found or is not public",
            ),
            (
                "offline",
                "function Invoke-PatchHttpGet { @{ Status = 0 } }; ",
                "Could not reach gitgud.io",
            ),
            (
                # Each PowerShell's own error for a name that did not resolve:
                # no connection at all, which a secure-connection failure
                # must not be mistaken for.
                "unresolved",
                (
                    "function Invoke-WebRequest { "
                    "if ($PSVersionTable.PSEdition -eq 'Core') { throw "
                    "[Net.Http.HttpRequestException]::new('No such host is known.', "
                    "[Net.Sockets.SocketException]::new(11001)) } "
                    "throw (New-Object Net.WebException('The remote name could not be resolved', "
                    "$null, 'NameResolutionFailure', $null)) }; "
                ),
                "Could not reach gitgud.io",
            ),
            (
                "down",
                "function Invoke-PatchHttpGet { @{ Status = 502 } }; ",
                "gitgud.io is having problems",
            ),
        )
        for name, stand_ins, said in cases:
            with self.subTest(name):
                game = self.game(name=name)
                (game / "gameupdate/previous_patch_sha.txt").write_text(
                    SHA + "\n", encoding="utf-8"
                )
                output = self.update(game, no_git + stand_ins, {})
                self.assertIn(said, output)
                self.assertNotIn("Git was asked for", output)

    def test_patch_ps1_refuses_a_patch_kept_in_git_lfs(self):
        # Git, and a forge's archive that leaves LFS out, bring only LFS's
        # pointer files; another attempt cannot change that.
        config, head = self.patch_repository(lfs=True)
        pointer = self.root / "pointer.zip"
        with zipfile.ZipFile(pointer, "w") as zipped:
            zipped.writestr(f"Game-{SHA}/www/data/Map001.json", "{}")
            zipped.writestr(
                f"Game-{SHA}/img/Title.png",
                (self.root / "work/img/Title.png").read_text(encoding="utf-8"),
            )
        cases = {
            "git": "function Get-PatchLatestSha { throw '403' }; "
            "function Invoke-PatchHttpGet { @{ Status = 403 } }; ",
            "archive": f"function Get-PatchLatestSha {{ '{head}' }}; "
            "function Invoke-PatchArchiveDownload { param($Url, $OutFile) "
            f"Copy-Item -LiteralPath '{pointer}' -Destination $OutFile }}; ",
        }
        for name, stand_ins in cases.items():
            with self.subTest(name):
                game = self.game(name=name)
                output = self.update(
                    game,
                    stand_ins,
                    {**git_env(self.root, **config), "GAMEUPDATE_DL_ATTEMPTS": "2"},
                )
                # Once: no retry of the fetch, and no Git after the archive.
                self.assertEqual(output.count("Git LFS"), 1, output)
                self.assertNotIn("trying Git instead", output)
                self.assertFalse((game / "img").exists())
                self.assertFalse((game / "www").exists())
                self.assertFalse((game / "gameupdate/previous_patch_sha.txt").exists())

    def test_patch_ps1_unpacks_without_the_archives_root_folder(self):
        # GitLab's <repo>-<sha>-<sha> root put deep patch paths past 260 characters.
        archive = self.root / "patch.zip"
        with zipfile.ZipFile(archive, "w") as zipped:
            zipped.writestr(f"Game-{SHA}-{SHA}/www/data/Map001.json", "{}")
        stage = self.root / "stage"
        output = self.powershell(
            f"Expand-PatchZip -ZipPath '{archive}' -Destination '{stage}' -GameRoot '{self.root}'"
        )
        self.assertTrue((stage / "www/data/Map001.json").is_file(), output)

    def test_patch_ps1_refuses_a_patch_too_deep_for_the_game_folder(self):
        # Windows' path limit, here as short as this game's folder needs: the
        # copy used to stop partway, leaving the game half patched.
        game = self.game()
        output = self.update(
            game,
            f"function Get-PatchPathLimit {{ $limit = {len(str(game)) + len('/www/data')}; "
            "@{ File = $limit; Folder = $limit } }; "
            # An unpack folder shorter than the game's, as a usual %TEMP% is.
            f"function New-GameUpdateTempPath {{ param($Kind) '{self.root / 'x'}' }}; "
            "function Get-PatchLatestSha { '" + SHA + "' }; "
            "function Invoke-PatchArchiveDownload { param($Url, $OutFile) "
            "Add-Type -AssemblyName System.IO.Compression.FileSystem; "
            "$zip = [IO.Compression.ZipFile]::Open($OutFile, 'Create'); "
            "foreach ($name in 'Game/a.txt', 'Game/www/data/Map001.json') { "
            "$writer = New-Object IO.StreamWriter($zip.CreateEntry($name).Open()); $writer.Write('{}'); $writer.Dispose() }; "
            "$zip.Dispose() }; ",
            {},
        )
        self.assertIn("Move the game to a shorter folder", output)
        self.assertNotIn("trying Git instead", output)
        self.assertFalse((game / "a.txt").exists())
        self.assertFalse((game / "gameupdate/previous_patch_sha.txt").exists())

    def test_patch_ps1_refuses_a_folder_too_deep_where_windows_limits_paths(self):
        # Windows makes no folder of 248 characters or more there, while its
        # files may have 259: a deep folder of short file names passed the
        # check, then stopped the copy partway.
        game = self.game(name="game-folder")
        depth = 248 - len(str(game)) - 1
        folder = ("abcdefghi/" * depth)[:depth].rstrip("/").ljust(depth, "z")
        output = self.update(
            game,
            "function Get-PatchPathLimit { @{ File = 259; Folder = 247 } }; "
            # An unpack folder shorter than the game's, as a usual %TEMP% is.
            f"function New-GameUpdateTempPath {{ param($Kind) Join-Path '{self.root}' $Kind }}; "
            + self.serve({"a.txt": "{}", f"{folder}/a.js": "{}"}),
            {},
        )
        self.assertIn("Move the game to a shorter folder", output)
        self.assertIn("Windows allows 247 for a folder", output)
        self.assertFalse((game / "a.txt").exists())
        self.assertFalse((game / "gameupdate/previous_patch_sha.txt").exists())

    @unittest.skipUnless(
        WINDOWS_POWERSHELL and long_paths_enabled(),
        "Windows allows long paths only with LongPathsEnabled",
    )
    def test_patch_ps1_applies_long_paths_only_with_powershell_7(self):
        # Windows PowerShell, GameUpdate.bat's fallback, keeps Windows' limits.
        deep = "/".join(letter * 100 for letter in "abc") + "/Map.json"
        for shell in SHELLS:
            with self.subTest(shell):
                game = self.game(name=Path(shell).stem)
                temporary = self.root / f"tmp-{game.name}"
                temporary.mkdir()
                output = self.update(
                    game,
                    self.serve({deep: "{}"}),
                    {"TEMP": str(temporary), "TMP": str(temporary)},
                    shell,
                )
                if Path(shell).stem.lower() == "pwsh":
                    self.assertIn("RESULT 0", output)
                    self.assertTrue((game / deep).is_file(), output)
                else:
                    self.assertIn("This patch has files too deep", output)
                    self.assertFalse((game / ("a" * 100)).exists(), output)
                self.assertEqual(list(temporary.glob("gu_*")), [], output)

    def test_patch_ps1_leaves_the_game_as_it_was_when_a_copy_fails(self):
        # A file the running game holds, copied after part of the patch:
        # that part used to stay, half patching the game.
        for shell in SHELLS:
            with self.subTest(shell):
                game = self.game(name=Path(shell).stem)
                (game / "www/data").mkdir(parents=True)
                (game / "www/data/Map001.json").write_text("{}", encoding="utf-8")
                (game / "zz").mkdir()
                (game / "zz/held.txt").write_text("held", encoding="utf-8")
                (game / "gameupdate/previous_patch_sha.txt").write_text(
                    "a" * 40 + "\n", encoding="utf-8"
                )
                before = snapshot(game)
                temporary = self.root / f"tmp-{game.name}"
                temporary.mkdir()
                output = self.update(
                    game,
                    f"$held = [IO.File]::Open('{game / 'zz/held.txt'}', 'Open', 'Read', 'Read'); "
                    + self.serve(
                        {
                            "a.txt": "new",
                            "img/pictures/Title.png": "new",
                            "www/data/Map001.json": '{"translated": true}',
                            "zz/held.txt": "new",
                        }
                    ),
                    {"TEMP": str(temporary), "TMP": str(temporary)},
                    shell,
                )
                self.assertIn("being used by another process", output)
                self.assertIn("left as it was", output)
                self.assertNotIn("RESULT", output)
                self.assertEqual(snapshot(game), before, output)
                self.assertEqual(list(temporary.glob("gu_*")), [], output)

    def test_patch_ps1_refuses_a_folder_where_the_game_has_a_file(self):
        # Its undo used to remove the game's file as a folder the patch added.
        game = self.game()
        (game / "img").mkdir()
        (game / "img/pictures").write_text("the game's own", encoding="utf-8")
        before = snapshot(game)
        output = self.update(
            game, self.serve({"a.txt": "new", "img/pictures/Title.png": "new"}), {}
        )
        self.assertIn("a folder where the game has a file: img/pictures", output)
        self.assertEqual(snapshot(game), before, output)

    def test_patch_ps1_puts_back_a_game_a_stopped_run_left_half_patched(self):
        # What a run leaves when its window is closed while it copies; the
        # journal's last line, cut short, names a change never made.
        for shell in SHELLS:
            with self.subTest(shell):
                game = self.game(name=Path(shell).stem)
                (game / "www/data").mkdir(parents=True)
                (game / "www/data/Map001.json").write_text("{}", encoding="utf-8")
                (game / "zz.txt").write_text("the game's own", encoding="utf-8")
                before = snapshot(game)
                (game / "a.txt").write_text("new", encoding="utf-8")
                (game / "img").mkdir()
                (game / "img/Title.png").write_text("new", encoding="utf-8")
                undo = game / "gameupdate/undo"
                undo.mkdir()
                (game / "www/data/Map001.json").replace(undo / "0")
                (game / "www/data/Map001.json").write_text("{", encoding="utf-8")
                (undo / "journal.txt").write_text(
                    "added a.txt\nadded img\nadded img/Title.png\n"
                    "moved 0 www/data/Map001.json\nadded zz.txt",
                    encoding="utf-8",
                    newline="",
                )
                output = self.script(game, "", os.environ, status=404, shell=shell)
                self.assertIn("left as it was", output)
                self.assertEqual(snapshot(game), before, output)

    def test_patch_ps1_names_the_git_command_that_failed(self):
        output = self.powershell(
            f"Invoke-PatchGit -Git '{GIT}' -Arguments @('-C', '{self.root}', 'fetch', 'nowhere')"
        )
        self.assertIn("git fetch failed", output)

    def mingit(self):
        """PowerShell that hides Git on PATH and serves a stand-in MinGit ZIP,
        counting downloads in a file; that ZIP's SHA-256; and the file."""
        archive = self.root / "MinGit.zip"
        with zipfile.ZipFile(archive, "w") as zipped:
            zipped.writestr("cmd/git.exe", "stand-in")
        count = self.root / "downloads"
        serve = (
            "$env:PATH = (($env:PATH -split ';') | Where-Object { "
            "$_ -and -not (Test-Path (Join-Path $_ 'git.exe')) }) -join ';'; "
            "function Save-MinGitZip { param($OutFile) "
            f"Add-Content -LiteralPath '{count}' -Value 1; "
            f"Copy-Item -LiteralPath '{archive}' -Destination $OutFile }}; "
        )
        return serve, hashlib.sha256(archive.read_bytes()).hexdigest(), count

    def test_patch_ps1_unpacks_mingit_once_and_reuses_it(self):
        serve, pinned, count = self.mingit()
        bundle = self.root / "gameupdate"
        bundle.mkdir()
        output = self.powershell(
            serve + f"Write-Output (Get-PatchGit -BundleRoot '{bundle}'); "
            f"Write-Output (Get-PatchGit -BundleRoot '{bundle}')",
            {"PINNED": pinned},
        )
        git = bundle / "mingit/cmd/git.exe"
        self.assertEqual(
            [line for line in output.splitlines() if line.endswith("git.exe")],
            [str(git)] * 2,
            output,
        )
        self.assertEqual(
            (bundle / "mingit/dazedtl-mingit.sha256")
            .read_text(encoding="utf-8")
            .strip(),
            pinned,
        )
        self.assertFalse((bundle / "mingit.partial").exists())
        self.assertEqual(count.read_text(encoding="utf-8").split(), ["1"])

    def test_patch_ps1_waits_for_a_scanner_to_let_go_of_mingit(self):
        # A virus scanner holding a file of the MinGit being replaced.
        serve, pinned, _count = self.mingit()
        bundle = self.root / "gameupdate"
        (bundle / "mingit").mkdir(parents=True)
        held = bundle / "mingit/held.dll"
        output = self.powershell(
            serve
            + f"$stream = [IO.File]::Open('{held}', 'Create', 'ReadWrite', 'None'); "
            "$timer = New-Object Timers.Timer 1500; $timer.AutoReset = $false; "
            "Register-ObjectEvent $timer Elapsed -Action { $stream.Dispose() } | Out-Null; "
            "$timer.Start(); "
            f"Write-Output (Get-PatchGit -BundleRoot '{bundle}' -Reinstall)",
            {"PINNED": pinned},
        )
        self.assertTrue((bundle / "mingit/cmd/git.exe").is_file(), output)
        self.assertFalse(held.exists())

    def test_patch_ps1_downloads_a_failing_mingit_again(self):
        serve, pinned, count = self.mingit()
        bundle = self.root / "gameupdate"
        bundle.mkdir()
        output = self.powershell(
            serve + "$script:runs = 0; "
            f"Write-Output (Invoke-WithPatchGit -BundleRoot '{bundle}' -Name 'Fetch' -Action {{ "
            "param($git) $script:runs++; "
            "if ($script:runs -eq 1) { throw 'git-remote-https.exe was quarantined' }; 'fetched' })",
            {"PINNED": pinned},
        )
        self.assertIn("fetched", output)
        self.assertEqual(count.read_text(encoding="utf-8").split(), ["1", "1"])
        # The second download replaces a Git that is installed.
        self.assertEqual(output.count("Git is not installed"), 1)

    def test_patch_ps1_lets_one_gameupdate_run_at_a_time(self):
        bundle = self.root / "gameupdate"
        bundle.mkdir()
        output = self.powershell(
            f"$first = Enter-GameUpdateLock -BundleRoot '{bundle}'; "
            f"Enter-GameUpdateLock -BundleRoot '{bundle}'"
        )
        self.assertIn("Another GameUpdate is already running", output)

    def test_patch_ps1_refuses_a_mingit_download_that_is_not_the_pinned_one(self):
        archive = self.root / "MinGit.zip"
        with zipfile.ZipFile(archive, "w") as zipped:
            zipped.writestr("cmd/git.exe", "tampered")
        pinned = hashlib.sha256(b"the real MinGit").hexdigest()
        folder = self.root / "gameupdate/mingit"
        output = self.powershell(
            f"Expand-VerifiedMinGit -ZipPath '{archive}' -Sha256 '{pinned}' -Destination '{folder}'"
        )
        self.assertIn("pinned checksum", output)
        self.assertFalse(folder.exists())
        self.assertFalse(folder.with_name("mingit.partial").exists())

    def script(self, game, prelude, env, status=403, shell=POWERSHELL):
        """Runs the whole patch.ps1 on *game* after *prelude*, with the API
        refused and every other web request answered *status*, and its input
        redirected, so it must not wait for a key."""
        script = (
            prelude
            + "function Invoke-RestMethod { throw 'The remote server returned an error: (403) Forbidden.' }; "
            "function Invoke-WebRequest { [pscustomobject]@{ "
            f"StatusCode = {status}; RawContentStream = [IO.MemoryStream]::new() }} }}; "
            f"& '{game / 'gameupdate/patch.ps1'}' -GameRoot '{game}'; exit $LASTEXITCODE"
        )
        result = subprocess.run(
            [
                shell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            env=shell_env(shell, {**env, "GAMEUPDATE_DL_ATTEMPTS": "1"}),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=120,
        )
        return result.stdout + result.stderr

    def test_patch_ps1_runs_unattended_and_falls_back_to_git(self):
        game = self.game()
        config, head = self.patch_repository()
        output = self.script(game, "", git_env(self.root, **config))
        self.assert_applied(game, output, head)
        self.assertFalse((game / ".dazedtl").exists())
        self.assertFalse((game / "gameupdate/gameupdate.lock").exists())

    def test_patch_ps1_unpacks_a_packed_copy_so_the_patch_shows(self):
        config, head = self.patch_repository()
        env = git_env(self.root, **config)
        # GameUpdate.bat's fallback, whose C# compiler is the older one.
        self.check_packed_copy(
            lambda game: self.script(game, "", env, shell=WINDOWS_POWERSHELL), head
        )

    def test_patch_ps1_says_when_it_cant_read_an_exe(self):
        # A packed exe another program held whole was skipped without a word.
        game = self.game()
        exe = game / "Game.exe"
        exe.write_bytes(enigma_packing.packed({"www/data/Map001.json": b"{}"}))
        config, head = self.patch_repository()
        output = self.script(
            game,
            f"$held = [IO.File]::Open('{exe}', 'Open', 'Read', 'None'); ",
            git_env(self.root, **config),
        )
        self.assert_applied(game, output, head)
        self.assertIn("couldn't unpack Game.exe", output)
        self.assertIn("still packed", output)
        # In a folder too deep to compile the unpacker from, the player got
        # only the compiler's own error.
        output = self.powershell(
            "$script:StillPacked = $false; "
            f"Expand-PackedGame -Root '{game}' -BundleRoot '{game / ('d' * 260)}'"
        )
        self.assertIn("couldn't unpack Game.exe", output)
        self.assertIn("Move the game to a shorter folder", output)

    def test_the_windows_unpacker_writes_what_the_python_one_does(self):
        # Unpacker.cs is a port: a layout it reads otherwise gives Windows
        # players broken files that no Linux run shows.
        files = {
            "www/data/Map001.json": "日本語".encode() * 40,
            "www/img/立ち絵/アリス.png": bytes(range(256)) * 90,
            "package.json": b"{}",
        }
        layouts = itertools.product(
            (True, False), ("10_70", "9_70", "7_80"), (False, True), (False, True)
        )
        games, said = [], io.StringIO()
        for number, (wide, version, legacy, compress) in enumerate(layouts):
            raw = enigma_packing.packed(
                files,
                enigma_packing.program(wide),
                version=version,
                legacy=legacy,
                compress=compress,
            )
            for side in ("python", "windows"):
                game = self.root / side / str(number)
                (game / "gameupdate").mkdir(parents=True)
                (game / "package.json").write_bytes(b"patched")
                (game / "Game.exe").write_bytes(raw)
            # Then the same packed exe again, as a new version is put there.
            for _ in range(2):
                (self.root / "python" / str(number) / "Game.exe").write_bytes(raw)
                with redirect_stdout(said):
                    self.assertTrue(unpack_game(self.root / "python" / str(number)))
            games.append(f"'{game}'")
        output = self.powershell(
            f"Add-Type -LiteralPath '{GAMEUPDATE / 'gameupdate/enigma/Unpacker.cs'}'; "
            "$say = [Action[string]] { param($line) Write-Host $line }; "
            f"foreach ($game in {', '.join(games)}) {{ "
            "$exe = Join-Path $game 'Game.exe'; $raw = [IO.File]::ReadAllBytes($exe); "
            "foreach ($time in 1, 2) { [IO.File]::WriteAllBytes($exe, $raw); "
            "[void][GameUpdate.PackedGame]::Unpack($game, 259, 247, $say) } }",
            shell=WINDOWS_POWERSHELL,
        )
        self.assertEqual(
            snapshot(self.root / "windows"), snapshot(self.root / "python"), output
        )
        self.assertEqual(output.split(), said.getvalue().split())

    def test_patch_ps1_shows_players_its_errors_without_their_tags(self):
        output = self.script(self.game(), "", os.environ, status=404)
        self.assertIn("ERROR: https://gitgud.io/Owner/Game was not found", output)
        self.assertNotIn("PATCH_ERR", output)

    def test_patch_ps1_waits_for_the_lock_before_touching_the_game(self):
        # A second window must not delete the first run's download.
        game = self.game()
        download = game / "dazedmtl_patch_running.zip"
        download.write_bytes(b"PK")
        output = self.script(
            game,
            f"$held = [IO.File]::Open('{game / 'gameupdate/gameupdate.lock'}', 'OpenOrCreate', 'ReadWrite', 'None'); ",
            os.environ,
        )
        self.assertIn("Another GameUpdate is already running", output)
        self.assertTrue(download.exists())


if __name__ == "__main__":
    unittest.main()
