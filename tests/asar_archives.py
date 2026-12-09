"""Writes Electron ASAR archives as the asar tool packs them, for the tests
of the census and of engine detection."""

import json
import struct


def asar(files):
    """An ASAR archive holding *files*, {name: bytes}."""
    header = {"files": {}}
    body, offset = b"", 0
    for name, data in files.items():
        node = header
        *folders, leaf = name.split("/")
        for folder in folders:
            node = node["files"].setdefault(folder, {"files": {}})
        node["files"][leaf] = {"offset": str(offset), "size": len(data)}
        body += data
        offset += len(data)
    raw = json.dumps(header).encode()
    pickle = struct.pack("<II", len(raw) + 4, len(raw)) + raw
    return struct.pack("<II", 4, len(pickle)) + pickle + body
