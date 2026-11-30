// Runs every TranslationStore compiled beside it: tests/test_unity_stores.py
// writes translations/check.json and inputs.json next to the assembly, and
// this writes results.json, {"<namespace>": {"<input>": "<what the game shows>"}}.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Text.Json;

internal static class UnityStoreCheck
{
    private static int Main()
    {
        var dir = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location) ?? ".";
        var inputs = JsonSerializer.Deserialize<string[]>(
            File.ReadAllText(Path.Combine(dir, "inputs.json"), Encoding.UTF8));
        var results = new SortedDictionary<string, Dictionary<string, string>>(StringComparer.Ordinal);
        foreach (var store in typeof(UnityStoreCheck).Assembly.GetTypes()
                     .Where(t => t.Name == "TranslationStore"))
        {
            store.GetMethod("LoadAll", BindingFlags.Public | BindingFlags.Static)
                .Invoke(null, null);
            var tryGet = store.GetMethod("TryGet", BindingFlags.Public | BindingFlags.Static);
            var shown = new Dictionary<string, string>(StringComparer.Ordinal);
            foreach (var input in inputs)
            {
                var args = new object[] { input, null };
                shown[input] = (bool)tryGet.Invoke(null, args) ? (string)args[1] : input;
            }
            results[store.Namespace] = shown;
        }
        File.WriteAllText(Path.Combine(dir, "results.json"),
            JsonSerializer.Serialize(results), new UTF8Encoding(false));
        return 0;
    }
}
