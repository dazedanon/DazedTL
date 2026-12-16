"""Movie subtitles (dazedtl.movies)."""

from typing import Literal, NotRequired, TypedDict

type MovieWords = Literal["speech", "printed", "both", "none"]
type MovieStatus = Literal["not_started", "ready", "applied", "skipped"]
type MovieShown = Literal["game", "drawn"]
type MovieStep = Literal["scan", "investigate", "choose", "translate", "apply", "done"]
type MovieAssistantStep = Literal[
    "status", "scan", "investigate", "translate", "apply", "listen", "stills"
]


class MovieInfo(TypedDict):
    duration: float
    width: int
    height: int
    codec: str
    fps: float
    audio: bool


class MovieLine(TypedDict):
    start: float
    end: float
    # The line in the game's language and its translation.
    source: str
    translation: str
    # Its source came from listening alone.
    heard: bool


class Movie(TypedDict):
    path: str
    folder: str
    info: MovieInfo | None
    words: MovieWords | None
    reason: str
    recommended: bool
    chosen: bool
    status: MovieStatus
    skipped: str
    lines: list[MovieLine]
    heard: int
    note: str
    poster: bool
    drawing: bool


class MovieCounts(TypedDict):
    movies: int
    recommended: int
    chosen: int
    notStarted: int
    ready: int
    applied: int
    skipped: int
    noted: int


class MovieTask(TypedDict):
    status: Literal["idle", "waiting", "partial", "done", "stopped"]
    request: NotRequired[str]
    report: NotRequired[str]
    read: NotRequired[int]
    errors: NotRequired[list[str]]


class MovieWork(TypedDict):
    """The long movie work running and waiting, and why work failed."""

    running: str
    waiting: list[str]
    errors: dict[str, str]


class MovieLanguages(TypedDict):
    source: str
    target: str


class MovieSpeech(TypedDict):
    # Whether the speech model still has to be downloaded, and its size.
    missing: bool
    size: str


class MovieState(TypedDict):
    # Another project saved the movie work in this game folder.
    foreign: bool
    scanned: str
    movies: list[Movie]
    counts: MovieCounts
    shown: MovieShown
    shownChecked: bool
    shownReason: str
    addon: bool
    investigation: MovieTask
    subtitling: MovieTask
    step: MovieStep
    work: MovieWork
    languages: MovieLanguages
    speech: MovieSpeech


class MovieChange(TypedDict):
    chosen: NotRequired[bool]
    note: NotRequired[str]
    # A line's new translation by its index.
    translations: NotRequired[dict[str, str]]


class MovieActionResult(TypedDict):
    state: MovieState
    # A copied task's text.
    text: NotRequired[str]
    result: NotRequired[dict[str, list[str]]]


class MoviePoster(TypedDict):
    # A JPEG data URL, or "" while DazedTL hasn't read the movie yet.
    data: str


class MoviePlayable(TypedDict):
    # The file the app's player plays, or "" while a copy it can play is made.
    path: str


class MovieAssistantMovie(TypedDict):
    path: str
    words: MovieWords | None
    chosen: bool
    status: MovieStatus
    skipped: str
    note: str
    lines: list[MovieLine]
    length: str


class MovieAssistantResult(TypedDict):
    """Where the movie steps stand after one, or a movie tool's result."""

    next: NotRequired[MovieStep]
    work: NotRequired[MovieWork]
    shown: NotRequired[MovieShown]
    counts: NotRequired[MovieCounts]
    problems: NotRequired[list[str]]
    movies: NotRequired[list[MovieAssistantMovie]]
    task: NotRequired[str]
    report: NotRequired[str]
    applied: NotRequired[list[str]]
    drawing: NotRequired[list[str]]
    # What the assistant's patch still has to do before the game loads
    # DazedTL's add-on, for a game whose own archives hold its scripts.
    setup: NotRequired[str]
    # A movie tool's result: the movie, whether it still works, and what
    # listening heard or where the stills are.
    movie: NotRequired[str]
    running: NotRequired[bool]
    heard: NotRequired[list[dict[str, object]]]
    folder: NotRequired[str]
    stills: NotRequired[list[str]]
