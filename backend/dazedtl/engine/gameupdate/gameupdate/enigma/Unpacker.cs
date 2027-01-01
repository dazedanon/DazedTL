// Unpacks a player's copy of a game packed with Enigma Virtual Box on Windows,
// where players have no Python: patch.ps1 compiles this and calls
// PackedGame.Unpack. It is a port of this folder's Python: PackedGame follows
// __main__.py, whose header gives the rules, PackedExe follows __init__.py,
// which explains the format, and Aplib follows aplib.py. Change them together;
// tests/test_gameupdate_requests.py compares what they write.
//
// Windows PowerShell's compiler takes C# 5 and only mscorlib's and System's
// types by default, and reads this file in the computer's own code page, so
// it stays ASCII.
//
// Derived from evbunpack by mos9527 (Apache-2.0, LICENSE.txt beside this file).

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

namespace GameUpdate {
    // An exe whose files can't be unpacked; its message says why to a player.
    public class PackedException : Exception {
        public PackedException(string message) : base(message) { }
    }

    // A packed exe holding no file table, such as one Enigma Protector
    // protects: it hides no file.
    public class NoTableException : PackedException {
        public NoTableException(string message) : base(message) { }
    }

    public static class PackedGame {
        const string Kept = ".packed.bak";
        static readonly Regex Saves = new Regex(
            @"(^|/)(saves?|savedata)/|(^|/)save\d+\.\w+$|\.(rpgsave|rmmzsave|sav)$",
            RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

        // Unpacks each packed exe of the game at root that hides a loose
        // file, saying what it does, and returns whether none is left that
        // does. A file's full path may have fileLimit characters and a
        // folder's folderLimit.
        public static bool Unpack(string root, int fileLimit, int folderLimit, Action<string> say) {
            string folder = Path.Combine(root, "gameupdate");
            string staging = Path.Combine(folder, "unpacking");
            // A run that ended while swapping an exe left only the packed one,
            // and the unpacked one still staged. Without that, the player took
            // the exe away.
            foreach (string kept in Directory.GetFiles(root, "*" + Kept)) {
                string exe = kept.Substring(0, kept.Length - Kept.Length);
                if (File.Exists(Path.Combine(staging, Path.GetFileName(exe))) && !Present(exe)) {
                    Settled(delegate { File.Move(kept, exe); });
                }
            }
            Clear(staging);
            string[] exes = Directory.GetFiles(root, "*.exe");
            Array.Sort(exes, StringComparer.Ordinal);
            bool done = true;
            foreach (string exe in exes) {
                // Windows also matches longer extensions that start with .exe.
                if (!exe.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) || !PackedExe.IsPacked(exe)) continue;
                try {
                    Unpack(exe, folder, staging, fileLimit, folderLimit, say);
                }
                catch (NoTableException) { }
                catch (Exception error) {
                    string reason = error.Message;
                    if (!(error is PackedException)) {
                        reason += " Close the game, check that its drive has room, then run GameUpdate again.";
                    }
                    say("ERROR: GameUpdate couldn't unpack " + Path.GetFileName(exe) + ". " + reason);
                    done = false;
                }
                finally {
                    Clear(staging);
                }
            }
            return done;
        }

        static void Unpack(string exe, string folder, string staging, int fileLimit, int folderLimit, Action<string> say) {
            string root = Path.GetDirectoryName(exe), name = Path.GetFileName(exe);
            string record = Path.Combine(folder, "unpacked.txt");
            bool again;
            using (PackedExe packed = new PackedExe(exe)) {
                List<Entry> entries = packed.Files().FindAll(delegate(Entry entry) { return entry.Default; });
                List<string> before = new List<string>();
                if (File.Exists(record)) before.AddRange(File.ReadAllLines(record, Encoding.UTF8));
                again = before.Contains(name);
                if (!again && !entries.Exists(delegate(Entry entry) {
                    return !Saves.IsMatch(entry.Path) && Present(Under(root, entry.Path));
                })) return;
                say("The game's files are packed inside " + name + ", which hides the translation. "
                    + "Unpacking them once; a big game takes several minutes.");
                foreach (Entry entry in entries) {
                    int slash = entry.Path.LastIndexOf('/');
                    if (staging.Length + 1 + entry.Path.Length > fileLimit || staging.Length + 1 + slash > folderLimit) {
                        throw new PackedException("Its files are too deep for this folder, such as " + entry.Path
                            + ". Move the game to a shorter folder, such as C:\\Games, then run GameUpdate again.");
                    }
                }
                long needed = 0;
                foreach (Entry entry in entries) needed += entry.Size;
                CheckRoom(root, needed);
                packed.Unpack(entries, staging, name, new Progress(say).Hear);
                if (again) File.Delete(Path.Combine(folder, "previous_patch_sha.txt"));
                foreach (Entry entry in entries) {
                    string target = Under(root, entry.Path);
                    if (string.Equals(target, exe, StringComparison.OrdinalIgnoreCase)) continue;
                    bool present = Present(target);
                    if (present && (!again || Saves.IsMatch(entry.Path))) continue;
                    Directory.CreateDirectory(Path.GetDirectoryName(target));
                    Settled(delegate {
                        if (present && File.Exists(target)) {
                            File.SetAttributes(target, FileAttributes.Normal);
                            File.Delete(target);
                        }
                        File.Move(Under(staging, entry.Path), target);
                    });
                }
            }
            string kept = exe + Kept;
            Settled(delegate {
                if (File.Exists(kept)) File.Delete(kept);
                File.Move(exe, kept);
            });
            try {
                Settled(delegate { File.Move(Path.Combine(staging, name), exe); });
            }
            catch {
                File.Move(kept, exe);
                throw;
            }
            Record(record, name);
            say("Unpacked the game's files. The packed game is kept as " + Path.GetFileName(kept)
                + "; delete it once the game runs.");
            if (again && !File.Exists(Path.Combine(folder, "patch-config.txt"))) {
                say("This was a new version of the game, whose files replaced the ones here. "
                    + "Extract its patch over the game once more.");
            }
        }

        static void Record(string record, string name) {
            string text = File.Exists(record) ? File.ReadAllText(record, Encoding.UTF8) : "";
            if (Array.IndexOf(text.Split('\n'), name) < 0) {
                File.WriteAllText(record, text + name + "\n", new UTF8Encoding(false));
            }
        }

        static void CheckRoom(string root, long needed) {
            long free;
            try {
                free = new DriveInfo(Path.GetPathRoot(root)).AvailableFreeSpace;
            }
            catch (ArgumentException) {
                return; // A network folder has no drive to ask.
            }
            if (free < needed) {
                throw new PackedException(string.Format(CultureInfo.InvariantCulture,
                    "That needs {0:0.0} GB free on the game's drive, which has {1:0.0} GB.", needed / 1e9, free / 1e9));
            }
        }

        static string Under(string folder, string path) {
            return Path.Combine(folder, path.Replace('/', Path.DirectorySeparatorChar));
        }

        static bool Present(string path) {
            return File.Exists(path) || Directory.Exists(path);
        }

        // Runs action until it succeeds, for about ten seconds: antivirus
        // scanners briefly lock new files.
        static void Settled(Action action) {
            for (int attempt = 1; ; attempt++) {
                try {
                    action();
                    return;
                }
                catch (Exception error) {
                    if (attempt == 100 || !(error is IOException || error is UnauthorizedAccessException)) throw;
                    Thread.Sleep(100);
                }
            }
        }

        static void Clear(string staging) {
            try {
                if (Directory.Exists(staging)) Directory.Delete(staging, true);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        // Says each tenth of the unpacking as it is reached.
        sealed class Progress {
            readonly Action<string> say;
            long said;

            public Progress(Action<string> say) { this.say = say; }

            public void Hear(long done, long total) {
                long tenth = done * 10 / Math.Max(total, 1);
                if (tenth > said) {
                    said = tenth;
                    say("  " + tenth * 10 + "%");
                }
            }
        }
    }

    // A packed file: its path in its folder, whether that is the exe's own
    // folder, and where its bytes are, Stored of them for a file of Size.
    public sealed class Entry {
        public string Path;
        public bool Default;
        public long Offset, Size, Stored;
    }

    public sealed class PackedExe : IDisposable {
        static readonly byte[] Magic = { 0x45, 0x56, 0x42, 0x00 };
        const string DefaultFolder = "%DEFAULT FOLDER%";
        const int FileKind = 2, FolderKind = 3, MainKind = 0;
        const int Chunk = 8 * 1024 * 1024;
        // The import directory's offset in each version's header, x64 and x86.
        static readonly int[][] Headers = { new[] { 120, 84 }, new[] { 108, 80 }, new[] { 104, 76 } };
        const int Import = 1, Exceptions = 3, Relocations = 5, Tls = 9;

        readonly Source data;
        readonly Image image;
        readonly Section enigma1, enigma2;

        public PackedExe(string exe) {
            data = new Source(exe);
            try {
                image = new Image(data.UpTo(0, 0x1000), data.Length);
                int count = image.Sections.Count;
                if (!image.Packed) throw new PackedException("The exe was not packed with Enigma Virtual Box.");
                enigma1 = image.Sections[count - 2];
                enigma2 = image.Sections[count - 1];
            }
            catch {
                data.Dispose();
                throw;
            }
        }

        public void Dispose() { data.Dispose(); }

        public static bool IsPacked(string exe) {
            try {
                using (Source source = new Source(exe)) {
                    return new Image(source.UpTo(0, 0x1000), source.Length).Packed;
                }
            }
            catch (PackedException) { return false; }
            catch (IOException) { return false; }
            catch (UnauthorizedAccessException) { return false; }
        }

        // Writes entries under destination, then the original program there
        // as name. heard gets the bytes written and their total.
        public void Unpack(List<Entry> entries, string destination, string name, Action<long, long> heard) {
            byte[] program = Program();
            long total = program.Length, done = 0;
            foreach (Entry entry in entries) total += entry.Size;
            foreach (Entry entry in entries) {
                string target = Path.Combine(destination, entry.Path.Replace('/', Path.DirectorySeparatorChar));
                Directory.CreateDirectory(Path.GetDirectoryName(target));
                using (FileStream stream = new FileStream(target, FileMode.Create, FileAccess.Write)) {
                    Read(entry, delegate(byte[] bytes) {
                        stream.Write(bytes, 0, bytes.Length);
                        done += bytes.Length;
                        heard(done, total);
                    });
                }
            }
            Directory.CreateDirectory(destination);
            File.WriteAllBytes(Path.Combine(destination, name), program);
            heard(total, total);
        }

        // The packed file table.

        struct Node {
            public string Name;
            public int Kind;
            public long Count, Offset, Size, Stored;
        }

        struct Level {
            public string Path;
            public long Left;
            public bool Default;
        }

        public List<Entry> Files() {
            long start = data.Find(Magic, enigma1.RawPointer);
            if (start < 0) {
                throw new NoTableException("The exe holds no packed files; they may sit in a separate package file.");
            }
            string detail = "";
            foreach (bool legacy in new[] { false, true }) {
                string problem = "";
                try {
                    List<Entry> entries = Tree(legacy ? Legacy(start) : Current(start));
                    if (entries.TrueForAll(delegate(Entry entry) { return entry.Offset + entry.Stored <= data.Length; })) {
                        return entries;
                    }
                    problem = "A packed file runs past the end of the exe.";
                }
                catch (PackedException error) { problem = error.Message; }
                catch (EndOfStreamException) { }
                catch (ArgumentException) { }
                if (detail == "") detail = problem;
            }
            throw new PackedException(("The exe's packed file table can't be read. " + detail).TrimEnd());
        }

        static List<Entry> Tree(IEnumerable<Node> table) {
            List<Entry> entries = new List<Entry>();
            using (IEnumerator<Node> nodes = table.GetEnumerator()) {
                if (!nodes.MoveNext() || nodes.Current.Kind != MainKind) {
                    throw new PackedException("The packed file table has no main entry.");
                }
                Stack<Level> levels = new Stack<Level>();
                levels.Push(new Level { Path = "", Left = nodes.Current.Count });
                while (levels.Count > 0) {
                    Level level = levels.Pop();
                    if (level.Left == 0) continue;
                    levels.Push(new Level { Path = level.Path, Left = level.Left - 1, Default = level.Default });
                    if (!nodes.MoveNext()) throw new PackedException("The packed file table ends early.");
                    Node node = nodes.Current;
                    if (level.Path == "" && node.Kind == FolderKind && node.Name == DefaultFolder) {
                        levels.Push(new Level { Path = "", Left = node.Count, Default = true });
                        continue;
                    }
                    if (node.Name == "" || node.Name == "." || node.Name == ".."
                        || node.Name.IndexOfAny(new[] { '\\', '/', ':', '\0' }) >= 0) {
                        throw new PackedException("A packed file has a name no folder can hold: '" + node.Name + "'.");
                    }
                    if (node.Kind == FolderKind) {
                        levels.Push(new Level { Path = level.Path + node.Name + "/", Left = node.Count, Default = level.Default });
                    }
                    else if (node.Kind == FileKind) {
                        entries.Add(new Entry {
                            Path = level.Path + node.Name, Default = level.Default,
                            Offset = node.Offset, Size = node.Size, Stored = node.Stored
                        });
                    }
                    else throw new PackedException("The packed file table nests its main entry.");
                }
            }
            return entries;
        }

        IEnumerable<Node> Current(long start) {
            long position = start + 64;
            long offset = position + 16 + data.U32(position) - 12;
            yield return new Node { Name = "", Kind = MainKind, Count = data.U32(position + 12) };
            position += 15;
            while (true) {
                Node node = Named(ref position);
                if (node.Kind == FileKind) {
                    node.Offset = offset;
                    node.Size = data.U32(position + 2);
                    node.Stored = data.U32(position + 49);
                    position += 53;
                    offset += node.Stored;
                }
                else if (node.Kind == FolderKind) position += 25;
                else throw new PackedException("The table holds an entry of an unknown kind.");
                yield return node;
            }
        }

        IEnumerable<Node> Legacy(long start) {
            long position = start + 64;
            while (true) {
                long end = position + data.U32(position) + 4;
                Node node = Named(ref position);
                position = end;
                if (node.Kind == FileKind) {
                    node.Offset = end;
                    node.Size = data.U32(end - 47);
                    node.Stored = data.U32(end - 8);
                    position += node.Stored;
                }
                else if (node.Kind != FolderKind && node.Kind != MainKind) {
                    throw new PackedException("The table holds an entry of an unknown kind.");
                }
                yield return node;
            }
        }

        // The entry at position, with its child count, name and kind; position
        // moves to what follows them.
        Node Named(ref long position) {
            Node node = new Node { Count = data.U32(position + 12) };
            position += 16;
            byte[] text = data.UpTo(position, 2051);
            int end = 0;
            while (end + 1 < text.Length && (text[end] != 0 || text[end + 1] != 0)) end += 2;
            if (end + 1 >= text.Length) throw new PackedException("A packed file's name runs on too long.");
            if (end + 2 >= text.Length) throw new EndOfStreamException();
            node.Name = new UnicodeEncoding(false, false, true).GetString(text, 0, end);
            node.Kind = text[end + 2];
            position += end + 3;
            return node;
        }

        void Read(Entry entry, Action<byte[]> write) {
            long position = entry.Offset, end = entry.Offset + entry.Stored;
            if (entry.Size == entry.Stored) {
                while (position < end) {
                    byte[] bytes = data.Bytes(position, (int)Math.Min(Chunk, end - position));
                    write(bytes);
                    position += bytes.Length;
                }
                return;
            }
            long table = data.U32(position), written = 0;
            if (table > entry.Stored || table > int.MaxValue) {
                throw new PackedException(entry.Path + " decompresses to the wrong size.");
            }
            byte[] rows = data.Bytes(position + 8, (int)Math.Max(table - 8, 0));
            position += table;
            for (int row = 0; row + 4 <= rows.Length && position < end; row += 12) {
                long size = Math.Min(BitConverter.ToUInt32(rows, row), end - position);
                byte[] plain;
                try {
                    plain = Aplib.Depack(data.Bytes(position, checked((int)size)));
                }
                catch (InvalidDataException error) {
                    throw new PackedException(entry.Path + " can't be decompressed: " + error.Message);
                }
                position += size;
                written += plain.Length;
                write(plain);
            }
            if (written != entry.Size || position != end) {
                throw new PackedException(entry.Path + " decompresses to the wrong size.");
            }
        }

        // The original program.

        byte[] Program() {
            long[] header = null;
            byte[] tls = data.UpTo(enigma1.RawPointer, image.Wide ? 32 : 16);
            foreach (int[] offsets in Headers) {
                header = Header(offsets[image.Wide ? 0 : 1]);
                if (header != null) break;
            }
            if (header == null) {
                throw new PackedException("The exe's original program can't be restored: no known "
                    + "Enigma Virtual Box version wrote its header.");
            }
            if (enigma2.RawPointer < enigma1.RawPointer) {
                throw new PackedException("The exe's packer sections are out of order.");
            }
            long overlay = Math.Min(enigma2.RawPointer + enigma2.RawSize, data.Length);
            long kept = Math.Min(enigma1.RawPointer, data.Length);
            if (kept + data.Length - overlay > int.MaxValue) {
                throw new PackedException("The exe's original program is too big to restore.");
            }
            byte[] restored = new byte[kept + data.Length - overlay];
            data.Bytes(0, (int)kept).CopyTo(restored, 0);
            data.Bytes(overlay, (int)(data.Length - overlay)).CopyTo(restored, (int)kept);
            if (restored.Length < image.HeadersEnd) throw new PackedException("The exe's headers are cut short.");
            List<Section> sections = image.Sections.GetRange(0, image.Sections.Count - 2);
            Put(restored, image.Directory(Import), header[0], header[1]);
            Put(restored, image.Directory(Relocations), header[2], header[3]);
            restored[image.FileHeader + 2] = (byte)sections.Count;
            restored[image.FileHeader + 3] = (byte)(sections.Count >> 8);
            Array.Clear(restored, (int)enigma1.Header, 80);
            long address = data.U32(image.Directory(Exceptions)), size = data.U32(image.Directory(Exceptions) + 4);
            if (size != 0 && Outside(address)) {
                byte[] exceptions = OwnExceptions(address, size);
                long found = -1;
                if (exceptions.Length > 0) {
                    byte[] zeros = new byte[exceptions.Length];
                    found = Find(restored, sections.FindAll(delegate(Section s) { return s.Name == ".pdata"; }), zeros);
                    if (found < 0) found = Find(restored, sections, zeros);
                }
                if (found >= 0) exceptions.CopyTo(restored, (int)found);
                Put(restored, image.Directory(Exceptions), found < 0 ? 0 : image.Rva(found, sections), found < 0 ? 0 : exceptions.Length);
            }
            long tlsAt = -1;
            if (Array.Exists(tls, delegate(byte value) { return value != 0; })) {
                byte[] pattern = new byte[12];
                Array.Copy(tls, pattern, 12);
                tlsAt = Find(restored, sections, pattern);
            }
            Put(restored, image.Directory(Tls), tlsAt < 0 ? 0 : image.Rva(tlsAt, sections), tlsAt < 0 ? 0 : image.Wide ? 40 : 24);
            return restored;
        }

        // The import and relocation directories a header with its import
        // directory at offset holds, or null when that doesn't read as one.
        long[] Header(int offset) {
            try {
                long at = enigma1.RawPointer + offset;
                long[] found = { data.U32(at), data.U32(at + 4), data.U32(at + 8), data.U32(at + 12) };
                return ImportsRead(found[0], found[1]) && !(found[3] != 0 && Outside(found[2])) ? found : null;
            }
            catch (EndOfStreamException) { return null; }
        }

        bool Outside(long rva) {
            Section section = image.SectionAt(rva);
            return section == null || section.Name.StartsWith(".enigma", StringComparison.Ordinal);
        }

        bool ImportsRead(long rva, long size) {
            if (size < 20 || Outside(rva)) return false;
            long nameRva = data.U32(image.Offset(rva) + 12);
            if (Outside(nameRva)) return false;
            byte[] text = data.UpTo(image.Offset(nameRva), 256);
            int length = Array.IndexOf(text, (byte)0);
            if (length < 0) length = text.Length;
            if (length == 0 || length >= 256 || Array.IndexOf(text, (byte)'.', 0, length) < 0) return false;
            for (int i = 0; i < length; i++) if (text[i] <= 32 || text[i] >= 127) return false;
            return true;
        }

        byte[] OwnExceptions(long rva, long size) {
            if (image.SectionAt(rva) == null) return new byte[0];
            int width = image.Wide ? 12 : 20, end = 0;
            byte[] table = data.UpTo(image.Offset(rva), (int)Math.Min(size, int.MaxValue));
            while (end + width <= table.Length) {
                Section section = image.SectionAt(BitConverter.ToUInt32(table, end));
                if (section == null || section.Name.Contains(".enigma")) break;
                end += width;
            }
            Array.Resize(ref table, end);
            return table;
        }

        static void Put(byte[] bytes, int at, long first, long second) {
            BitConverter.GetBytes((uint)first).CopyTo(bytes, at);
            BitConverter.GetBytes((uint)second).CopyTo(bytes, at + 4);
        }

        // Where the first of sections, in order, whose file data holds
        // pattern has it, or -1.
        static long Find(byte[] bytes, List<Section> sections, byte[] pattern) {
            foreach (Section section in sections) {
                long end = Math.Min(section.RawPointer + section.RawSize, bytes.Length);
                long found = Source.IndexOf(bytes, section.RawPointer, end, pattern);
                if (found >= 0) return found;
            }
            return -1;
        }
    }

    sealed class Section {
        public long Header, VirtualSize, VirtualAddress, RawSize, RawPointer, Next = -1;
        public string Name;
    }

    // A Windows program's headers, from its first bytes and its size.
    sealed class Image {
        public readonly bool Wide;
        public readonly int FileHeader;
        public readonly List<Section> Sections = new List<Section>();
        readonly long size, sectionAlignment, fileAlignment;
        readonly int directories;

        public Image(byte[] head, long size) {
            this.size = size;
            try {
                int nt = BitConverter.ToInt32(head, 0x3C);
                if (head[0] != 'M' || head[1] != 'Z' || nt < 0 || BitConverter.ToUInt32(head, nt) != 0x4550) {
                    throw new PackedException("The file is not a Windows program.");
                }
                FileHeader = nt + 4;
                int optional = FileHeader + 20, magic = BitConverter.ToUInt16(head, optional);
                if (magic != 0x10B && magic != 0x20B) throw new PackedException("The file is not a Windows program.");
                Wide = magic == 0x20B;
                sectionAlignment = BitConverter.ToUInt32(head, optional + 32);
                fileAlignment = BitConverter.ToUInt32(head, optional + 36);
                directories = optional + (Wide ? 112 : 96);
                int table = optional + BitConverter.ToUInt16(head, FileHeader + 16);
                int count = BitConverter.ToUInt16(head, FileHeader + 2);
                for (int at = table; at < table + count * 40; at += 40) {
                    StringBuilder name = new StringBuilder();
                    for (int i = 0; i < 8; i++) name.Append((char)head[at + i]);
                    Sections.Add(new Section {
                        Header = at,
                        Name = name.ToString().TrimEnd('\0'),
                        VirtualSize = BitConverter.ToUInt32(head, at + 8),
                        VirtualAddress = BitConverter.ToUInt32(head, at + 12),
                        RawSize = BitConverter.ToUInt32(head, at + 16),
                        RawPointer = BitConverter.ToUInt32(head, at + 20)
                    });
                    BitConverter.ToUInt32(head, at + 36); // The whole header is there.
                }
            }
            catch (ArgumentException) { throw new PackedException("The file's headers are cut short."); }
            catch (IndexOutOfRangeException) { throw new PackedException("The file's headers are cut short."); }
            // In address order, equal ones as they came.
            List<Section> ordered = new List<Section>();
            foreach (Section section in Sections) {
                int place = ordered.Count;
                while (place > 0 && ordered[place - 1].VirtualAddress > section.VirtualAddress) place--;
                ordered.Insert(place, section);
            }
            for (int i = 0; i + 1 < ordered.Count; i++) ordered[i].Next = ordered[i + 1].VirtualAddress;
        }

        public bool Packed {
            get {
                int count = Sections.Count;
                return count >= 2 && Sections[count - 2].Name == ".enigma1" && Sections[count - 1].Name == ".enigma2";
            }
        }

        public long HeadersEnd { get { return Sections[Sections.Count - 1].Header + 40; } }

        public int Directory(int index) { return directories + index * 8; }

        long FileAligned(long value) {
            return fileAlignment < 0x200 ? value : value / 0x200 * 0x200;
        }

        long SectionAligned(long value) {
            long alignment = sectionAlignment >= 0x1000 ? sectionAlignment : fileAlignment;
            return alignment == 0 ? value : value / alignment * alignment;
        }

        public Section SectionAt(long rva) {
            foreach (Section section in Sections) {
                long length = size - FileAligned(section.RawPointer) < section.RawSize
                    ? section.VirtualSize : Math.Max(section.RawSize, section.VirtualSize);
                long start = SectionAligned(section.VirtualAddress);
                if (section.Next > section.VirtualAddress && start + length > section.Next) length = section.Next - start;
                if (start <= rva && rva < start + length) return section;
            }
            return null;
        }

        // The file offset of an address SectionAt finds.
        public long Offset(long rva) {
            Section section = SectionAt(rva);
            return rva - SectionAligned(section.VirtualAddress) + FileAligned(section.RawPointer);
        }

        public long Rva(long offset, List<Section> sections) {
            foreach (Section section in sections) {
                long start = FileAligned(section.RawPointer);
                if (start <= offset && offset < start + section.RawSize) {
                    return offset - start + SectionAligned(section.VirtualAddress);
                }
            }
            throw new PackedException("The restored program's layout is inconsistent.");
        }
    }

    // A file read by offset, never whole: a packed game can be gigabytes.
    sealed class Source : IDisposable {
        readonly FileStream stream;
        public readonly long Length;

        public Source(string path) {
            stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete, 1 << 16);
            Length = stream.Length;
        }

        public void Dispose() { stream.Dispose(); }

        // The count bytes at offset at, fewer where the file ends.
        public byte[] UpTo(long at, int count) {
            if (at < 0 || at > Length) throw new EndOfStreamException();
            byte[] bytes = new byte[Math.Min(count, Length - at)];
            stream.Seek(at, SeekOrigin.Begin);
            for (int read = 0; read < bytes.Length; ) {
                int got = stream.Read(bytes, read, bytes.Length - read);
                if (got == 0) throw new EndOfStreamException();
                read += got;
            }
            return bytes;
        }

        public byte[] Bytes(long at, int count) {
            byte[] bytes = UpTo(at, count);
            if (bytes.Length < count) throw new EndOfStreamException();
            return bytes;
        }

        public long U32(long at) { return BitConverter.ToUInt32(Bytes(at, 4), 0); }

        // Where the first pattern at or after from is, or -1.
        public long Find(byte[] pattern, long from) {
            const int step = 1 << 20;
            for (long at = from; at < Length; at += step) {
                byte[] bytes = UpTo(at, step + pattern.Length - 1);
                long found = IndexOf(bytes, 0, bytes.Length, pattern);
                if (found >= 0) return at + found;
            }
            return -1;
        }

        // A mismatch at a pattern of one repeated byte, such as zeros, rules
        // out every start up to it, so long runs are searched once.
        public static long IndexOf(byte[] bytes, long start, long end, byte[] pattern) {
            bool repeated = Array.TrueForAll(pattern, delegate(byte value) { return value == pattern[0]; });
            for (long at = start; at + pattern.Length <= end; at++) {
                int same = 0;
                while (same < pattern.Length && bytes[at + same] == pattern[same]) same++;
                if (same == pattern.Length) return at;
                if (repeated) at += same;
            }
            return -1;
        }
    }

    static class Aplib {
        // The bytes source decompresses to; InvalidDataException when it
        // ends early or refers back before its start.
        public static byte[] Depack(byte[] source) {
            if (source.Length >= 24 && source[0] == 'A' && source[1] == 'P' && source[2] == '3' && source[3] == '2') {
                long header = BitConverter.ToUInt32(source, 4), packed = BitConverter.ToUInt32(source, 8);
                long from = Math.Min(header, source.Length);
                byte[] inner = new byte[Math.Min(packed, source.Length - from)];
                Array.Copy(source, from, inner, 0, inner.Length);
                source = inner;
            }
            if (source.Length == 0) return source;
            try {
                return new Reader(source).Run();
            }
            catch (IndexOutOfRangeException) { throw new InvalidDataException("The compressed data ends early."); }
        }

        sealed class Reader {
            readonly byte[] data;
            byte[] output = new byte[1 << 16];
            int position, tag, bits, length;

            public Reader(byte[] data) { this.data = data; }

            int Bit() {
                if (bits == 0) {
                    tag = data[position++];
                    bits = 8;
                }
                return tag >> --bits & 1;
            }

            long Gamma() {
                long value = 1;
                do {
                    value = (value << 1) + Bit();
                    if (value > int.MaxValue) throw new InvalidDataException("The compressed data is damaged.");
                } while (Bit() != 0);
                return value;
            }

            void Put(byte value) {
                if (length == output.Length) Array.Resize(ref output, checked(length * 2));
                output[length++] = value;
            }

            void Copy(long offset, long count) {
                if (offset <= 0 || offset > length) {
                    throw new InvalidDataException("The compressed data refers back before its start.");
                }
                while (count-- > 0) Put(output[length - offset]);
            }

            public byte[] Run() {
                long last = 0;
                // Whether the code before was a match, which changes what
                // offset 2 means.
                bool matched = false;
                Put(data[position++]);
                while (true) {
                    if (Bit() == 0) {
                        Put(data[position++]);
                        matched = false;
                    }
                    else if (Bit() == 0) {
                        long offset = Gamma();
                        if (!matched && offset == 2) Copy(last, Gamma());
                        else {
                            offset = (offset - (matched ? 2 : 3) << 8) + data[position++];
                            long count = Gamma();
                            if (offset >= 32000) count++;
                            if (offset >= 1280) count++;
                            if (offset < 128) count += 2;
                            Copy(offset, count);
                            last = offset;
                        }
                        matched = true;
                    }
                    else if (Bit() == 0) {
                        int value = data[position++];
                        if (value >> 1 == 0) {
                            Array.Resize(ref output, length);
                            return output;
                        }
                        Copy(value >> 1, 2 + (value & 1));
                        last = value >> 1;
                        matched = true;
                    }
                    else {
                        int offset = 0;
                        for (int i = 0; i < 4; i++) offset = (offset << 1) + Bit();
                        if (offset == 0) Put(0);
                        else Copy(offset, 1);
                        matched = false;
                    }
                }
            }
        }
    }
}
