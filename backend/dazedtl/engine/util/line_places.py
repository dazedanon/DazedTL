"""Where each line a module sends sits in the file its run read it from.

A run's records name a request's lines by their text, which a file may hold
many times, so they cannot say which of the file's lines a request left. A
module therefore names each line it sends by its place in the file as the
run opened it: a JSON pointer (util/rpgmaker_qa_preflight `pointer`) to the
value the line was read from, of a text block the first of its rows. The
places ride beside the lines to the run's records (`translateAI`'s
``line_places``) and never into a request. A speaker's name, which a module
sends once for the many messages that show it, has no place of its own: it
is sent with None for one and told by its text. Text read from a command by
a pattern, such as a plugin command's argument, is named by its command.

Translation writes a message over fewer or more rows than it read, so a
place is not counted at the time a line is sent: the lists and dicts of a
document are numbered once, as it is opened (:class:`Places`), and a line
names the one holding it. A list or dict made after that has no place.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any, Iterator

from util.rpgmaker_qa_preflight import pointer


class Places:
    """The path of each list and dict of a document as it was opened."""

    def __init__(self, document: Any):
        # id -> (node, the id of the list or dict holding it, its key
        # there); the node is held so its id stays its own.
        self._held: dict[int, tuple[Any, int | None, Any]] = {}
        self._held[id(document)] = (document, None, None)
        pending = [document]
        while pending:
            node = pending.pop()
            children = node.items() if isinstance(node, dict) else enumerate(node)
            for key, child in children:
                if isinstance(child, (dict, list)):
                    self._held[id(child)] = (child, id(node), key)
                    pending.append(child)

    def of(self, node: Any, *path: Any) -> str | None:
        """The pointer to the value at *path* below *node*, a list or dict
        of the document, or None for one it did not open with."""
        found = self._held.get(id(node))
        if found is None or found[0] is not node:
            return None
        above = []
        while found[1] is not None:
            above.append(found[2])
            found = self._held[found[1]]
        return pointer((*reversed(above), *path))


class Open:
    """The places of the documents a run has open, from any thread."""

    def __init__(self):
        self._open: list[Places] = []
        self._lock = threading.Lock()

    @contextmanager
    def opened(self, document: Any) -> Iterator[None]:
        places = Places(document)
        with self._lock:
            self._open.append(places)
        try:
            yield
        finally:
            with self._lock:
                self._open.remove(places)

    def of(self, node: Any, *path: Any) -> str | None:
        """The pointer to the value at *path* below *node*, a list or dict
        of an open document, or None."""
        for places in tuple(self._open):
            found = places.of(node, *path)
            if found is not None:
                return found
        return None
