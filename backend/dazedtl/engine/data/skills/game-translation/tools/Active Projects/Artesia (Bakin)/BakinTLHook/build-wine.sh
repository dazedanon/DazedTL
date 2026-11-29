#!/bin/bash
# Build BakinTranslationHookWine.dll (needs mingw-w64; no timestamp, so the same compiler rebuilds it identically).
cd "$(dirname "$0")" || exit 1
exec x86_64-w64-mingw32-gcc -O2 -s -shared -nostdlib -Wall -Wextra -Werror -o BakinTranslationHookWine.dll HookWine.c \
  -lgcc -lkernel32 -luser32 -Wl,--entry,DllMain -Wl,--no-insert-timestamp
