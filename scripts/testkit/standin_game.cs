// A stand-in for a game's window on Windows, for tests and scenarios of the
// launch check (backend/dazedtl/game_launch); standin_game.py is Linux's,
// builds this file into a game's program (install) and lists the keys of
// standin-window.json, which both read.
//
// It builds with the C# compiler every Windows carries, so it keeps to C# 5.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

// Starts the game on a desktop it names, as a launcher does that hands the
// start to a program already running on the real desktop.
static class Handed
{
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct Startup
    {
        public int Size;
        public string Reserved, Desktop, Title;
        public int X, Y, Width, Height, Columns, Rows, Fill, Flags;
        public short Show, Reserved2;
        public IntPtr Reserved3, Input, Output, Error;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct Started
    {
        public IntPtr Process, Thread;
        public int Pid, Tid;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool CreateProcess(
        string application, StringBuilder command, IntPtr processAttributes,
        IntPtr threadAttributes, bool inherit, int flags, IntPtr environment,
        string folder, ref Startup startup, out Started started);

    [DllImport("kernel32.dll")]
    static extern bool CloseHandle(IntPtr handle);

    public static void Start(string program, string desktop)
    {
        var startup = new Startup { Size = Marshal.SizeOf(typeof(Startup)), Desktop = desktop };
        Started started;
        if (!CreateProcess(
            program, new StringBuilder("\"" + program + "\" --handed"), IntPtr.Zero,
            IntPtr.Zero, false, 0, IntPtr.Zero, Path.GetDirectoryName(program),
            ref startup, out started))
            throw new System.ComponentModel.Win32Exception();
        CloseHandle(started.Process);
        CloseHandle(started.Thread);
    }
}

static class StandinGame
{
    static readonly int[] Bands =
    {
        0x1F3A5F, 0xE4572E, 0x17BEBB, 0xFFC914, 0x76B041, 0x8E5572, 0xF2F2F2, 0x2E282A,
    };

    static T Setting<T>(Dictionary<string, object> settings, string key, T fallback)
    {
        object value;
        if (!settings.TryGetValue(key, out value) || value == null) return fallback;
        return (T)Convert.ChangeType(value, typeof(T));
    }

    // Writes the game's save and settings "inside" its folder or in the
    // user's "home" folders, named as standin_game.py's NAME, SAVES and INSIDE.
    static void Save(string folder, string where)
    {
        string[] paths = where == "inside"
            ? new[] { Path.Combine(folder, "save", "save01.dat"), Path.Combine(folder, "settings.ini") }
            : new[]
            {
                Path.Combine(Environment.GetEnvironmentVariable("APPDATA"), "Stand-in game", "save01.dat"),
                Path.Combine(Environment.GetEnvironmentVariable("LOCALAPPDATA"), "Stand-in game", "settings.ini"),
            };
        foreach (string path in paths)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            File.WriteAllText(path, "stand-in game " + Path.GetFileNameWithoutExtension(path) + "\n");
        }
    }

    [STAThread]
    static int Main(string[] arguments)
    {
        string program = Application.ExecutablePath;
        string folder = Path.GetDirectoryName(program);
        var settings = new Dictionary<string, object>();
        string described = Path.Combine(folder, "standin-window.json");
        if (File.Exists(described))
            settings = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(
                File.ReadAllText(described));
        if (settings.ContainsKey("exit")) return Setting(settings, "exit", 0);
        string hands = Setting(settings, "hands", "");
        if (hands != "" && !(arguments.Length == 1 && arguments[0] == "--handed"))
        {
            Handed.Start(program, hands);
            return 0;
        }
        string unpacked = arguments.Length == 2 && arguments[0] == "--player" ? arguments[1] : null;
        if (Setting(settings, "unpacks", false) && unpacked == null)
        {
            // A launcher that unpacks its game and names the folder to the player.
            string made = Path.Combine(
                Path.GetTempPath(), "standin-game", Guid.NewGuid().ToString("N").Substring(0, 8));
            Directory.CreateDirectory(made);
            File.WriteAllText(Path.Combine(made, "unpacked.bin"), "stand-in game data");
            Process.Start(new ProcessStartInfo(program, "--player \"" + made + "\"")
            {
                UseShellExecute = false,
            });
            return 0;
        }
        object copies;
        if (settings.TryGetValue("copies", out copies) && copies is System.Collections.IList)
        {
            // As a runtime hook's self-test writes its answers at the start.
            var paths = (System.Collections.IList)copies;
            File.Copy(
                Path.Combine(folder, (string)paths[0]), Path.Combine(folder, (string)paths[1]), true);
        }
        string saves = Setting(settings, "saves", "");
        if (saves != "") Save(folder, saves);
        Thread.Sleep((int)(Setting(settings, "delay", 0.0) * 1000));
        if (!Setting(settings, "window", true))
        {
            Thread.Sleep(3600 * 1000);
            return 0;
        }
        bool drawn = Setting(settings, "picture", "drawn") == "drawn";
        bool stays = Setting(settings, "stays", false);
        var form = new Form
        {
            Text = Setting(settings, "title", "Stand-in game"),
            ClientSize = new Size(480, 320),
            BackColor = Color.Black,
            StartPosition = FormStartPosition.Manual,
            Location = new Point(40, 40),
            WindowState = Setting(settings, "hidden", false)
                ? FormWindowState.Minimized
                : FormWindowState.Normal,
        };
        form.Paint += (sender, painted) =>
        {
            if (!drawn) return;
            int band = form.ClientSize.Width / Bands.Length + 1;
            for (int index = 0; index < Bands.Length; index++)
                using (var brush = new SolidBrush(Color.FromArgb(255, Color.FromArgb(Bands[index]))))
                    painted.Graphics.FillRectangle(
                        brush, index * band, 0, band, form.ClientSize.Height);
        };
        // A game that asks "Quit?" stays open when its window is closed.
        form.FormClosing += (sender, closing) => closing.Cancel = stays;
        double closes = Setting(settings, "closes", 0.0);
        if (closes > 0)
            form.Shown += (sender, shown) =>
            {
                var left = new System.Windows.Forms.Timer { Interval = (int)(closes * 1000) };
                left.Tick += (timer, ticked) => Environment.Exit(0);
                left.Start();
            };
        Application.Run(form);
        if (unpacked != null) Directory.Delete(unpacked, true);
        return 0;
    }
}
