"""Request parameters and the registry of every application method.

Each method's handler takes the request fields as keyword arguments and returns
the response shape. scripts/contracts.mjs renders this registry and the shapes it
reaches as the renderer's TypeScript contracts and the shared protocol manifest.
"""

from dataclasses import dataclass
from typing import Annotated, Literal, NotRequired, TypedDict

from dazedtl.api.contracts.common import (
    DocumentDrafts,
    Documents,
    DocumentsSaved,
    ExportedFiles,
    Phase,
    Saved,
)
from dazedtl.api.contracts.compare import (
    CompareChoice,
    CompareKind,
    CompareModelInfo,
    CompareState,
)
from dazedtl.api.contracts.guided import (
    ContextSetup,
    EventTextPicker,
    EventTextRequest,
    GuidedAction,
    GuidedForm,
    GuidedOptions,
    GuidedPreferences,
    GuidedState,
    GuidedStep,
    OutputFolder,
    PlaytestCapture,
    PlaytestStatus,
    Preview,
    QaSize,
    ReferenceFolder,
    ReleaseDestination,
    SkillText,
    SpeakerScan,
    TextQaCheck,
    TextQaStatus,
)
from dazedtl.api.contracts.images import (
    ImageActionResult,
    ImageAssistantStep,
    ImageAssistantStepResult,
    ImageDiscoveryScope,
    ImageEditorActionResult,
    ImageEditorSave,
    ImageEditorState,
    ImageList,
    ImageManagerState,
    ImageNativeTranslationActionResult,
    ImageNativeTranslationPreview,
    ImageNativeTranslationState,
    ImagePixels,
    ImageView,
)
from dazedtl.api.contracts.movies import (
    MovieActionResult,
    MovieAssistantResult,
    MovieAssistantStep,
    MovieChange,
    MoviePlayable,
    MoviePoster,
    MovieState,
)
from dazedtl.api.contracts.plugins import (
    PluginActionResult,
    PluginCapture,
    PluginState,
)
from dazedtl.api.contracts.runs import (
    BatchCancellation,
    BatchCancelRequested,
    Job,
    NameTranslationPage,
    PreparationDiscarded,
    ProviderDetails,
    RunPayload,
    SettledEstimate,
)
from dazedtl.api.contracts.settings import (
    ConnectionInput,
    ConnectionUsage,
    EffortLevel,
    Forge,
    ModelDefaults,
    ModelOptions,
    OpenRouterHost,
    PreferenceValues,
    Settings,
    SourceLanguage,
    ThinkingEffort,
    WindowTitlePreview,
)
from dazedtl.api.contracts.translation import (
    AssistantReleaseForm,
    AssistantWindowTitle,
    BackupCatalog,
    CheckpointChanges,
    CheckpointTimeline,
    GameUpdateStatus,
    GameVersion,
    HookProbes,
    LaunchCheckReply,
    LaunchPictureFile,
    LaunchStepName,
    LineEditor,
    LineSave,
    LinesFiles,
    LinesRows,
    ManualLoad,
    PhaseReply,
    PreparedHandoff,
    ProjectOptions,
    ReleaseInspection,
    ReleasePreview,
    RequestPreview,
    RunDiagnostics,
    ScreenProofReply,
    TranslationFileExport,
    TranslationFileImport,
    TranslationJob,
    TranslationOptions,
    TranslationProgress,
    TranslationResults,
    TranslationState,
    UpdateTask,
    WordSpacing,
    WorkerReply,
)
from dazedtl.api.contracts.workspace import (
    AppState,
    AssistantTaskKind,
    GuidedTaskReply,
    Screen,
    TranslationMethod,
    WorkspaceSnapshot,
)


@dataclass(frozen=True)
class Method:
    request: type
    response: object
    # Mutations refresh the workspace snapshot after they finish. One that
    # changes snapshot-backed state, a recovery draft included, must keep this:
    # a remounted editor would otherwise recover an older draft from the
    # cached snapshot. Reads and state outside the snapshot turn it off.
    refresh: bool = True
    # Allowed while the window closes, to save drafts and read final state.
    during_close: bool = False


class ProjectRequest(TypedDict):
    project_id: str


class LocateProjectRequest(TypedDict):
    project_id: str
    source: str


class AssistantTaskRequest(TypedDict):
    project_id: str
    kind: AssistantTaskKind


class AssistantTaskDismissed(TypedDict):
    kind: AssistantTaskKind


class GuidedTaskRequest(TypedDict):
    """The helper's task --kind: a copied task's text for the worker named,
    or for the session working alone; its end report, blocked on what the
    user must give; its release; or where it stands, after the user's
    answer to what its worker needed."""

    project_id: str
    kind: AssistantTaskKind
    worker: NotRequired[str]
    alone: NotRequired[str]
    finish: NotRequired[bool]
    blocked: NotRequired[str]
    # One line: why its worker can't go on, such as text its model refuses.
    stopped: NotRequired[str]
    release: NotRequired[bool]
    answer: NotRequired[str]


class ActionRequest(TypedDict):
    project_id: str
    action: str
    options: NotRequired[dict[str, object]]


class ForeignWorkRequest(TypedDict):
    project_id: str
    binding: str


class PluginsContinueRequest(TypedDict):
    project_id: str
    request_id: str


class PluginsCaptureRequest(TypedDict):
    project_id: str
    start: NotRequired[
        Annotated[
            bool,
            "Capture the shortening request's working copies as they are now first.",
        ]
    ]


class ImagesListRequest(TypedDict):
    project_id: str
    query: NotRequired[str]
    folder: NotRequired[str]
    filter: NotRequired[str]
    offset: NotRequired[int]
    limit: NotRequired[int]
    selected_only: NotRequired[bool]
    asset_id: NotRequired[str]


class ImageDraftChanges(TypedDict):
    selection: NotRequired[list[str]]
    notes: NotRequired[dict[str, str]]
    view: NotRequired[ImageView]
    discoveryScope: NotRequired[ImageDiscoveryScope]
    folders: NotRequired[list[str]]
    imageRoot: NotRequired[str]


class ImagesUpdateRequest(TypedDict):
    project_id: str
    revision: str
    changes: ImageDraftChanges


class ImagesPreviewRequest(TypedDict):
    project_id: str
    asset_id: str
    variant: NotRequired[Literal["source", "original", "candidate"]]
    size: NotRequired[int]


class ImagesEditorStateRequest(TypedDict):
    project_id: str
    asset_ids: NotRequired[list[str]]


class ImagesEditorSaveRequest(TypedDict):
    project_id: str
    revision: str
    images: list[ImageEditorSave]
    asset_ids: NotRequired[list[str]]


class ImagesEditorActionRequest(TypedDict):
    project_id: str
    revision: str
    action: str
    asset_ids: list[str]
    arguments: NotRequired[dict[str, object]]


class ImagesEditorTranslationPreviewRequest(TypedDict):
    project_id: str
    mode: Literal["estimate", "translate", "batch"]


class ImagesEditorTranslationStartRequest(TypedDict):
    project_id: str
    token: str
    approved: NotRequired[bool]


class ImagesEditorTranslationActionRequest(TypedDict):
    project_id: str
    run_id: str
    action: str
    arguments: NotRequired[dict[str, object]]


class TranslationSpeakersRequest(TypedDict):
    project_id: str
    scan: bool
    # Apply the setup assistant's review of the scan's likely header slips.
    fix_headers: NotRequired[bool]


class TranslationIdentifyRequest(TypedDict):
    project_id: str
    engine: str
    evidence_file: str


class TranslationImagesRequest(TypedDict):
    project_id: str
    step: ImageAssistantStep
    # With the scan, the folder the assistant decoded the image archives into.
    root: NotRequired[str]


class TranslationMoviesRequest(TypedDict):
    project_id: str
    step: MovieAssistantStep
    # The movie --listen and --stills work on, and how often a still is saved.
    movie: NotRequired[str]
    every: NotRequired[float]


class MoviesUpdateRequest(TypedDict):
    project_id: str
    changes: dict[str, MovieChange]


class MovieRequest(TypedDict):
    project_id: str
    movie: str


class TranslationQaRequest(TypedDict):
    project_id: str
    step: Literal[
        "status",
        "report",
        "prepare",
        "apply",
        "checkpoint",
        "undo",
        "reapply",
        "choose",
    ]
    findings: NotRequired[list[str]]
    question: NotRequired[str]
    choice: NotRequired[Literal["keep", "use"]]
    since: NotRequired[str]
    everything: NotRequired[bool]


class QaStartOverRequest(TypedDict):
    project_id: str
    playtest: NotRequired[Annotated[bool, "Also clear the playtest's results."]]


class TranslationQaCheckRequest(TypedDict):
    project_id: str
    answers: NotRequired[
        Annotated[
            dict[str, str],
            "Hit ID to a one-line reason the line is right, kept while the hit stays the same.",
        ]
    ]


class TranslationPlaytestRequest(TypedDict):
    project_id: str
    step: Literal["status", "report", "run", "fix", "checkpoint", "layout"]
    stops: NotRequired[
        Annotated[
            list[dict[str, object]],
            "Places only the game's events reach, played after the standard tour; they replace the saved stops every later run visits.",
        ]
    ]
    widths: NotRequired[
        Annotated[
            dict[str, int],
            "With layout: characters per line as width, faceWidth and listWidth, and messageRows.",
        ]
    ]


class PlaytestCaptureRequest(TypedDict):
    project_id: str
    name: str


class TranslationLegacyRequest(TypedDict):
    project_id: str
    action: Literal["resume", "stop", "answer", "export"]
    token: NotRequired[str]
    approved: NotRequired[bool]


class TranslationResolveUncertainRequest(TypedDict):
    project_id: str
    run_id: str
    batch_id: str
    request_sha256: str
    retry_reviewed: bool


class TranslationSaveRequest(TypedDict):
    project_id: str
    revision: str
    values: TranslationOptions


class TranslationDraftRequest(TypedDict):
    project_id: str
    section: Literal["options", "documents"]
    value: object


class SaveDocumentRequest(TypedDict):
    project_id: str
    name: str
    revision: str
    text: str


class SaveDocumentsRequest(TypedDict):
    project_id: str
    documents: DocumentDrafts


class TranslationReleaseRequest(TypedDict):
    project_id: str
    folder: str


class InputPathRequest(TypedDict):
    project_id: str
    input_path: str


class ToolFeedbackRequest(TypedDict):
    project_id: str
    input_path: NotRequired[str]


class ToolFeedbackReply(TypedDict):
    """The helper's `feedback`: the instruction and the saved feedback's
    text, or where the given feedback was saved."""

    instructions: NotRequired[str]
    saved: NotRequired[str | None]
    path: NotRequired[str]
    characters: NotRequired[int]


class TranslationFileRequest(TypedDict):
    project_id: str
    path: str


class LinesRequest(TypedDict):
    """One file's lines, or with no `file` those of every file, narrowed
    to the ones holding `query`, with `untranslated` not translated, with
    `edited` edited by hand and with `line_type` of that type (LinesRow
    `type`); `after` is the `next` of the read before, for the files it
    left."""

    project_id: str
    file: str | None
    query: str
    untranslated: bool
    edited: NotRequired[bool]
    line_type: NotRequired[str | None]
    after: NotRequired[str | None]


class LineRequest(TypedDict):
    project_id: str
    file: str
    line: str


class LineSavePart(TypedDict):
    id: str
    text: str
    loaded: str


class LineSaveRequest(TypedDict):
    """The texts of a line as its editor holds them, each with the text it
    opened on, or with `remove` the taking back of the line's edit."""

    project_id: str
    file: str
    line: str
    parts: list[LineSavePart]
    remove: bool


class LineChoice(TypedDict):
    file: str
    line: str


class LinesHandRequest(TypedDict):
    """Lines handed to the assistant, each a Lines file and line."""

    project_id: str
    lines: list[LineChoice]


class LinesHandOver(TypedDict):
    """A hand-over: the copied task's text, how many lines joined it and
    why the others stayed out, "" when none did."""

    text: str
    handed: int
    left: str


class CopiedText(TypedDict):
    text: str


class LinesCancelled(TypedDict):
    cancelled: bool


class LinesTaskRequest(TypedDict):
    """The project helper's `lines` (translation/line_tasks `ask`)."""

    project_id: str
    action: Literal["next", "save", "decline"]
    worker: NotRequired[str | None]
    translations: NotRequired[dict[str, str]]
    lines: NotRequired[list[str]]
    reason: NotRequired[str]


class TranslationFileImportRequest(TypedDict):
    project_id: str
    path: str
    # The digest its preview read, so a file changed since is checked again.
    sha256: str


class TranslationOrganizeRequest(TypedDict):
    project_id: str
    input_path: str
    complete: NotRequired[bool]
    resend_cold: NotRequired[bool]
    # The policy that hands an Assistant only run's requests to workers.
    hand_out: NotRequired[str]


class RunRequest(TypedDict):
    project_id: str
    run_id: str


class RunDiagnosticsRequest(TypedDict):
    """Where to save a run's diagnostics file: a .json path outside the
    game folder (translation/run_diagnostics)."""

    project_id: str
    run_id: str
    path: str


class RunIndexRequest(TypedDict):
    project_id: str
    run_id: str
    index: int


class RunRequestChoice(TypedDict):
    """A run's request by its index, or by its request_sha256, which also
    reaches an earlier request whose lines organize kept for the run."""

    project_id: str
    run_id: str
    index: NotRequired[int]
    request_sha256: NotRequired[str]


class TranslationStartRequest(TypedDict):
    project_id: str
    run_id: str
    approval_token: NotRequired[str]


class TranslationStopRequest(TypedDict):
    project_id: str
    run_id: str
    cancel_provider: NotRequired[bool]


class TranslationAcceptRequest(TypedDict):
    project_id: str
    run_id: str
    batch_id: str
    input_path: str
    # The worker saving it, and whether to print its next request.
    worker: NotRequired[str]
    then_next: NotRequired[bool]


class TranslationDeclineRequest(TypedDict):
    project_id: str
    run_id: str
    batch_id: str
    reason: str
    worker: NotRequired[str]


class TranslationBriefRequest(TypedDict):
    """A worker's brief by its name, with the AI helper it runs on, or the
    reason the session translates the run alone."""

    project_id: str
    run_id: str
    worker: NotRequired[str]
    helper: NotRequired[str]
    alone: NotRequired[str]


class TranslationNextRequest(TypedDict):
    project_id: str
    run_id: str
    worker: str


class OrchestrateRequest(TypedDict):
    """The next phase of an Assistant-led job, with the user's answer to
    the question a phase stopped on."""

    project_id: str
    answer: NotRequired[str]


class PhaseBriefRequest(TypedDict):
    """A phase's brief for the worker named, or the session working alone;
    with neither, the thorough investigation the orchestrator coordinates."""

    project_id: str
    phase: str
    worker: NotRequired[str]
    alone: NotRequired[str]


class PhaseFinishRequest(TypedDict):
    """A phase's end report: done, blocked on what the user must give, or
    stopped for why its worker can't go on."""

    project_id: str
    phase: str
    worker: NotRequired[str]
    blocked: NotRequired[str]
    stopped: NotRequired[str]


class PhaseRequest(TypedDict):
    project_id: str
    phase: str


class RunBatchRequest(TypedDict):
    project_id: str
    run_id: str
    batch_id: str


class TranslationReviewRequest(TypedDict):
    project_id: str
    run_id: str
    batch_id: str
    request_sha256: str


class TranslationOperationRequest(TypedDict):
    project_id: str
    action: str
    arguments: dict[str, object]


class CheckpointRequest(TypedDict):
    project_id: str
    action: Literal["checkpoint_back", "checkpoint_undo", "checkpoint_copy"]
    commit: str
    # Save a copy's folder, which a new folder for the copy goes in.
    destination: NotRequired[str]


class CheckpointChangesRequest(TypedDict):
    project_id: str
    commit: str


class ReleaseFormRequest(TypedDict):
    project_id: str
    value: AssistantReleaseForm


class ReleaseDestinationRequest(TypedDict):
    project_id: str
    output: str
    kind: Literal["game", "patch"]


class ReleasePreviewRequest(TypedDict):
    project_id: str
    kind: Literal["game", "patch"]
    output: str


class ReleaseBuildRequest(TypedDict):
    project_id: str
    kind: Literal["game", "patch"]
    plan: str
    sha256: str


class StartOverRequest(TypedDict):
    project_id: str
    keep_context: bool


class TranslationAttachBatchRequest(TypedDict):
    project_id: str
    run_id: str
    index: int
    provider_job_id: str


class NoParams(TypedDict):
    pass


class Rechecked(TypedDict):
    """How many working files were checked again for outside edits."""

    checked: int


class OpenProjectRequest(TypedDict):
    source: str


class NavigateRequest(TypedDict):
    screen: Screen


class ProjectMethodRequest(TypedDict):
    project_id: str
    method: TranslationMethod


class ProjectLanguagesRequest(TypedDict):
    project_id: str
    source: SourceLanguage
    target: str


class GameVersionRequest(TypedDict):
    project_id: str
    version: str
    untranslated: bool
    original: str


class LanguagesLock(TypedDict):
    """Why a game's languages can't change any more; empty while they can."""

    reason: str


class WindowTitleRequest(TypedDict):
    translator: str


class WindowTitleProjectRequest(TypedDict):
    project_id: str
    # The game's translated title, where DazedTL can't read one.
    title: NotRequired[str]


class HookProbesRequest(TypedDict):
    project_id: str
    # Judge the self-test's answers instead of writing the probe list.
    check: NotRequired[bool]
    # With check: the Japanese marks the game's English keeps on purpose.
    keep: NotRequired[str]


class LaunchCheckRequest(TypedDict):
    project_id: str
    # The program to start, where the game folder leaves a choice.
    executable: NotRequired[str]
    # Read the last check and the steps instead of starting one.
    report: NotRequired[bool]
    # The step it is run for, the translated texts to look for, and what the
    # assistant read in the step's last picture, nothing when none is there.
    step: NotRequired[LaunchStepName]
    texts: NotRequired[list[str]]
    looked: NotRequired[list[str]]
    # With step: look although the step's record would answer.
    again: NotRequired[bool]
    # With step final: the assistant's report of a problem with the finished
    # build it could not fix, which the screens show; "" takes it back.
    problem: NotRequired[str]


class ScreenProofRequest(TypedDict):
    project_id: str
    step: Literal["begin", "look", "status", "save", "notes", "end"]
    # With begin: the untouched game of the current version, and the program
    # to start where the game folder leaves a choice.
    original: NotRequired[bool]
    executable: NotRequired[str]
    # With look and save: which copy; with look, the point it is made for
    # and a file in the copy whose writing ends it.
    copy: NotRequired[Literal["build", "original"]]
    point: NotRequired[Literal["measure", "check", "prove", "change"]]
    until: NotRequired[str]
    # With status: the driver's state or where the engine saves, and why.
    driver: NotRequired[Literal["works", "skipped"]]
    saves: NotRequired[Literal["inside", "outside"]]
    why: NotRequired[str]
    # With save: the copy's files to keep for the next copies.
    files: NotRequired[list[str]]
    # With notes: the engine, and the draft to keep for it.
    engine: NotRequired[str]
    text: NotRequired[str]


class LaunchPictureRequest(TypedDict):
    project_id: str
    step: LaunchStepName


class SettingsModelDefaultsRequest(TypedDict):
    connection_id: str
    model: str


class OpenrouterHostsRequest(TypedDict):
    model: NotRequired[str]


class ConnectionRequest(TypedDict):
    revision: int
    connection_id: str


class EffortCheckRequest(TypedDict):
    connection_id: str
    model: str
    level: EffortLevel


class ConnectionSaveRequest(ConnectionInput):
    revision: int


class ConnectionUsageRequest(TypedDict):
    connection_id: str


class ConnectionRemoveRequest(TypedDict):
    revision: int
    connection_id: str
    # The unfinished runs the user was shown; a different count is refused.
    unfinished: int


class GuidedPhaseSelectRequest(TypedDict):
    project_id: str
    phase: Phase


class GuidedPreviewRequest(TypedDict):
    project_id: str
    action: GuidedAction
    files: NotRequired[list[str]]
    options: NotRequired[dict[str, object]]


class TokenRequest(TypedDict):
    project_id: str
    token: str


class GuidedPositionRequest(TypedDict):
    project_id: str
    step: GuidedStep
    task: NotRequired[str]
    document: NotRequired[str]


class GuidedFormRequest(TypedDict):
    project_id: str
    value: GuidedForm


class GuidedReleaseDestinationRequest(TypedDict):
    project_id: str
    output: str
    kind: Literal["game", "patch"]


class GuidedSaveOptionsRequest(TypedDict):
    project_id: str
    revision: int
    values: GuidedOptions


class GuidedApplySpeakersRequest(TypedDict):
    project_id: str
    revision: int
    report_id: str
    reset: bool


class GuidedOptionsDraftRequest(TypedDict):
    project_id: str
    value: GuidedPreferences | None


class GuidedEventTextRequestRequest(TypedDict):
    project_id: str
    # The assistant saves its findings' recommendations as source choices.
    apply: NotRequired[bool]


class GuidedEventTextApplyRequest(TypedDict):
    project_id: str
    revision: int
    report_id: str


class GuidedEventTextViewRequest(TypedDict):
    project_id: str
    view: Literal["audit", "sources", "advanced-run", "variables"]


class GuidedEventTextPickerRequest(TypedDict):
    project_id: str
    value: EventTextPicker | None


class GuidedComparisonsReviewRequest(TypedDict):
    project_id: str
    fingerprint: str | None
    accepted: bool


class GuidedContextStatusRequest(TypedDict):
    project_id: str
    retry_layout: NotRequired[bool]


class GuidedContextReviewRequest(TypedDict):
    project_id: str
    name: str
    revision: str
    choice: Literal["empty", "review", "layout"]


class GuidedReferenceAddRequest(TypedDict):
    project_id: str
    folder: str


class GuidedReferenceRemoveRequest(TypedDict):
    project_id: str
    reference_id: str


class GuidedSkillRequest(TypedDict):
    project_id: str
    name: str


class GuidedAnswerRequest(TypedDict):
    project_id: str
    token: str
    approved: bool


class RunControlRequest(TypedDict):
    project_id: str
    run_id: NotRequired[str]


class GuidedPayloadRequest(RunIndexRequest):
    # Number only the queued requests, as their submission review counts them.
    prepared: NotRequired[bool]


class CompareEstimateRequest(TypedDict):
    project_id: str
    kind: CompareKind
    file: str
    lines: Annotated[int, "The file's first lines to compare; 0 for all of them."]
    candidates: list[CompareChoice]


class CompareTranslateRequest(TypedDict):
    project_id: str
    estimate_id: Annotated[str, "The estimate whose price the click approves."]


class CompareStopRequest(TypedDict):
    project_id: str
    operation_id: Annotated[str, "A running estimate or translation of the game."]


class CompareMarksRequest(TypedDict):
    project_id: str
    comparison_id: str
    marks: Annotated[dict[str, int], "The model picked as best, by row ID."]
    blind: bool
    revealed: bool


class CompareModelRequest(TypedDict):
    connection_id: str
    model: str


class CompareUseRequest(TypedDict):
    project_id: str
    comparison_id: str
    model: Annotated[int, "The model's index in the comparison."]
    glossary: NotRequired[
        Annotated[
            Literal["game", "test"],
            "Which glossary to keep when a column's test glossary would replace "
            "a Context save made after its edit.",
        ]
    ]


class CompareRequestRequest(TypedDict):
    project_id: str
    comparison_id: str
    model: int
    index: int


class GuidedNameResultsRequest(TypedDict):
    project_id: str
    run_id: str
    offset: NotRequired[int]


class GuidedBatchCancelPreviewRequest(TypedDict):
    project_id: str
    run_id: str
    batch_id: str


class GuidedDraftRequest(TypedDict):
    project_id: str
    documents: DocumentDrafts


class PreferencesRequest(TypedDict):
    revision: int
    connection_id: str
    values: PreferenceValues
    model_options: dict[str, ModelOptions]


class PublishingSettingsRequest(TypedDict):
    revision: int
    forge: Forge
    host: str
    owner: str
    branch: str
    translator: str


class ManualGameUpdateRequest(TypedDict):
    project_id: str
    # Copy GameUpdate into the game, or take it out.
    install: bool


class ProjectGameUpdateRequest(TypedDict):
    project_id: str
    # save a repository, keep an edited file's values, replace them with
    # DazedTL's, or follow Settings again.
    action: Literal["save", "keep", "replace", "defaults"]
    repo: NotRequired[str]


METHODS: dict[str, Method] = {
    # Workspace
    "workspace_snapshot": Method(
        NoParams, WorkspaceSnapshot, refresh=False, during_close=True
    ),
    # Rechecks outside edits when the window regains focus.
    "workspace_recheck": Method(ProjectRequest, Rechecked),
    # Abandons a copied assistant task; its saved results stay.
    "assistant_task_dismiss": Method(AssistantTaskRequest, AssistantTaskDismissed),
    "guided_task": Method(GuidedTaskRequest, GuidedTaskReply, refresh=False),
    "open_project": Method(OpenProjectRequest, AppState),
    "select_project": Method(ProjectRequest, AppState),
    # Find game folder: the project continues with its game where it is now.
    "locate_project": Method(LocateProjectRequest, AppState),
    # Takes a game off the recent list; its saved work stays.
    "remove_project": Method(ProjectRequest, AppState),
    "navigate": Method(NavigateRequest, AppState),
    "project_method": Method(ProjectMethodRequest, AppState),
    "project_languages": Method(ProjectLanguagesRequest, AppState),
    # Read as Set up's languages dialog opens: it reads every saved run.
    "project_languages_lock": Method(ProjectRequest, LanguagesLock, refresh=False),
    # Stops recording the game's original files, which a write needing them
    # starts again.
    "originals_stop": Method(ProjectRequest, AppState),
    # Settings
    "settings_get": Method(NoParams, Settings, refresh=False),
    "settings_save": Method(PreferencesRequest, Settings),
    "settings_draft": Method(
        PreferencesRequest, Saved, refresh=False, during_close=True
    ),
    "settings_revert": Method(ConnectionRequest, Settings, refresh=False),
    # GameUpdate's defaults, whose config the open game follows, and the
    # translator's name in window titles.
    "settings_publishing": Method(PublishingSettingsRequest, Settings),
    # Read while the translator's name is typed.
    "settings_window_title": Method(
        WindowTitleRequest, WindowTitlePreview, refresh=False
    ),
    "connection_save": Method(ConnectionSaveRequest, Settings, during_close=True),
    "connection_select": Method(ConnectionRequest, Settings),
    "connection_check": Method(ConnectionRequest, Settings),
    # One short paid request, sent only on the user's click.
    "connection_effort_check": Method(
        EffortCheckRequest, ThinkingEffort, refresh=False
    ),
    "connection_usage": Method(ConnectionUsageRequest, ConnectionUsage, refresh=False),
    "connection_remove": Method(ConnectionRemoveRequest, Settings),
    "settings_model_defaults": Method(
        SettingsModelDefaultsRequest, ModelDefaults, refresh=False
    ),
    "openrouter_hosts": Method(
        OpenrouterHostsRequest, list[OpenRouterHost], refresh=False
    ),
    # Guided workflow
    "guided_phase_select": Method(GuidedPhaseSelectRequest, GuidedState),
    "guided_preview": Method(GuidedPreviewRequest, Preview, refresh=False),
    "guided_execute": Method(TokenRequest, Job),
    "guided_answer": Method(GuidedAnswerRequest, Job),
    "guided_stop": Method(RunControlRequest, Job),
    "guided_resume": Method(RunControlRequest, Job),
    "guided_draft": Method(GuidedDraftRequest, Saved, during_close=True),
    "guided_save_documents": Method(SaveDocumentsRequest, DocumentsSaved),
    "guided_position": Method(GuidedPositionRequest, Saved),
    "guided_options_draft": Method(GuidedOptionsDraftRequest, Saved, during_close=True),
    "guided_save_options": Method(GuidedSaveOptionsRequest, GuidedPreferences),
    "guided_skill": Method(GuidedSkillRequest, SkillText),
    "guided_apply_speakers": Method(GuidedApplySpeakersRequest, GuidedPreferences),
    "translation_speakers": Method(TranslationSpeakersRequest, SpeakerScan),
    "guided_payload": Method(GuidedPayloadRequest, RunPayload, refresh=False),
    "guided_name_results": Method(
        GuidedNameResultsRequest, NameTranslationPage, refresh=False
    ),
    "guided_discard_preparation": Method(RunRequest, PreparationDiscarded),
    "guided_settle_empty_estimate": Method(RunRequest, SettledEstimate),
    # Context's Cost estimate: every Translate task over all its files.
    "guided_full_estimate": Method(ProjectRequest, Job),
    "guided_provider_details": Method(RunRequest, ProviderDetails, refresh=False),
    # Compare models
    "compare_state": Method(ProjectRequest, CompareState, refresh=False),
    "compare_estimate": Method(CompareEstimateRequest, Job),
    # Sends paid requests once, only for an estimate whose price was shown.
    "compare_translate": Method(CompareTranslateRequest, Job),
    "compare_marks": Method(CompareMarksRequest, Saved),
    "compare_request": Method(CompareRequestRequest, RunPayload, refresh=False),
    "compare_model": Method(CompareModelRequest, CompareModelInfo, refresh=False),
    # Makes a compared model the game's: Settings' model, and for Tune
    # settings its effort, glossary and instruction.
    "compare_use": Method(CompareUseRequest, Saved),
    # Stops a comparison in any method; a translation keeps what finished.
    "compare_stop": Method(CompareStopRequest, Job),
    "guided_batch_cancel_preview": Method(
        GuidedBatchCancelPreviewRequest, BatchCancellation, refresh=False
    ),
    "guided_batch_cancel": Method(TokenRequest, BatchCancelRequested),
    "guided_batch_collect": Method(RunRequest, Job),
    "guided_form": Method(GuidedFormRequest, Saved, during_close=True),
    "guided_context_status": Method(GuidedContextStatusRequest, ContextSetup),
    "guided_context_review": Method(GuidedContextReviewRequest, Saved),
    "guided_reference_add": Method(GuidedReferenceAddRequest, list[ReferenceFolder]),
    "guided_reference_remove": Method(
        GuidedReferenceRemoveRequest, list[ReferenceFolder]
    ),
    "guided_event_text_request": Method(
        GuidedEventTextRequestRequest, EventTextRequest, refresh=False
    ),
    "guided_event_text_apply": Method(GuidedEventTextApplyRequest, GuidedPreferences),
    "guided_event_text_view": Method(GuidedEventTextViewRequest, Saved),
    "guided_event_text_picker": Method(
        GuidedEventTextPickerRequest, Saved, during_close=True
    ),
    "guided_comparisons_review": Method(GuidedComparisonsReviewRequest, Saved),
    "guided_output_folder": Method(ProjectRequest, OutputFolder, refresh=False),
    "guided_release_destination": Method(
        GuidedReleaseDestinationRequest, ReleaseDestination, refresh=False
    ),
    # Len's method
    "translation_state": Method(ProjectRequest, TranslationState, refresh=False),
    "translation_save": Method(TranslationSaveRequest, ProjectOptions),
    "translation_draft": Method(TranslationDraftRequest, Saved, during_close=True),
    "translation_documents": Method(ProjectRequest, Documents, refresh=False),
    "translation_save_document": Method(SaveDocumentRequest, DocumentsSaved),
    "translation_prepare": Method(ProjectRequest, PreparedHandoff),
    "translation_game_version": Method(GameVersionRequest, GameVersion),
    "translation_compile": Method(InputPathRequest, TranslationJob),
    "translation_organize": Method(TranslationOrganizeRequest, TranslationJob),
    "translation_run": Method(RunRequest, TranslationJob, refresh=False),
    "translation_request": Method(RunRequestChoice, RequestPreview, refresh=False),
    # A run's requests handed to workers (translation/claims).
    "translation_brief": Method(TranslationBriefRequest, WorkerReply, refresh=False),
    "translation_next": Method(TranslationNextRequest, WorkerReply, refresh=False),
    "translation_release_request": Method(
        RunBatchRequest, TranslationJob, refresh=False
    ),
    # An Assistant-led job's phases and their workers (translation/phases).
    "translation_orchestrate": Method(OrchestrateRequest, PhaseReply, refresh=False),
    "translation_phase_brief": Method(PhaseBriefRequest, PhaseReply, refresh=False),
    "translation_phase_finish": Method(PhaseFinishRequest, PhaseReply, refresh=False),
    "translation_phase_release": Method(PhaseRequest, PhaseReply, refresh=False),
    "translation_results": Method(RunRequest, TranslationResults, refresh=False),
    "translation_backups": Method(ProjectRequest, BackupCatalog, refresh=False),
    # How an assistant's injector joins words in plugin commands and note tags.
    "translation_word_spacing": Method(ProjectRequest, WordSpacing, refresh=False),
    "translation_window_title": Method(
        WindowTitleProjectRequest, AssistantWindowTitle, refresh=False
    ),
    # A runtime hook's coverage probes, and the judgement of its self-test.
    "translation_hook_probes": Method(HookProbesRequest, HookProbes, refresh=False),
    "translation_launch_check": Method(
        LaunchCheckRequest, LaunchCheckReply, refresh=False
    ),
    # Copies of the game an assistant's driver proves on a hidden display.
    "translation_screen_proof": Method(
        ScreenProofRequest, ScreenProofReply, refresh=False
    ),
    # The assistant's task for the text an applied update brought in.
    "translation_update_task": Method(ProjectRequest, UpdateTask, refresh=False),
    # How a new official release's folder lines up with the game, before staging.
    "translation_release": Method(
        TranslationReleaseRequest, ReleaseInspection, refresh=False
    ),
    "translation_start": Method(TranslationStartRequest, TranslationJob),
    "translation_stop": Method(TranslationStopRequest, TranslationJob),
    "translation_accept": Method(
        TranslationAcceptRequest, TranslationJob | WorkerReply
    ),
    "translation_decline": Method(
        TranslationDeclineRequest, TranslationJob | WorkerReply
    ),
    "translation_finish": Method(RunRequest, TranslationJob),
    # A waiting estimate priced again or prepared again with current settings.
    "translation_reestimate": Method(RunRequest, TranslationJob),
    "translation_translator_prompt": Method(RunRequest, PreparedHandoff, refresh=False),
    "translation_review": Method(TranslationReviewRequest, Saved),
    "translation_progress": Method(InputPathRequest, TranslationProgress),
    "translation_feedback": Method(ToolFeedbackRequest, ToolFeedbackReply),
    "translation_operation": Method(TranslationOperationRequest, TranslationJob),
    "project_start_over": Method(StartOverRequest, TranslationJob),
    # Translation files, for every method (translation/exchange), and the
    # Manual method's loaded file and estimate (translation/manual).
    "project_translation_export": Method(
        TranslationFileRequest, TranslationFileExport, refresh=False
    ),
    "project_translation_preview": Method(
        TranslationFileRequest, TranslationFileImport, refresh=False
    ),
    "project_translation_import": Method(
        TranslationFileImportRequest, TranslationFileImport
    ),
    # A run's requests, payloads and log in one file, for every method.
    "project_run_diagnostics": Method(
        RunDiagnosticsRequest, RunDiagnostics, refresh=False
    ),
    # The Lines page: its files, one file's lines and a search across them
    # (translation/exchange), each asked for, never polled.
    "project_lines_files": Method(ProjectRequest, LinesFiles, refresh=False),
    "project_lines": Method(LinesRequest, LinesRows, refresh=False),
    # A line's editor, and its save, which starts a tool operation.
    "project_line": Method(LineRequest, LineEditor, refresh=False),
    "project_line_save": Method(LineSaveRequest, LineSave),
    # Lines handed to the user's coding assistant (translation/line_tasks):
    # the user's hand-over, copy and cancel, and the helper's `lines`.
    "project_lines_hand": Method(LinesHandRequest, LinesHandOver),
    "project_lines_copy": Method(ProjectRequest, CopiedText),
    "project_lines_cancel": Method(ProjectRequest, LinesCancelled),
    "lines_task": Method(LinesTaskRequest, dict[str, object]),
    "manual_load": Method(TranslationFileRequest, ManualLoad),
    "manual_example": Method(
        TranslationFileRequest, TranslationFileExport, refresh=False
    ),
    "manual_estimate": Method(ProjectRequest, TranslationJob),
    "manual_gameupdate": Method(ManualGameUpdateRequest, GameUpdateStatus),
    # The Checkpoints tab: its timeline, one checkpoint's changes, and go
    # back, undo and save a copy, which only the user starts.
    "project_checkpoints": Method(ProjectRequest, CheckpointTimeline, refresh=False),
    "project_runs": Method(ProjectRequest, list[TranslationJob], refresh=False),
    "project_checkpoint_changes": Method(
        CheckpointChangesRequest, CheckpointChanges, refresh=False
    ),
    "project_checkpoint": Method(CheckpointRequest, TranslationJob),
    # The picture of the look beside the problem the assistant reported.
    "project_launch_picture": Method(
        LaunchPictureRequest, LaunchPictureFile, refresh=False
    ),
    # Assistant-led Release; the user's controls only.
    "project_release_form": Method(ReleaseFormRequest, Saved, during_close=True),
    "project_release_destination": Method(
        ReleaseDestinationRequest, ReleaseDestination, refresh=False
    ),
    "project_release_preview": Method(ReleasePreviewRequest, ReleasePreview),
    "project_release_build": Method(ReleaseBuildRequest, TranslationJob),
    # The game's GameUpdate repository and config; the user's choice only.
    "project_game_update": Method(ProjectGameUpdateRequest, GameUpdateStatus),
    "translation_attach_batch": Method(TranslationAttachBatchRequest, TranslationJob),
    "translation_resolve_uncertain": Method(
        TranslationResolveUncertainRequest, TranslationJob
    ),
    "translation_identify": Method(TranslationIdentifyRequest, Saved),
    "translation_images": Method(TranslationImagesRequest, ImageAssistantStepResult),
    "translation_movies": Method(TranslationMoviesRequest, MovieAssistantResult),
    "translation_qa": Method(TranslationQaRequest, TextQaStatus),
    "translation_qa_check": Method(
        TranslationQaCheckRequest, TextQaCheck, refresh=False
    ),
    "guided_qa_size": Method(ProjectRequest, QaSize, refresh=False),
    "guided_qa_start_over": Method(QaStartOverRequest, TextQaStatus),
    "translation_playtest": Method(TranslationPlaytestRequest, PlaytestStatus),
    "guided_playtest_capture": Method(
        PlaytestCaptureRequest, PlaytestCapture, refresh=False
    ),
    "translation_legacy": Method(TranslationLegacyRequest, Job | ExportedFiles),
    # Images
    "images_state": Method(ProjectRequest, ImageManagerState, refresh=False),
    "images_list": Method(ImagesListRequest, ImageList, refresh=False),
    "images_preview": Method(ImagesPreviewRequest, ImagePixels, refresh=False),
    "images_update": Method(ImagesUpdateRequest, ImageManagerState, during_close=True),
    "images_action": Method(ActionRequest, ImageActionResult),
    "images_adopt": Method(ForeignWorkRequest, ImageActionResult),
    "images_start_over": Method(ForeignWorkRequest, ImageActionResult),
    "images_editor_state": Method(
        ImagesEditorStateRequest, ImageEditorState, refresh=False
    ),
    "images_editor_save": Method(
        ImagesEditorSaveRequest, ImageEditorState, during_close=True
    ),
    "images_editor_action": Method(ImagesEditorActionRequest, ImageEditorActionResult),
    "images_editor_translation_state": Method(
        ProjectRequest, ImageNativeTranslationState, refresh=False
    ),
    "images_editor_translation_preview": Method(
        ImagesEditorTranslationPreviewRequest,
        ImageNativeTranslationPreview,
        refresh=False,
    ),
    "images_editor_translation_start": Method(
        ImagesEditorTranslationStartRequest, ImageNativeTranslationState
    ),
    "images_editor_translation_action": Method(
        ImagesEditorTranslationActionRequest, ImageNativeTranslationActionResult
    ),
    # Movies
    "movies_state": Method(ProjectRequest, MovieState, refresh=False),
    "movies_update": Method(MoviesUpdateRequest, MovieState, during_close=True),
    "movies_action": Method(ActionRequest, MovieActionResult),
    "movies_poster": Method(MovieRequest, MoviePoster, refresh=False),
    "movies_playable": Method(MovieRequest, MoviePlayable, refresh=False),
    # Plugins
    "plugins_state": Method(ProjectRequest, PluginState, refresh=False),
    "plugins_capture": Method(PluginsCaptureRequest, PluginCapture, refresh=False),
    "plugins_action": Method(ActionRequest, PluginActionResult),
    "plugins_continue": Method(PluginsContinueRequest, PluginActionResult),
    "plugins_task": Method(ProjectRequest, PluginActionResult),
    "plugins_apply": Method(ProjectRequest, PluginActionResult),
    "plugins_adopt": Method(ForeignWorkRequest, PluginActionResult),
    "plugins_start_over": Method(ForeignWorkRequest, PluginActionResult),
}
