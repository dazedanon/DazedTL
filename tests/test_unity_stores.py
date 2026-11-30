"""The Unity plugin template's TranslationStore, and each reference store
under Reference Pipelines, reads format placeholders as .NET does.

Every store is compiled with the .NET SDK's own compiler and asked what the
game would show. GitHub's runners have the SDK; a machine without one skips."""

import json
import os
import re
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from dazedtl import system
from util.paths import SKILLS_DIR

TOOLS = SKILLS_DIR / "game-translation/tools"
STORES = sorted(
    [
        *TOOLS.glob("Unity BepInEx Translation Plugin Template/*/TranslationStore.cs"),
        *TOOLS.glob("Reference Pipelines/Unity*/*/*/TranslationStore.cs"),
    ]
)
RUNNER = Path(__file__).resolve().parent / "fixtures/unity_store_check.cs"

# What the stores' hooks and logs need from the plugin that holds them.
PLUGIN = """namespace {namespace}
{{
    internal sealed class CheckLog
    {{
        public void LogInfo(object data) {{ }}
        public void LogWarning(object data) {{ }}
        public void LogError(object data) {{ System.Console.Error.WriteLine(data); }}
    }}
    internal sealed class CheckFlag {{ public bool Value; }}
    internal static class Plugin
    {{
        internal static readonly CheckLog Log = new CheckLog();
        internal static CheckFlag CfgFallbackContains, CfgHarvest, CfgLogUntranslated;
    }}
}}
"""

TRANSLATIONS = {
    "所持金：{0,5:F0}円": "Money: {0,5:F0} yen",
    "{1}は{0}": "{0} is {1}",
    "【{1}】{0}点": "{0} points [{1}]",
    "合計：": "Total: ",
}
SHOWN = {
    # An item with an alignment and a format is a placeholder, not literal
    # text, so the line the game fills is a pattern and not left Japanese.
    "所持金：   12円": "Money:    12 yen",
    # Each English placeholder takes the value its index captured, in a
    # whole line and in a line the compose walk builds from pieces.
    "Alexは42": "42 is Alex",
    "合計：【Alex】42点": "Total: 42 points [Alex]",
}


def dotnet_root():
    found = shutil.which("dotnet")
    candidates = [Path(found).resolve().parent] if found else []
    candidates.append(Path.home() / ".dotnet")
    return next(
        (root for root in candidates if any(root.glob("sdk/*/Roslyn/bincore/csc.dll"))),
        None,
    )


def newest(paths):
    def version(path):
        return [int(part) for part in re.findall(r"\d+", path.name)]

    return max(paths, key=version)


class UnityStoreTests(unittest.TestCase):
    def test_every_store_reads_placeholders_as_dotnet_does(self):
        root = dotnet_root()
        if root is None:
            if os.environ.get("CI"):
                self.fail("CI's runner has no .NET SDK to compile the stores with")
            self.skipTest("no .NET SDK")
        self.assertEqual(len(STORES), 4, STORES)
        dotnet = root / ("dotnet.exe" if os.name == "nt" else "dotnet")
        compiler = newest(root.glob("sdk/*")) / "Roslyn/bincore/csc.dll"
        pack = newest(root.glob("packs/Microsoft.NETCore.App.Ref/*"))
        references = sorted(pack.glob("ref/net*/*.dll"))
        environment = {
            **os.environ,
            "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
            "DOTNET_NOLOGO": "1",
            "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1",
        }
        with TemporaryDirectory() as work:
            out = Path(work)
            sources = [RUNNER, *STORES]
            for index, store in enumerate(STORES):
                namespace = re.search(
                    r"^namespace (\w+)",
                    store.read_text(encoding="utf-8"),
                    re.MULTILINE,
                )
                assert namespace
                plugin = out / f"plugin{index}.cs"
                plugin.write_text(
                    PLUGIN.format(namespace=namespace[1]), encoding="utf-8"
                )
                sources.append(plugin)
            assembly = out / "check.dll"
            compiled = system.run(
                [
                    dotnet,
                    compiler,
                    "-nologo",
                    "-noconfig",
                    "-nostdlib",
                    "-target:exe",
                    "-nowarn:1701,1702,8632",
                    f"-out:{assembly}",
                    *(f"-r:{reference}" for reference in references),
                    *sources,
                ],
                capture_output=True,
                text=True,
                env=environment,
                timeout=120,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stdout + compiled.stderr)
            (out / "check.runtimeconfig.json").write_text(
                json.dumps(
                    {
                        "runtimeOptions": {
                            "tfm": references[0].parent.name,
                            "rollForward": "LatestMajor",
                            "framework": {
                                "name": "Microsoft.NETCore.App",
                                "version": pack.name,
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            (out / "translations").mkdir()
            (out / "translations/check.json").write_text(
                json.dumps(TRANSLATIONS, ensure_ascii=False), encoding="utf-8"
            )
            (out / "inputs.json").write_text(json.dumps(list(SHOWN)), encoding="utf-8")
            ran = system.run(
                [dotnet, "exec", assembly],
                capture_output=True,
                text=True,
                env=environment,
                timeout=60,
            )
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
            results = json.loads((out / "results.json").read_text(encoding="utf-8"))
        self.assertEqual(len(results), len(STORES))
        for namespace, shown in results.items():
            with self.subTest(store=namespace):
                self.assertEqual(shown, SHOWN)


if __name__ == "__main__":
    unittest.main()
