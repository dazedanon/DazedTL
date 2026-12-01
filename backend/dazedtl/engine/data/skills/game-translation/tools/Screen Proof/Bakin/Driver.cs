// The screen-proof driver for RPG Developer Bakin. proof.py appends it to a C#
// script the game runs on its title screen, in a copy of the game only, and
// adds the one call `ProofDriver.Arm();` to that script's Update(); it is never
// shipped. It runs inside the real engine: it runs the steps in
// proof/steps.txt, recording each text the open layouts draw and saving a
// picture where a step names one, then measures every line in proof/lines.txt
// with the panel the game draws it in, and writes the files of DazedTL's
// driver contract (translation/screen_proof.py) into the copy's screen-proof
// folder, then screen-proof/done.txt, which `screen-proof look --until` waits
// for. It names no game: the panels, layouts and rooms come from its input
// files, and the screen's size from the engine.
namespace Bakin {
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using Yukar.Common.Rom;
using Yukar.Engine;

internal static class ProofDriver {
    const BindingFlags F = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Static;
    static bool armed, shotDue; static int frame, step, wait, phase, lineIndex; static string shotName, root, output;
    static string[] steps, lines; static string shownKind, shownText; static StreamWriter log, messages, labels;
    static readonly List<string> pictures = new List<string>();
    static Dictionary<string, string> savesBefore;
    // The room of a box a picture confirmed, from proof/rooms.txt (box TAB pixels).
    static readonly Dictionary<string, float> rooms = new Dictionary<string, float>();

    sealed class PanelInfo { public TextDrawer drawer; public int width, max; public float scale; public bool wrap; public string box, font; public object fontObject, fontRom; }
    static readonly Dictionary<string, PanelInfo> panels = new Dictionary<string, PanelInfo>();
    // Every text box seen: its room, rows, font and tightest line, and whether a picture showed it.
    sealed class Box { public string font = "system", line = "", seen = ""; public float scale, room, lineWidth; public int rows; public bool pictured; }
    static readonly Dictionary<string, Box> boxes = new Dictionary<string, Box>();
    static readonly Dictionary<string, string> boxNames = new Dictionary<string, string>();

    static GameMain Game { get { return GameMain.instance; } }
    static MapScene Scene { get { return GameMain.instance.mapScene; } }
    static LayoutMenuController Menu { get { return Scene.GetMenuController(); } }
    static void Say(string s) { log.WriteLine(frame + "\t" + s); log.Flush(); }
    static string Text(string b64) { return Encoding.UTF8.GetString(Convert.FromBase64String(b64)); }
    // The contract's escapes: \t, \n and \\; a carriage return goes.
    static string Escape(string s) { return (s ?? "").Replace("\\", "\\\\").Replace("\t", "\\t").Replace("\r", "").Replace("\n", "\\n"); }
    static StreamWriter Table(string name, params string[] columns) {
        var w = new StreamWriter(Path.Combine(output, name), false, new UTF8Encoding(false)); w.WriteLine(string.Join("\t", columns)); return w;
    }
    static string[] Input(string name) {
        var path = Path.Combine(root, "proof", name);
        return File.Exists(path) ? File.ReadAllLines(path).Where(s => s.Trim() != "" && !s.StartsWith("#")).ToArray() : new string[0];
    }
    static object Call(object o, string name, params object[] a) {
        for (var t = o.GetType(); t != null; t = t.BaseType)
            foreach (var m in t.GetMethods(F | BindingFlags.DeclaredOnly))
                if (m.Name == name && m.GetParameters().Length == a.Length) return m.Invoke(o, a);
        throw new Exception("no method " + name + " on " + o.GetType().Name);
    }
    static object Get(object o, string name) {
        for (var t = o.GetType(); t != null; t = t.BaseType) { var f = t.GetField(name, F); if (f != null) return f.GetValue(o); }
        throw new Exception("no field " + name);
    }
    static LayoutProperties.LayoutNode Node(string s) {
        Guid g; bool id = Guid.TryParse(s, out g);
        return Game.catalog.getLayoutProperties().AllLayoutNodes.First(n => id ? n.Guid == g : n.Name == s);
    }
    // A panel's own font, on a build whose MenuItem has one; null on one without.
    static object FontRom(object menuItem) {
        var f = menuItem.GetType().GetField("font", F); if (f == null) return null;
        var g = f.GetValue(menuItem); return g is Guid && (Guid)g != Guid.Empty ? Game.catalog.getItemFromGuid((Guid)g) : null;
    }
    static string FontName(object rom) { var r = rom as RomItem; return r == null ? "system" : r.name; }
    // The box's name: layout/panel, with the panel's guid where two panels share a name.
    static string BoxName(string layout, string panel, Guid guid) {
        string name; var key = guid.ToString();
        if (boxNames.TryGetValue(key, out name)) return name;
        name = layout + "/" + panel;
        if (boxNames.ContainsValue(name)) name += "#" + key.Substring(0, 8);
        boxNames[key] = name; return name;
    }
    static void Note(string name, string font, float scale, float room, int rows, string text, float width, string screen) {
        Box b; if (!boxes.TryGetValue(name, out b)) { b = new Box(); boxes[name] = b; }
        float r; b.font = font; b.scale = scale; b.room = rooms.TryGetValue(name, out r) ? r : room; b.rows = rows;
        if (width >= b.lineWidth) { b.lineWidth = width; b.line = text; }
        if (screen != null && b.seen == "") b.seen = screen;
    }

    public static void Arm() {
        if (armed) return; armed = true;
        // bakinplayer.exe runs from the game's data folder.
        root = Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, ".."));
        output = Path.Combine(root, "screen-proof"); Directory.CreateDirectory(output);
        log = new StreamWriter(Path.Combine(output, "log.txt"), false, new UTF8Encoding(false));
        steps = Input("steps.txt"); lines = Input("lines.txt");
        foreach (var l in Input("rooms.txt")) { var f = l.Split('\t'); float px; if (f.Length == 2 && float.TryParse(f[1], out px)) rooms[f[0]] = px; }
        messages = Table("messages.tsv", "kind", "key", "box", "text", "width", "room");
        labels = Table("labels.tsv", "screen", "box", "text", "x", "y", "width", "height", "screen_width", "screen_height");
        savesBefore = Saves();
        Say("armed, steps " + steps.Length + ", lines " + lines.Length + ", rooms " + rooms.Count);
        Game.pushTask(Tick);
    }
    static bool Tick() {
        frame++;
        try {
            if (frame < 120 || phase == 3) return true;
            if (phase == 0) { phase = 1; Layouts(); return true; }
            if (wait > 0) { wait--; return true; }
            if (shotDue) { shotDue = false; Shoot(shotName); return true; }
            if (step < steps.Length) { Run(steps[step++].Split('|')); return true; }
            if (phase == 1) {
                for (int i = 0; i < 2000 && lineIndex < lines.Length; i++) Measure(lines[lineIndex++].Split('\t'));
                if (lineIndex >= lines.Length) { messages.Close(); phase = 2; Say("measured " + lineIndex); }
                return true;
            }
            phase = 3; Finish();
        } catch (Exception e) { Say("ERROR " + (e.InnerException ?? e)); }
        return true;
    }
    static void Layouts() {
        var props = Game.catalog.getLayoutProperties();
        foreach (LayoutProperties.LayoutNode.UsageInGame u in Enum.GetValues(typeof(LayoutProperties.LayoutNode.UsageInGame))) {
            if ((int)u <= 0) continue;
            var n = Game.data.system.GetChangedLayout(props, u);
            Say("LAYOUT\t" + u + "\t" + (n == null ? "-" : n.Name + "\t" + n.Guid));
        }
        Say("SCREEN\t" + Graphics.ScreenWidth + "x" + Graphics.ScreenHeight);
        Game.data.system.messageSpeed = Yukar.Common.GameData.SystemData.MessageSpeed.IMMEDIATE;
    }
    // A step's picture, and each text the open layouts draw. GameView.createScreenShot
    // ends the game under Proton; this reads the last frame instead.
    static void Shoot(string name) {
        bool picture = name[0] != '@'; var screen = picture ? name : name.Substring(1);
        string file = screen + ".png";
        if (picture) {
            var b = Graphics.getRenderCapture(Game.gameView, 0, 0, Graphics.ScreenWidth, Graphics.ScreenHeight, false);
            ((System.Drawing.Image)(object)b).Save(Path.Combine(output, file), System.Drawing.Imaging.ImageFormat.Png); b.Dispose();
        }
        var shown = new HashSet<string>();
        foreach (var l in Open()) foreach (var o in l.LayoutDrawer.ParseNodes()) Walk(screen, l.LayoutNode.Name, o, shown);
        // A dialogue or message step's own text, in the panel it shows it in: the panel's text is
        // drawn by the message window, not the panel's renderer, so Walk does not see it.
        if (shownKind != null) { var p = Panel(shownKind); if (p.drawer != null) { Note(p.box, p.font, p.scale, p.width, p.max, shownText, Widest(p, shownText), screen); shown.Add(p.box); } }
        labels.Flush();
        if (picture) foreach (var box in shown) { pictures.Add(file + "\t" + Escape(box)); boxes[box].pictured = true; }
        Say((picture ? "shot " : "recorded ") + screen + ", boxes " + shown.Count);
    }
    // The text panel of a message kind and the numbers LayoutStateDialogue.PushMessage
    // uses: dialogue, message, or a layout named by its name or guid.
    static PanelInfo Panel(string kind) {
        PanelInfo p;
        if (panels.TryGetValue(kind, out p)) return p;
        var m = kind == "dialogue" ? Menu.dialogue : kind == "message" ? Menu.message
            : new LayoutManager(Game, Game.catalog, Node(kind));
        var d = m.LayoutDrawer; p = new PanelInfo();
        int idx = d.GetIndexWithTagPosition(AbstractRenderObject.TagPositions.Bottom, AbstractRenderObject.Events.Message);
        var o = d.GetTextDrawerObject(idx, AbstractRenderObject.Events.Message);
        if (o != null) {
            p.drawer = o.GetTextDrawer(); p.width = (int)o.MenuItem.size.X; p.scale = o.GetTextScale().Item2;
            p.max = d.maxLineNum(); p.wrap = o is TextPanel && (bool)Call(o, "IsWordWrapEnabled");
            p.box = BoxName(m.LayoutNode.Name, o.MenuItem.name, o.MenuItem.guid);
            // The wrap measures with the system message font; the panel draws with its own.
            p.fontRom = FontRom(o.MenuItem); p.font = FontName(p.fontRom);
            if (p.fontRom != null) { var special = Call(o, "GetSpecialTextRenderer"); p.fontObject = special.GetType().GetField("font", F).GetValue(special); }
        }
        Say("PANEL\t" + kind + "\t" + (o == null ? "no text panel" : p.box + "\twidth " + p.width + "\tscale " + p.scale + "\trows " + p.max + "\twrap " + p.wrap + "\tfont " + p.font));
        panels[kind] = p; return p;
    }
    // kind TAB key TAB base64 text: each line as written, measured with the font the panel draws with.
    static void Measure(string[] f) {
        if (f.Length < 3) return;
        var text = Text(f[2]); var p = Panel(f[0]); if (p.drawer == null) return;
        float widest = Widest(p, text);
        float room, r; room = rooms.TryGetValue(p.box, out r) ? r : p.width;
        messages.WriteLine(string.Join("\t", Escape(f[0]), Escape(f[1]), Escape(p.box), Escape(text), widest.ToString("0.#"), room.ToString("0.#")));
        Note(p.box, p.font, p.scale, p.width, p.max, text, widest, null);
    }
    static float Widest(PanelInfo p, string text) {
        var reader = new MessageReader(Game);
        var s = Game.replaceForFormat(text, Guid.Empty);
        var e = reader.createMessageEntry(s, Game);
        if (p.fontObject != null) Call(e, "setDefaultFont", p.fontObject, p.fontRom);
        float widest = 0;
        for (int i = 0; i < e.lineCount; i++) widest = Math.Max(widest, e.measureStringSingleLine(p.drawer, p.scale, i).X);
        return widest;
    }
    static void Run(string[] f) {
        string kind = f[0], arg = f.Length > 3 ? f[3] : "";
        shotName = f.Length > 1 ? f[1] : ""; wait = f.Length > 2 ? int.Parse(f[2]) : 0; shotDue = shotName != "";
        Say("step " + kind + " " + shotName);
        shownKind = kind == "dialogue" || kind == "message" ? kind : null; shownText = shownKind != null ? Text(arg) : null;
        switch (kind) {
            case "wait": break;
            case "close": Close(); break;
            case "dialogue": Scene.ShowDialogue(Text(arg), 2, MenuControllerBase.WindowTypes.DIALOGUE, Guid.Empty); break;
            case "message": Scene.ShowMessage(Text(arg), 2, MenuControllerBase.WindowTypes.MESSAGE, Guid.Empty); break;
            case "choices": Scene.ShowChoices(arg.Split(',').Select(Text).ToArray(), 4); break;
            case "toast": Scene.ShowToast(Text(arg)); break;
            case "uselayout": { var n = Node(arg); Game.data.system.AddChangedLayout(n.Usage, n.Guid); Scene.ReloadLayout(n.Usage); break; }
            case "layout": { var n = Node(arg); Scene.ShowEventLayout(n.Guid, n.Usage); break; }
            case "free": Game.ShowFreeLayout(Node(arg).Guid, false); break;
            case "item": foreach (var g in arg.Split(',')) Game.data.party.AddItem(new Guid(g), 1); break;
            case "allitems": foreach (var r in Game.catalog.getFilteredItemList(typeof(NItem))) Game.data.party.AddItem(r.guId, 1); break;
            case "allskills": { var h = Game.data.party.Players[0]; h.AddSkills(Game.catalog.getFilteredItemList(typeof(NSkill)).Cast<NSkill>().Where(x => x.option != null), Game.catalog); break; }
            case "texture": { var r = Game.catalog.getItemFromGuid(new Guid(arg)) as Yukar.Common.Resource.Texture; Graphics.LoadImage(r);
                Say("TEXTURE\t" + r.path + "\t" + Graphics.GetImageWidth(r) + "x" + Graphics.GetImageHeight(r)); break; }
            case "menu": Call(Menu, "Show"); break;
            // Press Confirm on entry N of the deepest open layout, as the player does.
            case "decide": { var l = Deepest(); l.LayoutDrawer.SetSelectIndex(int.Parse(arg)); l.UpdateSelect(); Say("decide on " + l.LayoutNode.Name + " -> " + l.LayoutState.Decide()); break; }
            case "cursor": { var l = Deepest(); l.LayoutDrawer.SetSelectIndex(int.Parse(arg)); l.UpdateGameContentWithState(); break; }
            case "back": { var l = Deepest(); Say("back on " + l.LayoutNode.Name + " -> " + l.LayoutState.Cancel()); break; }
            case "opens": Opens(Node(arg), new HashSet<Guid>()); break;
            // Set game variables: name=value, a number where it reads as one.
            case "var": foreach (var pair in arg.Split(',')) { var kv = pair.Split('='); double d;
                if (double.TryParse(kv[1], out d)) Game.data.system.SetVariable(kv[0], d); else Game.data.system.SetVariable(kv[0], kv[1]); } break;
            case "shop": { var items = arg.Split(',').Select(g => Game.catalog.getItemFromGuid(new Guid(g)) as NItem).Where(x => x != null).ToArray();
                Scene.ShowShop(Guid.Empty, items, items.Select(x => x.price).ToArray()); break; }
            case "battle": Scene.StartBattle(arg.Split(',').Select(g => new Guid(g))); break;
            case "map": { var a = arg.Split(','); Call(Scene, "ReservationChangeMap", new Guid(a[0]), new Microsoft.Xna.Framework.Vector3(float.Parse(a[1]), float.Parse(a[2]), float.Parse(a[3]))); break; }
            case "common": Call(Scene, "ExecCommon", new Guid(arg), true, ""); break;
            default: Say("unknown step " + kind); break;
        }
    }
    // Every layout a layout's buttons lead to, for choosing the screens to show.
    static void Opens(LayoutProperties.LayoutNode n, HashSet<Guid> seen) {
        if (!seen.Add(n.Guid)) return;
        foreach (var i in n.MenuSettings.items) {
            var next = Game.catalog.getLayoutProperties().AllLayoutNodes.FirstOrDefault(x => i.openMenuGuid != Guid.Empty && x.MenuSettings.guId == i.openMenuGuid);
            if (next == null) continue;
            Say("OPENS\t" + n.Name + "\t" + next.Name + "\t" + next.Guid + "\t" + next.Usage); Opens(next, seen);
        }
    }
    static IEnumerable<LayoutManager> Roots() {
        var r = new List<LayoutManager>(); if (Menu != null) { r.Add(Menu.shop); r.AddRange(Menu.layouts); r.Add(Menu.eventLayout); r.Add(Menu.toast); r.Add(Menu.dialogue); r.Add(Menu.message); }
        r.AddRange(Game.freeLayouts); return r.Where(x => x != null).Distinct();
    }
    static IEnumerable<LayoutManager> Open() {
        foreach (var root in Roots()) for (var l = root; l != null; l = l.NextlayoutManager) if (l.LayoutDrawer != null && l.LayoutDrawer.IsAnytingVisible()) yield return l;
    }
    static LayoutManager Deepest() {
        var l = Roots().First(x => x.LayoutDrawer != null && (x == Menu.mainMenu || x == Menu.shop) && x.IsVisibleLayout());
        while (l.NextlayoutManager != null) l = l.NextlayoutManager; return l;
    }
    // Each drawn text of a layout's panel, where the engine draws it, as a row of labels.tsv.
    static void Walk(string screen, string layout, AbstractRenderObject o, HashSet<string> shown) {
        if (!(o is TextPanel) || !o.IsVisible || !o.IsVisibleAndUsableWithParents) return;
        try {
            var sp = (AbstractRenderObject)Get(o, "specialTextRenderer"); bool special = (bool)sp.GetType().GetProperty("Drawable", F).GetValue(sp, null);
            var r = special ? sp : (AbstractRenderObject)Get(o, "textRenderer");
            var texts = Get(r, "texts") as string[]; if (texts == null) return;
            var draw = special ? (TextDrawer)Get(r, "textDrawer") : (TextDrawer)r.GetType().GetProperty("TextDrawer", F).GetValue(r, null);
            var font = Get(r, "font"); var pos = r.GetRenderPosition() + (Microsoft.Xna.Framework.Vector2)Get(r, "offset");
            var size = (Microsoft.Xna.Framework.Vector2)Call(r, "GetScaledSizeWithoutMyself");
            var scale = (float)Get(r, "textScale") * ((Microsoft.Xna.Framework.Vector2)Call(r, "GetRenderScaleWithoutMyself")).X;
            var align = Get(r, "horizontalAlignment").ToString(); var valign = Get(r, "verticalAlignment").ToString(); int n = 0;
            var box = BoxName(layout, o.MenuItem.name, o.MenuItem.guid); var fontName = FontName(FontRom(o.MenuItem));
            foreach (var t in texts) {
                if (string.IsNullOrEmpty(t)) { n++; continue; }
                var m = (Microsoft.Xna.Framework.Vector2)Call(draw, "MeasureString", font, t) * scale;
                float x = pos.X + (align == "Center" ? (size.X - m.X) / 2 : align == "Right" ? size.X - m.X : 0);
                float y = pos.Y + n * m.Y + (valign == "Center" ? (size.Y - m.Y) / 2 : valign == "Bottom" ? size.Y - m.Y : 0);
                labels.WriteLine(string.Join("\t", Escape(screen), Escape(box), Escape(t), (int)x, (int)y, (int)m.X, (int)m.Y, Graphics.ScreenWidth, Graphics.ScreenHeight));
                Note(box, fontName, scale, size.X, Math.Max(1, (int)(size.Y / Math.Max(1f, m.Y))), t, m.X, screen); shown.Add(box); n++;
            }
        } catch (Exception e) { Say("label " + layout + " " + o.MenuItem.name + ": " + (e.InnerException ?? e).Message); }
    }
    static void Close() {
        Menu.CloseMessage();
        foreach (var l in Menu.layouts.ToArray()) if (l != null && l.IsVisibleLayout()) l.HideAll(true);
        if (Menu.eventLayout != null) Menu.eventLayout.HideAll(true);
        foreach (var l in Game.freeLayouts.ToArray()) l.HideAll(true);
    }
    // The game's own save and setting files in the copy (data/savedata, data/settings.dat),
    // and by name the entries of the user's folders and registry a game could save in.
    // Listed at Arm, after the launcher and the hook ran, and at the end.
    static Dictionary<string, string> Saves() {
        var found = new Dictionary<string, string>();
        var data = Path.Combine(root, "data");
        var saves = Path.Combine(data, "savedata");
        if (Directory.Exists(saves))
            foreach (var path in Directory.GetFiles(saves, "*", SearchOption.AllDirectories)) Stamp(found, path);
        Stamp(found, Path.Combine(data, "settings.dat"));
        var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        foreach (var folder in new[] { Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), local,
                                       Path.Combine(Path.GetDirectoryName(local) ?? local, "LocalLow"), Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments) })
            if (folder != "" && Directory.Exists(folder))
                foreach (var entry in Directory.GetFileSystemEntries(folder)) found[entry] = "present";
        try {
            using (var key = Microsoft.Win32.Registry.CurrentUser.OpenSubKey("Software"))
                if (key != null) foreach (var name in key.GetSubKeyNames()) found["HKEY_CURRENT_USER\\Software\\" + name] = "present";
        } catch (Exception e) { Say("registry: " + e.Message); }
        return found;
    }
    static void Stamp(Dictionary<string, string> found, string path) {
        if (!File.Exists(path)) return;
        var info = new FileInfo(path);
        var place = path.Substring(root.Length).TrimStart('\\', '/').Replace('\\', '/');
        found[place] = info.Length + " bytes " + info.LastWriteTimeUtc.ToString("o");
    }
    static void Finish() {
        labels.Close();
        using (var w = Table("boxes.tsv", "box", "font", "scale", "width", "rows", "line", "line_width", "pictured", "why"))
            foreach (var kv in boxes.OrderBy(x => x.Key)) {
                var b = kv.Value;
                var why = b.pictured ? "" : b.seen != "" ? "seen only on " + b.seen + ", recorded without a picture" : "measured, never on a step's screen";
                w.WriteLine(string.Join("\t", Escape(kv.Key), Escape(b.font), b.scale.ToString("0.###"), b.room.ToString("0.#"), b.rows,
                    Escape(b.line), b.lineWidth.ToString("0.#"), b.pictured ? "yes" : "no", Escape(why)));
            }
        using (var w = Table("pictures.tsv", "file", "box")) foreach (var row in pictures) w.WriteLine(row);
        var after = Saves();
        using (var w = Table("saves.tsv", "place", "before", "after"))
            foreach (var place in savesBefore.Keys.Union(after.Keys).OrderBy(x => x)) {
                string a, b; savesBefore.TryGetValue(place, out b); after.TryGetValue(place, out a);
                w.WriteLine(string.Join("\t", Escape(place), Escape(b ?? "-"), Escape(a ?? "-")));
            }
        Say("done, boxes " + boxes.Count + ", pictures " + pictures.Select(x => x.Split('\t')[0]).Distinct().Count());
        log.Close();
        File.WriteAllText(Path.Combine(output, "done.txt"), "done\n");
    }
}
}
