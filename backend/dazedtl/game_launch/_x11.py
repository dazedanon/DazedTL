"""Windows on an X11 display, read through libX11.

A window is taken by its own id, so its picture is its own whatever is in
front of it: where a compositor keeps each window's picture apart, as
Xwayland and every composited desktop do, the picture is read as it is, and
where none does the window is raised first, since X then holds only what the
screen shows.
"""

import ctypes
import ctypes.util
import os
import time

from PIL import Image

from ._model import CannotLook, Window

_SUCCESS = 0
_VIEWABLE = 2
_ICONIC = 3
_INPUT_OUTPUT = 1
_ANY_PROPERTY = 0
_Z_PIXMAP = 2
_ALL_PLANES = ctypes.c_ulong(~0)
_CLIENT_MESSAGE = 33
# A game's window is larger than the helper windows toolkits map beside it.
_SMALLEST = 32


class _Attributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("border_width", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("visual", ctypes.c_void_p),
        ("root", ctypes.c_ulong),
        ("window_class", ctypes.c_int),
        ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int),
        ("colormap", ctypes.c_ulong),
        ("map_installed", ctypes.c_int),
        ("map_state", ctypes.c_int),
        ("all_event_masks", ctypes.c_long),
        ("your_event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int),
        ("screen", ctypes.c_void_p),
    ]


class _Picture(ctypes.Structure):
    pass


_Picture._fields_ = [
    ("width", ctypes.c_int),
    ("height", ctypes.c_int),
    ("xoffset", ctypes.c_int),
    ("format", ctypes.c_int),
    ("data", ctypes.POINTER(ctypes.c_char)),
    ("byte_order", ctypes.c_int),
    ("bitmap_unit", ctypes.c_int),
    ("bitmap_bit_order", ctypes.c_int),
    ("bitmap_pad", ctypes.c_int),
    ("depth", ctypes.c_int),
    ("bytes_per_line", ctypes.c_int),
    ("bits_per_pixel", ctypes.c_int),
    ("red_mask", ctypes.c_ulong),
    ("green_mask", ctypes.c_ulong),
    ("blue_mask", ctypes.c_ulong),
    ("obdata", ctypes.c_void_p),
    ("create_image", ctypes.c_void_p),
    ("destroy_image", ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(_Picture))),
]


class _Message(ctypes.Structure):
    """XClientMessageEvent, padded to the size of an XEvent."""

    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("message_type", ctypes.c_ulong),
        ("format", ctypes.c_int),
        ("data", ctypes.c_long * 5),
        ("padding", ctypes.c_long * 12),
    ]


_ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
_LOST_HANDLER = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)


@_ERROR_HANDLER
def _ignore(_display, _event):
    # Xlib's own handler ends the process on any error, such as a window
    # that closed between being listed and being read.
    return 0


@_LOST_HANDLER
def _lost(_display, _data):
    # Xlib ends the process once the server is gone, as a hidden display
    # that ended is; returning leaves every later call on it empty.
    return None


def _library():
    try:
        lib = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
    except OSError:
        raise CannotLook("the X11 library (libX11) is not installed") from None
    window, atom, pointer = ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p
    signatures = {
        "XOpenDisplay": (pointer, [ctypes.c_char_p]),
        "XCloseDisplay": (ctypes.c_int, [pointer]),
        "XDefaultRootWindow": (window, [pointer]),
        "XDefaultScreen": (ctypes.c_int, [pointer]),
        "XInternAtom": (atom, [pointer, ctypes.c_char_p, ctypes.c_int]),
        "XGetSelectionOwner": (window, [pointer, atom]),
        "XQueryExtension": (
            ctypes.c_int,
            [pointer, ctypes.c_char_p] + [ctypes.POINTER(ctypes.c_int)] * 3,
        ),
        "XGetWindowProperty": (
            ctypes.c_int,
            [pointer, window, atom, ctypes.c_long, ctypes.c_long, ctypes.c_int, atom]
            + [
                ctypes.POINTER(atom),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_ulong),
                ctypes.POINTER(ctypes.c_ulong),
                ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)),
            ],
        ),
        "XQueryTree": (
            ctypes.c_int,
            [pointer, window, ctypes.POINTER(window), ctypes.POINTER(window)]
            + [ctypes.POINTER(ctypes.POINTER(window)), ctypes.POINTER(ctypes.c_uint)],
        ),
        "XGetWindowAttributes": (
            ctypes.c_int,
            [pointer, window, ctypes.POINTER(_Attributes)],
        ),
        "XGetImage": (
            ctypes.POINTER(_Picture),
            [pointer, window, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
            + [ctypes.c_ulong, ctypes.c_int],
        ),
        "XRaiseWindow": (ctypes.c_int, [pointer, window]),
        "XSendEvent": (
            ctypes.c_int,
            [pointer, window, ctypes.c_int, ctypes.c_long, ctypes.POINTER(_Message)],
        ),
        "XSync": (ctypes.c_int, [pointer, ctypes.c_int]),
        "XFree": (ctypes.c_int, [pointer]),
        "XSetErrorHandler": (pointer, [_ERROR_HANDLER]),
    }
    for name, (result, arguments) in signatures.items():
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments
    # libX11 1.7 and later let a lost server leave the process running.
    lost = getattr(lib, "XSetIOErrorExitHandler", None)
    if lost is not None:
        lost.restype, lost.argtypes = pointer, [pointer, _LOST_HANDLER, pointer]
    return lib


class X11:
    """The windows of the X display *name*, else of the one DISPLAY names."""

    name = "X11"

    def __init__(self, name=None):
        self.lib = _library()
        self.lib.XSetErrorHandler(_ignore)
        self.display = self.lib.XOpenDisplay(name.encode() if name else None)
        if not self.display:
            raise CannotLook(
                "the display " + (name or os.environ.get("DISPLAY") or "(none)") + " "
                "cannot be reached"
            )
        if hasattr(self.lib, "XSetIOErrorExitHandler"):
            self.lib.XSetIOErrorExitHandler(self.display, _lost, None)
        self.root = self.lib.XDefaultRootWindow(self.display)
        unused = ctypes.c_int()
        xwayland = self.lib.XQueryExtension(
            self.display, b"XWAYLAND", unused, unused, unused
        )
        manager = self._atom(
            "_NET_WM_CM_S" + str(self.lib.XDefaultScreen(self.display))
        )
        # Whether each window's picture is kept apart from the screen's.
        self.composited = bool(
            xwayland or self.lib.XGetSelectionOwner(self.display, manager)
        )

    def close(self):
        if self.display:
            self.lib.XCloseDisplay(self.display)
            self.display = None

    def _atom(self, name):
        return self.lib.XInternAtom(self.display, name.encode(), 0)

    def _property(self, window, name, length=4096):
        """A window property's raw value as (format, items, bytes), or None."""
        kind, form = ctypes.c_ulong(), ctypes.c_int()
        items, left = ctypes.c_ulong(), ctypes.c_ulong()
        data = ctypes.POINTER(ctypes.c_ubyte)()
        status = self.lib.XGetWindowProperty(
            self.display,
            window,
            self._atom(name),
            0,
            length,
            0,
            _ANY_PROPERTY,
            kind,
            form,
            items,
            left,
            data,
        )
        if status != _SUCCESS or not data:
            return None
        try:
            # Xlib hands 32-bit items over as C longs.
            width = {8: 1, 16: 2, 32: ctypes.sizeof(ctypes.c_long)}.get(form.value)
            if not width or not items.value:
                return None
            return form.value, items.value, ctypes.string_at(data, width * items.value)
        finally:
            self.lib.XFree(data)

    def _numbers(self, window, name):
        value = self._property(window, name)
        if not value or value[0] != 32:
            return []
        size = ctypes.sizeof(ctypes.c_long)
        return [
            int.from_bytes(value[2][at : at + size], "little") & 0xFFFFFFFF
            for at in range(0, len(value[2]), size)
        ]

    def _text(self, window):
        for name, encoding in (("_NET_WM_NAME", "utf-8"), ("WM_NAME", "latin-1")):
            value = self._property(window, name)
            if value and value[0] == 8:
                return value[2].decode(encoding, "replace")
        return ""

    def _children(self, window):
        root, parent = ctypes.c_ulong(), ctypes.c_ulong()
        children, count = ctypes.POINTER(ctypes.c_ulong)(), ctypes.c_uint()
        if not self.lib.XQueryTree(self.display, window, root, parent, children, count):
            return []
        try:
            return [children[index] for index in range(count.value)]
        finally:
            if children:
                self.lib.XFree(children)

    def windows(self, pids):
        """The viewable top-level windows of the processes *pids*."""
        # A window manager lists its clients; without one, as on a bare
        # server, each is a child of the root.
        candidates = dict.fromkeys(
            [*self._numbers(self.root, "_NET_CLIENT_LIST"), *self._children(self.root)]
        )
        found = []
        for window in candidates:
            owner = self._numbers(window, "_NET_WM_PID")
            if not owner or owner[0] not in pids:
                continue
            attributes = _Attributes()
            if not self.lib.XGetWindowAttributes(self.display, window, attributes):
                continue
            # A minimized window is marked hidden, and unmapped by window
            # managers that keep X11's own way; every window is marked
            # hidden too while the screen is off or locked. None is drawn
            # anywhere.
            hidden = self._atom("_NET_WM_STATE_HIDDEN") in self._numbers(
                window, "_NET_WM_STATE"
            ) or self._numbers(window, "WM_STATE")[:1] == [_ICONIC]
            if (
                (attributes.map_state != _VIEWABLE and not hidden)
                or attributes.window_class != _INPUT_OUTPUT
                or min(attributes.width, attributes.height) < _SMALLEST
            ):
                continue
            found.append(
                Window(
                    key=("x11", window),
                    pid=owner[0],
                    caption=self._text(window),
                    width=attributes.width,
                    height=attributes.height,
                    hidden=hidden,
                )
            )
        return found

    def picture(self, window):
        """The window's own picture, or None when X cannot give it."""
        identity = window.key[1]
        if not self.composited:
            self.lib.XRaiseWindow(self.display, identity)
            self.lib.XSync(self.display, 0)
            # The window draws what was covered before it is read.
            time.sleep(0.2)
        attributes = _Attributes()
        if (
            not self.lib.XGetWindowAttributes(self.display, identity, attributes)
            or attributes.map_state != _VIEWABLE
        ):
            return None
        image = self.lib.XGetImage(
            self.display,
            identity,
            0,
            0,
            attributes.width,
            attributes.height,
            _ALL_PLANES,
            _Z_PIXMAP,
        )
        if not image:
            return None
        try:
            held = image.contents
            if (
                held.bits_per_pixel != 32
                or (held.red_mask, held.green_mask, held.blue_mask)
                != (0xFF0000, 0xFF00, 0xFF)
                or held.byte_order != 0
            ):
                return None
            raw = ctypes.string_at(held.data, held.bytes_per_line * held.height)
            return Image.frombuffer(
                "RGB",
                (held.width, held.height),
                raw,
                "raw",
                "BGRX",
                held.bytes_per_line,
                1,
            ).copy()
        finally:
            image.contents.destroy_image(image)

    def ask_close(self, window):
        """Asks the window to close, as its close button does."""
        identity = window.key[1]
        protocols = self._numbers(identity, "WM_PROTOCOLS")
        delete = self._atom("WM_DELETE_WINDOW")
        if delete not in protocols:
            return
        message = _Message(
            type=_CLIENT_MESSAGE,
            window=identity,
            message_type=self._atom("WM_PROTOCOLS"),
            format=32,
        )
        message.data[0] = delete
        self.lib.XSendEvent(self.display, identity, 0, 0, message)
        self.lib.XSync(self.display, 0)
