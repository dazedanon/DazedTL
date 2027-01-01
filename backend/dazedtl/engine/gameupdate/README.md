# Apply Patch
1. Click Code
2. Click Download ZIP
3. Extract to game folder and Replace All.
4. If the game still isn't translated, run GameUpdate (below) once. Some games keep their files packed inside `Game.exe`, and GameUpdate unpacks them.

## Future Patching
Run **`GameUpdate.bat`** (Windows) or **`GameUpdate_linux.sh`** (Linux) from the game folder to auto patch.

If the game warns at startup that a newer patch is available, close it and run GameUpdate, or patch manually from the link in the warning.
After patching manually, reopen the game and choose **I installed this update manually**.

# Troubleshooting
**GameUpdate.bat doesn't update and closes immediately**
1. Make sure your path doesn't contain any Japanese characters or lots of whitespace.
2. Make sure you actually have permissions in the folder.
3. GameUpdate only needs internet access to this public repository; no account is required.
4. On Linux, if GameUpdate says Git or Python is not installed, install it as it says, then run GameUpdate again.
