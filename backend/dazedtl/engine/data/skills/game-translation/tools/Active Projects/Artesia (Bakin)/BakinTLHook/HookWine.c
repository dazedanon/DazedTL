// The Proton/Wine counterpart of Hook.cs. Wine's Mono ignores the
// appDomainManagerAssembly that runs Hook.cs on Windows, so there this native
// DLL applies the patch instead.
//
// How it is loaded: the first thing bakinplayer.exe does is P/Invoke
// nvapi64.dll from common.dll (the usual trick to wake the discrete GPU), and
// data\common.dll.config maps that name to this DLL. Only Mono reads a
// <dllmap>; .NET Framework ignores the file, so nothing here runs on Windows.
// The P/Invoke then fails to find its entry point, which the engine expects.
//
// What it does, before the engine reads the project or creates a window:
// - copies data\translation\ over the temp folder the launcher unpacked, read
//   from /TMP="<data>"|"<launcher>"|"<temp>"|<ver> on the command line, after
//   removing the unpacked maps when the patch ships its own, as Hook.cs does;
// - declares the process DPI aware. With the prefix above 96 DPI Wine scales
//   the windows of unaware processes, and Bakin's OpenGL surface then stays
//   256x256 in a corner of a black window (untranslated game too);
// - sets the player's own language to English, as Hook.cs does, and has its
//   menu bar renamed when its window is made (see english_menu below).
// Only kernel32/user32 calls, so it is safe inside DllMain.
#include <windows.h>

#define CAP 1024

// The next |-separated field of the command line, without its quotes.
static int field(const wchar_t **p, wchar_t *out) {
    int n = 0;
    for (; **p && **p != L'|'; (*p)++)
        if (**p != L'"' && n < CAP - 1) out[n++] = **p;
    out[n] = 0;
    if (**p) (*p)++;
    return n;
}

static int failed;

// Whether a\b fits a path buffer; wsprintfW would cut it short without a word.
static int fits(const wchar_t *a, const wchar_t *b) {
    return lstrlenW(a) + 1 + lstrlenW(b) < CAP;
}

static int overlay(const wchar_t *src, const wchar_t *dst) {
    wchar_t s[CAP], d[CAP];
    WIN32_FIND_DATAW fd;
    int n = 0;
    if (!fits(src, L"*")) { failed++; return 0; }
    wsprintfW(s, L"%s\\*", src);
    HANDLE h = FindFirstFileW(s, &fd);
    if (h == INVALID_HANDLE_VALUE) return 0;
    CreateDirectoryW(dst, NULL);
    do {
        if (!lstrcmpW(fd.cFileName, L".") || !lstrcmpW(fd.cFileName, L"..")) continue;
        if (!fits(src, fd.cFileName) || !fits(dst, fd.cFileName)) { failed++; continue; }
        wsprintfW(s, L"%s\\%s", src, fd.cFileName);
        wsprintfW(d, L"%s\\%s", dst, fd.cFileName);
        if (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) n += overlay(s, d);
        else if (CopyFileW(s, d, FALSE)) n++;
        else failed++;
    } while (FindNextFileW(h, &fd));
    FindClose(h);
    return n;
}

// Translated map names change the map file names, so a shipped map set
// replaces the unpacked one wholesale rather than merging into it.
static void clear_maps(const wchar_t *src, const wchar_t *dst) {
    wchar_t maps[CAP], s[CAP];
    WIN32_FIND_DATAW fd;
    if (!fits(src, L"map") || !fits(dst, L"map")) { failed++; return; }
    wsprintfW(s, L"%s\\map", src);
    if (GetFileAttributesW(s) == INVALID_FILE_ATTRIBUTES) return;
    wsprintfW(maps, L"%s\\map", dst);
    if (!fits(maps, L"*.rbr")) { failed++; return; }
    wsprintfW(s, L"%s\\*.rbr", maps);
    HANDLE h = FindFirstFileW(s, &fd);
    if (h == INVALID_HANDLE_VALUE) return;
    do {
        if (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) continue;
        if (!fits(maps, fd.cFileName)) { failed++; continue; }
        wsprintfW(s, L"%s\\%s", maps, fd.cFileName);
        if (!DeleteFileW(s)) failed++;
    } while (FindNextFileW(h, &fd));
    FindClose(h);
}

// The player has its window menus and its own messages in Japanese and in
// English, and picks by <data>\settings.dat, or without it by the system's
// display language: Japanese in a prefix run with a Japanese locale, as is
// usual for Japanese games. It reads the file after this hook and writes it
// again on exit, so a "ja" left by an earlier run never sticks.
static void english(const wchar_t *data) {
    wchar_t path[CAP];
    DWORD done = 0;
    if (!fits(data, L"settings.dat")) { failed++; return; }
    wsprintfW(path, L"%s\\settings.dat", data);
    HANDLE f = CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (f == INVALID_HANDLE_VALUE) { failed++; return; }
    if (!WriteFile(f, "en", 2, &done, NULL) || done != 2) failed++;
    CloseHandle(f);
}

// The menu bar needs more under Wine. The player asks Windows for the English
// copy of its menu with SetThreadUILanguage, of which Wine has only a stub:
// Wine picks a resource's language by the locale the prefix runs with, so in a
// Japanese prefix the bar stays Japanese whatever settings.dat says. So the
// menu the player loaded is renamed in place when it creates its window: the
// engine library that holds the menu has it in both languages, and every item
// that reads as an item of the Japanese copy gets the text the English copy
// has in that place. The player keeps its handle, and what it adds to the menu
// or removes from it later is not touched.
#define LABEL 128
static const wchar_t *const MENUS[] = { L"kmyWindowsCommon.dll", L"kmyCore.dll" };
static HHOOK hook;

static int label(HMENU menu, int i, wchar_t *out) {
    return GetMenuStringW(menu, i, out, LABEL, MF_BYPOSITION);
}

// Gives every item of menu that reads `from` the text `to`, in its submenus too.
static void retitle(HMENU menu, const wchar_t *from, wchar_t *to) {
    static MENUITEMINFOW info;
    wchar_t s[LABEL];
    for (int i = GetMenuItemCount(menu) - 1; i >= 0; i--) {
        HMENU sub = GetSubMenu(menu, i);
        if (label(menu, i, s) && !lstrcmpW(s, from)) {
            info.cbSize = sizeof info;
            info.fMask = MIIM_STRING;
            info.dwTypeData = to;
            SetMenuItemInfoW(menu, i, TRUE, &info);
        }
        if (sub) retitle(sub, from, to);
    }
}

// Walks the two copies together, renaming menu by each pair of labels that differ.
static void pairs(HMENU menu, HMENU ja, HMENU en) {
    wchar_t a[LABEL], b[LABEL];
    int n = GetMenuItemCount(ja);
    if (n != GetMenuItemCount(en)) return;
    for (int i = 0; i < n; i++) {
        HMENU sa = GetSubMenu(ja, i), sb = GetSubMenu(en, i);
        if (label(ja, i, a) && label(en, i, b) && lstrcmpW(a, b)) retitle(menu, a, b);
        if (sa && sb) pairs(menu, sa, sb);
    }
}

// A menu resource in one language, or in that language's neutral form.
static HMENU copy(HMODULE module, const wchar_t *name, WORD language) {
    HRSRC found = FindResourceExW(module, (const wchar_t *)RT_MENU, name, language);
    HGLOBAL loaded = found ? LoadResource(module, found) : NULL;
    return loaded ? LoadMenuIndirectW(LockResource(loaded)) : NULL;
}

static BOOL CALLBACK each_menu(HMODULE module, const wchar_t *type, wchar_t *name, LONG_PTR menu) {
    (void)type;
    HMENU ja = copy(module, name, MAKELANGID(LANG_JAPANESE, SUBLANG_JAPANESE_JAPAN));
    HMENU en = copy(module, name, MAKELANGID(LANG_ENGLISH, SUBLANG_ENGLISH_US));
    if (ja && en) pairs((HMENU)menu, ja, en);
    if (ja) DestroyMenu(ja);
    if (en) DestroyMenu(en);
    return TRUE;
}

// The player's window is the first one this thread makes with a menu.
static LRESULT CALLBACK created(int code, WPARAM w, LPARAM l) {
    if (code == HCBT_CREATEWND) {
        const CREATESTRUCTW *made = ((const CBT_CREATEWNDW *)l)->lpcs;
        if (!(made->style & WS_CHILD) && made->hMenu && IsMenu(made->hMenu)) {
            for (unsigned i = 0; i < sizeof MENUS / sizeof *MENUS; i++) {
                HMODULE module = GetModuleHandleW(MENUS[i]);
                if (module) EnumResourceNamesW(module, (const wchar_t *)RT_MENU, each_menu, (LONG_PTR)made->hMenu);
            }
            UnhookWindowsHookEx(hook);
            hook = NULL;
        }
    }
    return CallNextHookEx(NULL, code, w, l);
}

// Watches this thread, the player's main one, for that window. The DLL is
// pinned first: Mono does not promise to keep a library loaded whose entry
// point it did not find, and the watch calls into it later.
static void english_menu(void) {
    HMODULE self;
    if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_PIN | GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS,
                            (const wchar_t *)(void *)created, &self)) { failed++; return; }
    hook = SetWindowsHookExW(WH_CBT, created, NULL, GetCurrentThreadId());
    if (!hook) failed++;
}

// Left in %TEMP%: nothing that fails here could be seen.
static void note(int copied) {
    wchar_t path[MAX_PATH + 32];
    char msg[64];
    DWORD done, len = GetTempPathW(MAX_PATH, path);
    if (!len || len > MAX_PATH) return;
    lstrcatW(path, L"bakin_translation_hook.txt");
    HANDLE f = CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, 0, NULL);
    if (f == INVALID_HANDLE_VALUE) return;
    WriteFile(f, msg, wsprintfA(msg, "copied %d files, %d failed", copied, failed), &done, NULL);
    CloseHandle(f);
}

static void apply(void) {
    static wchar_t data[CAP], launcher[CAP], temp[CAP], src[CAP];
    const wchar_t *c = GetCommandLineW();
    while (*c && CompareStringOrdinal(c, 5, L"/TMP=", 5, FALSE) != CSTR_EQUAL) c++;
    if (!*c) return;
    c += 5;
    if (!field(&c, data) || !field(&c, launcher) || !field(&c, temp)) return;
    if (!fits(data, L"translation")) return;
    wsprintfW(src, L"%s\\translation", data);
    if (GetFileAttributesW(src) == INVALID_FILE_ATTRIBUTES) return;
    if (GetFileAttributesW(temp) == INVALID_FILE_ATTRIBUTES) return;
    clear_maps(src, temp);
    int copied = overlay(src, temp);
    english(data);
    english_menu();
    note(copied);
}

BOOL WINAPI DllMain(HINSTANCE self, DWORD why, LPVOID reserved) {
    (void)reserved;
    if (why == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(self);
        SetProcessDPIAware();
        apply();
    }
    return TRUE;
}
