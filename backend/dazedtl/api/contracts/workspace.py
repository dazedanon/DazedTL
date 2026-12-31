"""Application navigation and the combined workspace snapshot."""

from typing import Literal, NotRequired, TypedDict

from dazedtl.api.contracts.compare import CompareOperation
from dazedtl.api.contracts.guided import GuidedState
from dazedtl.api.contracts.images import ImageForeignWork, ImageManagerState
from dazedtl.api.contracts.plugins import PluginForeignWork, PluginState
from dazedtl.api.contracts.settings import SourceLanguage
from dazedtl.api.contracts.translation import TranslationState

type Screen = Literal[
    "project",
    "translation",
    "guided",
    "manual",
    "lines",
    "compare",
    "settings",
    "guide",
]
type TranslationMethod = Literal["guided", "len", "manual"]


class ProjectOperation(TypedDict):
    label: str
    status: str
    message: str


class OriginalRecord(TypedDict):
    """The background record of the open game's original files, while it
    runs or after it ended without one; `packed` while the game's files are
    still packed in its exe, which it unpacks once they are recorded: the
    game's engine is not known until it ends, or a stop or error left them
    packed."""

    running: bool
    message: str
    error: str
    stopped: bool
    packed: bool


class GameLanguages(TypedDict):
    """The languages a project's game translates between."""

    source: SourceLanguage
    target: str
    # The target is written in Chinese or Japanese characters, which stock
    # Line widths, measured on Latin letters, fit too wide.
    characters: bool
    # The BCP 47 tags of the source and target (util/languages), the `lang`
    # of text in them so the system draws that language's forms, such as
    # Japanese kanji over Chinese ones; None for a name DazedTL doesn't know.
    sourceTag: str | None
    targetTag: str | None


class Project(TypedDict):
    id: str
    name: str
    source: str
    engine: str
    engine_label: NotRequired[str]
    # None until the method is chosen; existing work implies it.
    method: TranslationMethod | None
    phase: str
    available: NotRequired[bool]
    status: NotRequired[str]
    detail: NotRequired[str]
    operation: NotRequired[ProjectOperation]
    originals: NotRequired[OriginalRecord]
    next_label: NotRequired[str]
    # The open project's, while its game can be read.
    languages: NotRequired[GameLanguages]


class AppState(TypedDict):
    project: Project | None
    recent: list[Project]
    screen: Screen
    running: bool
    provider_ready: bool
    observing: bool


type AssistantTaskKind = Literal[
    "names",
    "line_widths",
    "event_text",
    "plugins",
    "image_discovery",
    "image_editing",
    "qa",
    "walkthrough",
    "lines",
]


class AssistantTaskValidation(TypedDict):
    """The newest report from a validator the assistant runs on its results."""

    savedAt: str
    passed: bool
    # The errors it counted; zero when it does not say.
    errors: int


class AssistantTaskRecord(TypedDict):
    """A task copied to a coding assistant; each feature keeps its results."""

    kind: AssistantTaskKind
    requestId: str
    copiedAt: str
    # When a result the task expects was last saved, from file times.
    resultAt: str | None
    dismissed: bool
    # When the result the task saves last was saved, for a task that keeps
    # working after its first results; null until it is.
    finishedAt: NotRequired[str | None]
    # For a task whose assistant validates its results after saving them;
    # null while no readable report is saved.
    validation: NotRequired[AssistantTaskValidation | None]
    # Whether the copy is still with its assistant: nothing it expects came
    # back since the copy, the result it saves last has not, or no passing
    # validation followed its last result (assistant_tasks).
    unfinished: bool
    # Why its worker stopped since the user last copied it, in one line, as
    # its panel shows it (phases.halted); null while it goes on.
    stopped: str | None


class GuidedTaskStart(TypedDict):
    """A copied task's worker the orchestrator starts, with its one-line
    prompt."""

    kind: AssistantTaskKind
    worker: str
    prompt: str


class GuidedTaskReply(TypedDict):
    """The helper's task --kind (assistant_tasks): who the caller is and its
    next move, with a task's text for its worker, where the task stands, the
    worker to start, or who held it."""

    role: Literal["orchestrator", "worker"]
    kind: AssistantTaskKind
    next: str
    worker: NotRequired[str]
    brief: NotRequired[str]
    # Where the task stands, as its panel reads it, and the record's times.
    state: NotRequired[
        Literal["not_copied", "with_assistant", "results_saved", "done", "outdated"]
    ]
    copied_at: NotRequired[str]
    results_at: NotRequired[str | None]
    finished_at: NotRequired[str | None]
    validation: NotRequired[AssistantTaskValidation | None]
    start: NotRequired[list[GuidedTaskStart]]
    # The task's holder, since when, while no report ended its start.
    holder: NotRequired[str]
    since: NotRequired[str]
    # What the task's worker needs from the user.
    blocked: NotRequired[str]
    # Why the task's worker can't go on, until the user copies it again.
    stopped: NotRequired[str]
    # The worker a release freed, None for the session working alone.
    released: NotRequired[str | None]


class WorkspaceSnapshot(TypedDict):
    application: AppState
    assistantTasks: list[AssistantTaskRecord]
    guided: GuidedState | None
    translation: TranslationState | None
    translationError: str
    images: NotRequired[ImageManagerState | None]
    imagesError: NotRequired[str]
    # Image work saved by another project, waiting for the user's choice.
    imagesForeign: NotRequired[ImageForeignWork]
    plugins: NotRequired[PluginState | None]
    pluginsError: NotRequired[str]
    pluginsForeign: NotRequired[PluginForeignWork]
    # The open game's model comparisons, in every method (translation/compare).
    compareOperations: NotRequired[list[CompareOperation]]
