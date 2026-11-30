import assert from "node:assert/strict";
import { execFile, spawn } from "node:child_process";
import fs from "node:fs";
import { once } from "node:events";
import os from "node:os";
import path from "node:path";
import readline from "node:readline";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { appEnvironment, stopApp } from "../scripts/testkit/app.mjs";
import { until } from "../scripts/testkit/cdp.mjs";
import { ciScenarios, kitOnly, matrixRuns } from "../scripts/testkit/ci.mjs";
import { displayName } from "../scripts/testkit/display.mjs";
import { groupRuns, spawnGroup } from "../scripts/testkit/group.mjs";
import { startProvider } from "../scripts/testkit/provider.mjs";
import { scenarios } from "../scripts/testkit/scenarios.mjs";
import {
  failedTests,
  failureReport,
  testsWithRetry,
  withRetry,
} from "../scripts/testkit/retry.mjs";

test("CI builds exactly the scenarios its rule lists, each with a step and a failure of its own, and the kit lists every other", () => {
  // The workflow, the lists and the scenarios agree, options kept.
  const built = ciScenarios();
  assert.deepEqual(
    built.map((run) => run.join(" ")).sort(),
    Object.keys(matrixRuns).sort(),
  );
  assert.deepEqual(
    built.find(([, option]) => option),
    ["qa-done", "--game", "ace"],
  );
  // What the kit alone holds, CI still runs the steps of, on its game.
  const steps = (name: string) =>
    (scenarios as any)[name].steps().map(([label]: [string]) => label);
  const game = (name: string) => (scenarios as any)[name].game;
  for (const [name, why] of Object.entries(kitOnly)) {
    const run = /^(\S+) runs its/.exec(why)?.[1];
    if (!run) {
      assert.deepEqual(steps(name), [], name);
      continue;
    }
    assert.ok(Object.hasOwn(matrixRuns, run), name);
    assert.equal(game(run), game(name));
    assert.deepEqual(steps(run).slice(0, steps(name).length), steps(name));
  }

  // Each way they can disagree is refused by name.
  const scenario = (...labels: string[]) => ({
    steps: () => labels.map((label) => [label, async () => {}]),
  });
  const refuses = (
    expected: RegExp | null,
    {
      matrix = "a b --game ace",
      all = {} as Record<string, unknown>,
      ci = {} as Record<string, unknown>,
      kit = undefined as Record<string, string> | undefined,
    } = {},
  ) => {
    const check = () =>
      ciScenarios(`jobs:\n  matrix:\n    scenarios:\n      - ${matrix}\n`, {
        all: {
          a: scenario("open", "own"),
          b: scenario("open"),
          prefix: scenario("open"),
          ...all,
        },
        ci: {
          a: { windows: 1, catches: "x" },
          "b --game ace": { windows: 1, catches: "y" },
          ...ci,
        },
        kit: kit ?? { prefix: "a runs its step." },
      } as any);
    if (expected) assert.throws(check, expected);
    else assert.deepEqual(check(), [["a"], ["b", "--game", "ace"]]);
  };
  refuses(null);
  refuses(/new is in neither of/, { all: { new: scenario("new") } });
  refuses(/a is in both of/, { kit: { a: "why", prefix: "why" } });
  refuses(/gone names no scenario/, { matrix: "a b --game ace gone" });
  refuses(/gone names no scenario/, { kit: { gone: "why", prefix: "why" } });
  refuses(/matrix runs a --game mv, which/, {
    matrix: "a b --game ace a --game mv",
  });
  refuses(/lists a, which CI's matrix runs 0 times/, {
    matrix: "b --game ace",
  });
  refuses(/lists a, which CI's matrix runs 2 times/, {
    matrix: "a b --game ace a",
  });
  refuses(/a names no failure/, { ci: { a: { windows: 1, catches: " " } } });
  // The prefix of another run on the same game earns no run of its own.
  refuses(/^prefix runs no step/m, {
    matrix: "a b --game ace prefix",
    ci: { prefix: { windows: 1, catches: "z" } },
    kit: {},
  });
});

test("a check that fails once and then passes is a flake, and two failures still fail", async () => {
  const runs: number[] = [];
  const attempts =
    (...results: boolean[]) =>
    async (number: 1 | 2) => {
      runs.push(number);
      return results[number - 1];
    };
  assert.deepEqual(await withRetry(attempts(true, false)), {
    passed: true,
    flaky: false,
  });
  assert.deepEqual(runs, [1]);
  let cleared = 0;
  assert.deepEqual(await withRetry(attempts(false, true), () => cleared++), {
    passed: true,
    flaky: true,
  });
  assert.deepEqual(await withRetry(attempts(false, false)), {
    passed: false,
    flaky: false,
  });
  assert.equal(cleared, 1);
});

test("a test run that fails on a busy machine runs again once the load falls, waiting at most five minutes", async () => {
  const suite =
    (...statuses: number[]) =>
    async () => {
      const status = statuses.shift() ?? 1;
      return { status, output: `run ${status}` };
    };
  let waited = 0;
  const logged: string[] = [];
  const deps = (...loads: number[]) => ({
    wait: async (ms: number) => (waited += ms),
    log: (line: string) => logged.push(line),
    load: () => loads.shift() ?? loads.at(-1) ?? 3,
  });
  // A passing run waits for nothing.
  assert.deepEqual(await testsWithRetry(suite(0), deps(3)), {
    passed: true,
    flaky: false,
    outputs: ["run 0"],
  });
  assert.equal(waited, 0);
  // A failed run waits while the machine is busy, then passes as a flake.
  const flaky = await testsWithRetry(suite(1, 0), deps(2, 2, 0.5));
  assert.deepEqual(flaky, {
    passed: true,
    flaky: true,
    outputs: ["run 1", "run 0"],
  });
  assert.equal(waited, 20_000);
  assert.equal(logged.length, 1);
  // A machine that stays busy delays the second run five minutes at most.
  waited = 0;
  assert.equal((await testsWithRetry(suite(1, 1), deps(4))).passed, false);
  assert.equal(waited, 300_000);
});

test("a failed test run's report names every failed test and probe above the passing ones that end it", () => {
  const passing = (count: number) =>
    Array.from({ length: count }, (_, i) => `✔ passes ${i} (1.2ms)`);
  const python = [
    "..F.E",
    "=".repeat(70),
    "FAIL: test_stop (tests.test_probe.Probe.test_stop)",
    "-".repeat(70),
    "AssertionError: 1 != 2",
    "=".repeat(70),
    "ERROR: test_read (tests.test_files.Files.test_read)",
    "-".repeat(70),
    "OSError: busy",
    "FAILED (problems=2)",
  ];
  const node = [
    ...passing(30),
    "▶ outer",
    "  ✖ inner fails (0.1ms)",
    "✖ outer (0.4ms)",
    ...passing(30),
    "ℹ fail 2",
    "",
    "✖ failing tests:",
    "",
    "test at tests/x.test.ts:4:33",
    "✖ inner fails (0.1ms)",
    "  Error: boom",
  ];
  const run = [...python, ...node, "Full test suite: 8.128s / 10s"].join("\n");
  const report = failureReport(run, 15).split("\n");
  assert.deepEqual(report.slice(0, 5), [
    "Failed:",
    "  FAIL: test_stop (tests.test_probe.Probe.test_stop)",
    "  ERROR: test_read (tests.test_files.Files.test_read)",
    "  ✖ inner fails",
    "  ✖ outer",
  ]);
  assert.deepEqual(report.slice(5, 9), [
    "First failure:",
    "FAIL: test_stop (tests.test_probe.Probe.test_stop)",
    "-".repeat(70),
    "AssertionError: 1 != 2",
  ]);
  // Node's own failures show its failing tests' details.
  assert.deepEqual(
    failureReport([...node, "Full test suite: 8.1s / 10s"].join("\n"))
      .split("\n")
      .slice(3, 6),
    ["First failure:", "test at tests/x.test.ts:4:33", "✖ inner fails (0.1ms)"],
  );
  // A run over its budget names that, then its end with the time; one naming
  // nothing shows its end.
  const over =
    "Full test suite: 10.2s / 10s\nTest runtime budget exceeded. Do not expand coverage.";
  assert.equal(
    failureReport(over),
    `Failed:\n  Test runtime budget exceeded. Do not expand coverage.\nEnd of run:\n${over}`,
  );
  assert.equal(failureReport("a\nb\nc\n", 2), "b\nc");
  assert.deepEqual(
    failedTests(
      passing(3)
        .map((line) => line.replace("✔", "✖"))
        .join("\n"),
      2,
    ),
    ["✖ passes 0", "✖ passes 1", "and 1 more"],
  );
});

test("the stand-in records each request's JSON body and never its credentials", async () => {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-stand-in-"));
  const provider = await startProvider({ folder });
  try {
    const sent = {
      model: "stand-in",
      reasoning_effort: "high",
      messages: [{ role: "user", content: "Reply with OK." }],
    };
    const response = await fetch(`${provider.url}/chat/completions`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer sk-test-secret",
      },
      body: JSON.stringify(sent),
    });
    assert.equal(response.status, 200);
    await fetch(`${provider.url}/models`, {
      headers: { Authorization: "Bearer sk-test-secret" },
    });
    await until(
      "both requests recorded",
      () => provider.requests().length === 2,
    );
    const [chat, models] = provider.requests();
    assert.deepEqual(chat.body, sent);
    assert.equal(models.route, "/models");
    assert.equal("body" in models, false);
    assert.doesNotMatch(
      fs.readFileSync(path.join(folder, "requests.jsonl"), "utf8"),
      /sk-test-secret/,
    );
  } finally {
    await provider.close();
    fs.rmSync(folder, { recursive: true, force: true });
  }
});

test("the stand-in answers an Assistant-led request in JSON mode by its line keys", async () => {
  // DeepSeek's models get JSON mode, whose request names no keys, and the
  // stand-in answered it as Guided's, so the run refused every reply.
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-stand-in-"));
  const provider = await startProvider({ folder });
  try {
    const response = await fetch(`${provider.url}/chat/completions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: "deepseek-v4.1-flash",
        response_format: { type: "json_object" },
        messages: [
          { role: "system", content: 'Reply as {"Line1": "..."}.' },
          {
            role: "user",
            content:
              'QA notes:\n{"1": "a name"}\n\nTranslate only:\n```json\n{"1": "ミカ", "2": "剣士"}\n```',
          },
        ],
      }),
    });
    const reply = JSON.parse(
      (await response.json()).choices[0].message.content,
    );
    assert.deepEqual(Object.keys(reply), ["1", "2"]);
  } finally {
    await provider.close();
    fs.rmSync(folder, { recursive: true, force: true });
  }
});

test("two runs whose work folders share a last part get different displays", () => {
  const names = ["/tmp/a/w", "/tmp/b/w"].map(displayName);
  assert.notEqual(names[0], names[1]);
  assert.match(names[0], /^dazedtl-w-[0-9a-f]{6}$/);
});

test(
  "stopApp closes the app's main process and returns only once its child processes have exited too",
  {
    skip: process.platform === "win32",
  },
  async () => {
    // The main process closes at SIGTERM and leaves a child behind, as
    // Electron's does with Chromium's and its session bus with desktop
    // portals, none of which carry the scenario's marker. What started it
    // ends at SIGTERM without passing it on, as dbus-run-session does.
    const main =
      "trap 'echo closed; exit 0' TERM; sleep 30 >/dev/null & echo $$; wait";
    const leader = spawn("sh", ["-c", 'sh -c "$0" & wait', main], {
      detached: true,
      stdio: ["ignore", "pipe", "ignore"],
    });
    leader.stdout.setEncoding("utf8");
    const [pid] = await once(leader.stdout, "data");
    let output = "";
    leader.stdout.on("data", (text) => (output += text));
    const ended = once(leader.stdout, "end");
    const group = leader.pid as number;
    await stopApp("no-such-tag", { pid: group, main: Number(pid) }, 5_000);
    assert.throws(() => process.kill(-group, 0), { code: "ESRCH" });
    await ended;
    assert.equal(output, "closed\n");
  },
);

test(
  "a test process group ends when its command exits and with the process that started it, even at SIGKILL and with a member that ignores SIGTERM, unless it is to outlive that process",
  { skip: process.platform !== "linux" },
  async () => {
    // Each group's command exits at SIGTERM and leaves its child, as
    // dbus-run-session does with KWin; in two of them the child ignores
    // SIGTERM, as a hung KWin would. A grace shorter than the usual one, yet
    // longer than seeing the bound group end takes, keeps the test quick.
    const owner = spawn(
      process.execPath,
      [
        "--input-type=module",
        "-e",
        `const { spawnGroup } = await import(${JSON.stringify(new URL("../scripts/testkit/group.mjs", import.meta.url).href)});
        const group = (child, outlive) =>
          spawnGroup("sh", ["-c", child + " & wait"], { stdio: "ignore", outlive, grace: 1000 }).pid;
        const hung = "(trap '' TERM; exec sleep 30)";
        console.log(JSON.stringify([group("sleep 30", false), group(hung, false), group(hung, true), group("sleep 30", false)]));
        setInterval(() => {}, 1000);`,
      ],
      { stdio: ["ignore", "pipe", "inherit"] },
    );
    let groups: number[] = [];
    // How often, in milliseconds, the test looks for a group's change.
    const poll = 50;
    // The live members of `group`, read apart from group.mjs's own rule; an
    // exited one waits as a zombie to be reaped.
    const members = (group: number) =>
      fs.readdirSync("/proc").flatMap((pid) => {
        try {
          const stat = fs.readFileSync(`/proc/${pid}/stat`, "utf8");
          const named = stat.lastIndexOf(") ");
          const [state, parent, pgrp] = stat.slice(named + 2).split(" ");
          return state !== "Z" && Number(pgrp) === group
            ? [
                {
                  pid: Number(pid),
                  parent: Number(parent),
                  name: stat.slice(stat.indexOf("(") + 1, named),
                },
              ]
            : [];
        } catch {
          return []; // Not a process, or exited.
        }
      });
    try {
      const [line] = await once(readline.createInterface(owner.stdout), "line");
      groups = JSON.parse(line);
      const [bound, hung, kept, crashed] = groups;
      await until(
        "every group's children",
        () =>
          groups.every((group) =>
            members(group).some(({ name }) => name === "sleep"),
          ),
        5_000,
        poll,
      );
      // A command that exits on its own, as dbus-run-session does after a
      // bus error, ends the rest of its group while its starter runs.
      const command = members(crashed).find(({ parent }) => parent === crashed);
      process.kill(command!.pid, "SIGKILL");
      await until(
        "the group whose command exited to end",
        () => !members(crashed).length,
        5_000,
        poll,
      );
      const running = members(kept).map(({ pid }) => pid);
      owner.kill("SIGKILL");
      // SIGTERM ends a group that obeys it, before any SIGKILL.
      await until(
        "the bound group to end",
        () => !members(bound).length,
        10_000,
        poll,
      );
      assert.ok(members(hung).length);
      await until(
        "the hung group to end",
        () => !members(hung).length,
        10_000,
        poll,
      );
      assert.deepEqual(
        members(kept).map(({ pid }) => pid),
        running,
      );
    } finally {
      owner.kill("SIGKILL");
      for (const group of groups)
        try {
          process.kill(-group, "SIGKILL");
        } catch {
          // Already gone.
        }
    }
  },
);

test(
  "a private display writes nothing into the home folder of whoever starts it, and its own files go when its run is killed",
  {
    skip:
      process.platform !== "linux" || !process.env.DAZEDTL_TEST_KWIN
        ? "Needs DAZEDTL_TEST_KWIN and KWin with Xwayland."
        : false,
  },
  async () => {
    // A starter with no XDG folders of its own, as most callers run, whose
    // KWin and graphics library would otherwise keep their output settings,
    // session cache and shader caches in its home. The starter is killed, as
    // a run stopped by hand is, while its display runs.
    const home = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-home-"));
    const env = { ...process.env, HOME: home };
    for (const name of [
      "XDG_CONFIG_HOME",
      "XDG_CACHE_HOME",
      "XDG_STATE_HOME",
      "XDG_DATA_HOME",
    ])
      delete env[name];
    const kit = new URL("../scripts/testkit/display.mjs", import.meta.url).href;
    const owner = spawn(
      process.execPath,
      [
        "--input-type=module",
        "-e",
        `const { startDisplay, displayName } = await import(${JSON.stringify(kit)});
        const name = displayName("home");
        const { group } = await startDisplay({ name, log: ${JSON.stringify(`${home}.log`)} });
        console.log(JSON.stringify({ name, group }));
        setInterval(() => {}, 1000);`,
      ],
      { env, stdio: ["ignore", "pipe", "inherit"] },
    );
    let group = 0;
    try {
      const [line] = await once(readline.createInterface(owner.stdout), "line");
      const started = JSON.parse(line);
      group = started.group;
      owner.kill("SIGKILL");
      await until("the display to end", () => !groupRuns(group), 15_000, 100);
      assert.deepEqual(fs.readdirSync(home, { recursive: true }), []);
      const runtime = process.env.XDG_RUNTIME_DIR || os.tmpdir();
      assert.deepEqual(
        fs
          .readdirSync(runtime, { withFileTypes: true })
          .filter(
            (entry) =>
              entry.isDirectory() && entry.name.startsWith(started.name),
          )
          .map(({ name }) => name),
        [],
      );
    } finally {
      owner.kill("SIGKILL");
      if (group)
        try {
          process.kill(-group, "SIGKILL");
        } catch {
          // Already gone.
        }
      fs.rmSync(home, { recursive: true, force: true });
      fs.rmSync(`${home}.log`, { force: true });
    }
  },
);

test(
  "a scenario's stop returns only once its stand-in provider's process group has ended",
  { skip: process.platform !== "linux" },
  async () => {
    // The stand-in takes a moment to end at SIGTERM, as one closing its
    // connections and request record does, and outlives what started it, as
    // it does for `scenario.mjs app`.
    const work = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-stop-"));
    const ready = path.join(work, "ready");
    const slow = `trap 'sleep 0.3; exit 0' TERM; touch "$0"; sleep 30 & wait`;
    const group = spawnGroup("sh", ["-c", slow, ready], {
      stdio: "ignore",
      outlive: true,
    }).pid as number;
    try {
      fs.writeFileSync(
        path.join(work, "scenario.json"),
        JSON.stringify({
          work,
          tag: "no-such-tag",
          provider: { port: 0, url: "", pid: group },
          app: null,
          display: null,
        }),
      );
      await until(
        "the stand-in to start",
        () => fs.existsSync(ready),
        5_000,
        50,
      );
      await new Promise<void>((resolve, reject) =>
        execFile(
          process.execPath,
          [
            fileURLToPath(new URL("../scripts/scenario.mjs", import.meta.url)),
            "stop",
            "--work",
            work,
          ],
          { timeout: 20_000 },
          (error) => (error ? reject(error) : resolve()),
        ),
      );
      assert.throws(() => process.kill(-group, 0), { code: "ESRCH" });
    } finally {
      try {
        process.kill(-group, "SIGKILL");
      } catch {
        // Already gone.
      }
      fs.rmSync(work, { recursive: true, force: true });
    }
  },
);

test("a scenario app under a test display gets none of the desktop session", () => {
  const desktop = {
    DBUS_SESSION_BUS_ADDRESS: "unix:path=/run/user/1000/bus",
    XDG_RUNTIME_DIR: "/run/user/1000",
    WAYLAND_DISPLAY: "wayland-1",
    PULSE_SERVER: "unix:/run/user/1000/pulse/native",
    HOME: "/home/user",
  };
  const display = { DISPLAY: ":7", WAYLAND_DISPLAY: "private" };
  assert.deepEqual(appEnvironment(desktop, display, "linux"), {
    HOME: "/home/user",
    ...display,
  });
  assert.equal(
    appEnvironment(desktop, {}, "linux").DBUS_SESSION_BUS_ADDRESS,
    desktop.DBUS_SESSION_BUS_ADDRESS,
  );
});

test("the scripts that start apps, displays or long checks refuse an option they do not know before starting anything", async () => {
  // A work folder with files, which each script refuses too, so one that
  // read past the option would stop at that instead of starting.
  const work = fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-options-"));
  fs.mkdirSync(path.join(work, "QA チェック (前版)"));
  fs.writeFileSync(path.join(work, "QA チェック (前版)", "kept"), "");
  const script = (name: string) =>
    fileURLToPath(new URL(`../scripts/${name}`, import.meta.url));
  const run = (args: string[]) =>
    new Promise<{ code: unknown; output: string }>((resolve) =>
      execFile(process.execPath, args, (error, stdout, stderr) =>
        resolve({ code: error ? error.code : 0, output: stdout + stderr }),
      ),
    );
  try {
    const [help, ...refused] = await Promise.all([
      run([script("release-check.mjs"), "--help", "--work", work]),
      ...[
        ["release-check.mjs"],
        ["e2e.mjs"],
        ["qa-upgrade.mjs"],
        ["scenario.mjs", "fresh"],
      ].map(([name, ...args]) =>
        run([script(name), ...args, "--bogus", "--work", work]),
      ),
    ]);
    assert.equal(help.code, 0, help.output);
    assert.match(help.output, /^Usage: node scripts\/release-check\.mjs/);
    for (const result of refused) {
      assert.equal(result.code, 2, result.output);
      assert.match(result.output, /^Unknown option --bogus\.\n\nUsage:/);
    }
  } finally {
    fs.rmSync(work, { recursive: true, force: true });
  }
});
