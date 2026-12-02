"""The guided workflow state and its previews."""

from typing import Annotated, Literal, NotRequired, TypedDict

from dazedtl import actions
from dazedtl.api.contracts.common import (
    DocumentDrafts,
    Documents,
    EngineValue,
    Evidence,
    Phase,
    RunMode,
)
from dazedtl.api.contracts.runs import Job, RunEstimate


class FileTextRow(TypedDict):
    location: str
    text: str
    source: str | None
    truncated: bool
    reason: NotRequired[
        Annotated[
            Literal["untranslated", "help", "note"],
            "Why a line left is: still in Japanese, choice help still in Japanese, or a refusal note.",
        ]
    ]


class FileTextPreview(TypedDict):
    file: str
    origin: Literal["translated", "working", "game"]
    revision: str
    rows: list[FileTextRow]
    offset: int
    total: int
    nextOffset: int | None


type GuidedStep = Literal["setup", "context", "translate", "check", "release"]


class LayoutWidths(TypedDict):
    width: int
    faceWidth: int
    listWidth: int
    noteWidth: int
    messageRows: int


class GuidedOptions(TypedDict):
    selected: list[str]
    mode: Literal["batch", "translate"]
    engine_options: dict[str, EngineValue]
    widths: LayoutWidths
    phase1_comments: bool


class GuidedPreferences(TypedDict):
    revision: int
    values: GuidedOptions


class TextToolsForm(TypedDict):
    view: Literal["apply", "fitting", "qa", "tools"]
    focus: str
    findings_task: str
    findings: list[str]


class ReleaseNames(TypedDict):
    game: str
    patch: str


class ReleaseForm(TypedDict):
    kind: Literal["game", "patch"]
    name: str
    names: ReleaseNames
    assets: list[str]
    directory: str
    tools: PlaytestOptions


class GuidedForm(TypedDict):
    version: str
    original: str
    untranslated: bool | None
    thorough_investigation: bool
    text: TextToolsForm
    release: ReleaseForm


class PlaytestOptions(TypedDict):
    hotkey: str
    forgeHotkey: str
    uiScale: str
    editorCmd: str


class PackagedProbes(TypedDict):
    """What a patch's plugin was last found to answer, and when."""

    status: str
    at: str | None


class ReleaseArtifact(TypedDict):
    id: str
    kind: Literal["game", "patch"]
    path: str
    folder: str
    available: bool
    # Built from the game's current runtime files; None for an archive saved
    # before DazedTL recorded them.
    current: bool | None
    size: int | None
    saved: str | None
    # What its plugin's self-test answered (translation/hook_probes), for the
    # assistant; None without one, missing for any other archive.
    probes: NotRequired[PackagedProbes | None]


class GuidedFile(TypedDict):
    name: str
    title: NotRequired[str]
    default: NotRequired[bool]
    size: NotRequired[int]
    group: Literal["database", "dialogue"]


class SpeakerRule(TypedDict):
    key: str
    label: str
    decision: Literal["enable", "skip"]
    confidence: Literal["high", "medium", "low"]
    reason: str
    evidence: list[Evidence]


class SpeakerSetup(TypedDict):
    status: Literal["missing", "waiting", "invalid", "stale", "ready", "applied"]
    message: str
    reportId: str | None
    overrides: list[str]
    rules: list[SpeakerRule]


class ContextDocumentStatus(TypedDict):
    """Whether a guidance document's file holds text DazedTL can read, with
    its definition's title and kind, which say what Guidance needs."""

    exists: bool
    title: str
    kind: Literal["core", "optional", "custom"]
    reviewed: bool
    needsReview: bool
    intentionalEmpty: bool


class LayoutRecommendation(TypedDict):
    widths: LayoutWidths
    reason: str
    evidence: list[Evidence]


class ContextSetup(TypedDict):
    status: Literal["missing", "waiting", "ready", "stale", "invalid"]
    message: str
    requestId: str | None
    speakerReportId: str | None
    referencesSha256: str
    scanSha256: str | None
    revisions: dict[str, str]
    documents: dict[str, ContextDocumentStatus]
    layout: LayoutRecommendation | None
    layoutStatus: Literal["defaults", "saved"]
    layoutRevision: str
    layoutReportId: NotRequired[str | None]
    layoutApplication: NotRequired[Literal["none", "pending", "applied", "manual"]]
    layoutMessage: NotRequired[str]
    # The current request's report says the windows could not be measured.
    layoutUnmeasured: NotRequired[bool]
    # Why the current request's report could not be used.
    layoutRejected: NotRequired[str]


class ReferenceFolder(TypedDict):
    id: str
    title: str
    path: str
    available: bool


class EventTextChoice(TypedDict):
    id: str
    group: str
    details: str


class EventTextRow(TypedDict):
    key: str
    label: str
    coverage: str
    selector: Literal["ENABLED_PLUGINS_357", "ENABLED_PATTERNS_355655"] | None
    choices: list[EventTextChoice]
    builtins: list[str]
    decision: Literal["enable", "skip", "review"]
    confidence: Literal["high", "medium", "low"]
    coverageStatus: str
    reason: str
    targets: str | list[str]
    observations: list[str]
    exclusions: list[str]
    evidence: list[Evidence]


class EventTextPicker(TypedDict):
    key: Literal["ENABLED_PLUGINS_357", "ENABLED_PATTERNS_355655"]
    selected: list[str]
    baseline: list[str]
    query: str
    filter: Literal["all", "selected", "recommended"]


class EventTextState(TypedDict):
    status: Literal["missing", "waiting", "ready", "stale", "invalid"]
    message: str
    reportId: str | None
    fingerprint: str | None
    requestId: str | None
    recommended: dict[str, EngineValue]
    rows: list[EventTextRow]
    builtinHits: dict[str, list[str]]
    reading: Annotated[
        bool,
        "DazedTL is still reading the selected event files' built-in matches; builtinHits holds none yet and errors wait for them.",
    ]
    # The current findings' recommendations were saved as source choices.
    applied: bool
    errors: list[str]
    enabled: list[str]
    view: Literal["audit", "sources", "advanced-run", "variables"]
    picker: EventTextPicker | None


class PreparationStage(TypedDict):
    action: str
    label: str
    status: str
    message: str
    result: NotRequired[dict[str, object]]


class Preparation(TypedDict):
    complete: bool
    stages: list[PreparationStage]


class EngineSetting(TypedDict):
    key: str
    label: str
    type: str
    default: EngineValue
    choices: NotRequired[list[str]]
    min: NotRequired[int]
    max: NotRequired[int]


class PhaseEstimate(TypedDict):
    job: Job | None
    # None while readers still read Other event text's selected event files,
    # which leaves whether its estimate is current unknown.
    current: bool | None


class ComparisonRow(TypedDict):
    file: str
    location: str
    literal: str
    translation: str
    variables: list[str]


class Comparisons(TypedDict):
    matches: int
    unmatched: int
    files: list[str]
    message: str
    status: Literal["not_needed", "review_needed", "ready", "recovery_needed"]
    fingerprint: str | None
    rows: list[ComparisonRow]


class FileLines(TypedDict):
    """How much of a file is translated, from the file itself (see
    translation/file_lines.py)."""

    lines: Annotated[int, "Lines whose source holds Japanese."]
    translated: Annotated[int, "Lines holding no Japanese and no refusal note."]
    notes: NotRequired[
        Annotated[
            int,
            "Lines holding a refusal note an earlier run saved instead of a translation; the next run sends them again.",
        ]
    ]
    help: NotRequired[
        Annotated[
            int, "Choice help blocks still in Japanese, which Comment text translates."
        ]
    ]
    otherNotes: NotRequired[
        Annotated[
            int,
            "Refusal notes in values outside these lines, such as Other event text.",
        ]
    ]


class SourceStatus(TypedDict):
    ready: list[str]
    changed: list[str]
    retired: NotRequired[list[str]]
    noRequests: NotRequired[
        Annotated[
            dict[Phase, dict[str, str]],
            "Estimate start time per phase and file found without text to translate.",
        ]
    ]
    lines: NotRequired[
        Annotated[
            dict[str, FileLines],
            "Each Database files and Maps & events file's lines, read from its newest copy; a file that cannot be read has none.",
        ]
    ]
    counting: NotRequired[
        Annotated[
            list[str],
            "Files whose lines DazedTL is still counting, which have none in lines yet.",
        ]
    ]


class RestoreBlocker(TypedDict):
    """What a batch's restore waits for: for one undone through its
    checkpoint, the later checkpoint to undo first (kind "checkpoint"), else
    the newest later batch still in the game that changed some of its
    files."""

    id: Annotated[str, "The later batch, or the later checkpoint's commit."]
    kind: str
    files: Annotated[list[str], "The files both changed."]
    reason: NotRequired[
        Annotated[
            str,
            "Why its checkpoint can't be undone yet, as the Checkpoints tab says it.",
        ]
    ]


class PublicationStatus(TypedDict):
    id: str
    kind: str
    state: str
    files: list[str]
    recovery_errors: list[str]
    undo: Annotated[
        bool,
        "Restores in one click by undoing its checkpoint, or, interrupted, by putting its files back from the checkpoint before it; else by a reviewed restore of the copies it saved.",
    ]
    blocker: NotRequired[RestoreBlocker]


class QaLineChange(TypedDict):
    """One line of a scene correction."""

    source: str
    current: str
    correction: str


# A correction in the game, undone since, or left out by the apply that chose
# it, as a units task's correction the receipt check refuses, its reason
# saying why.
QaCorrectionState = Literal["applied", "undone", "left-out"]


class QaLeftOut(TypedDict):
    """A correction the last step that chose it left as it was."""

    id: str
    reason: Annotated[str, "The line the receipt check refused, and why."]


class QaFinding(TypedDict):
    id: str
    source: str
    current: str
    correction: str
    category: str
    severity: str
    family: Annotated[str, "The family a reviewer or lint named, or empty."]
    kind: Annotated[
        Literal["review", "lint", "glossary", "sweep", "source", "scene"],
        "How the finding came to be: a reviewer, lint, the glossary's term for another rendering, the family sweep, a source fix, or a reviewer's correction of several lines of one scene.",
    ]
    places: Annotated[int, "Lines the correction changes."]
    files: list[str]
    reason: Annotated[
        str,
        "What is wrong in one plain sentence; a task made before reviewers wrote one gives their full evidence.",
    ]
    lines: NotRequired[
        Annotated[
            list[QaLineChange],
            "A scene correction's lines, which apply and undo together; source, current and correction join them.",
        ]
    ]
    state: NotRequired[QaCorrectionState]


class QaQuestion(TypedDict):
    """A playtest or context question no evidence settled; the user keeps the
    current text or uses the reviewer's proposal."""

    id: str
    source: str
    current: str
    reason: Annotated[str, "As a finding's reason."]
    places: int
    proposal: str
    choice: NotRequired[Literal["keep", "use"]]
    state: NotRequired[QaCorrectionState]


class QaCoverage(TypedDict):
    lines: Annotated[int, "Translated lines in QA's inventory."]
    not_reviewed: Annotated[int, "Lines reviewers declined, which QA set aside."]


class QaActivity(TypedDict):
    stage: Literal["lint", "screen", "deep", "sweep", "editorial"]
    done: int
    total: int
    eta_seconds: NotRequired[int]
    one_at_a_time: NotRequired[
        Annotated[bool, "Bundles waited while reviewers took one at a time."]
    ]


class QaUnreadable(TypedDict):
    """A prepared task the app can't read or trust, for the helper's next step."""

    path: Annotated[str, "The task folder, or the file naming it when that fails."]
    error: Annotated[str, "The error as raised."]


class QaReportLine(TypedDict):
    identity: str
    file: str
    source: str
    current: str


class QaNotCorrected(TypedDict):
    """A defect a reviewer found but no correction could fix within apply's
    checks; QA reports it without asking the user."""

    id: str
    file: str
    source: str
    current: str
    reason: Annotated[str, "As a finding's reason."]
    evidence: NotRequired[
        Annotated[str, "The reviewer's full reasoning, when it says more."]
    ]
    places: int


class QaReviewNote(TypedDict):
    """A finding's or question's full review, for the History inspector."""

    id: str
    current: Annotated[str, "The line as reviewers read it, to find it by."]
    evidence: Annotated[str, "The reviewer's full reasoning."]
    editorial: NotRequired[Annotated[str, "The editorial reviewer's note."]]


class QaUntranslatedText(TypedDict):
    pointer: str
    kind: str
    text: str


class QaUntranslatedSource(TypedDict):
    """One file's or plugin's Japanese that was never translated."""

    kind: Annotated[
        Literal["data", "custom", "plugin"],
        "Game data without a saved original, a custom data file, or plugin settings.",
    ]
    file: str
    plugin: NotRequired[str]
    count: int
    # Whether players can reach a custom file's or plugin's text: something
    # calls the plugin, it changes the game's screens itself, its file could
    # not be read, nothing calls it, or no turned-on plugin reads the file.
    reach: NotRequired[Literal["called", "runs", "unknown", "uncalled", "unread"]]
    evidence: NotRequired[Annotated[str, "What the reach rests on."]]
    texts: Annotated[list[QaUntranslatedText], "Its first texts."]


class QaInterfaceText(TypedDict):
    """Text the game squeezes or cuts off that QA holds no line of, such as a
    plugin's menu command."""

    text: str
    title: Annotated[str, "The captured screen that shows it."]


class QaReport(TypedDict):
    """What QA could not cover, for the History inspector."""

    not_reviewed: list[QaReportLine]
    not_corrected: list[QaNotCorrected]
    notes: Annotated[
        list[QaReviewNote], "Each correction's and question's full review."
    ]
    not_translated: list[QaUntranslatedSource]
    interface_outside: list[QaInterfaceText]
    interface_error: NotRequired[str]


class QaFocusSize(TypedDict):
    """About how much one focus of Text QA's review reads in the game."""

    lines: int
    scenes: Annotated[int, "Event command lists holding the dialogue it reads."]


class QaSize(TypedDict):
    """How much Text QA's review reads in the game, for the usage note shown
    before it starts (translation/qa_size)."""

    counting: Annotated[bool, "A big game is still being counted."]
    focuses: Annotated[
        dict[str, QaFocusSize] | None,
        "Each focus's size by its key; None before the game has text to count.",
    ]


class TextQaOperation(TypedDict):
    kind: Literal["prepare", "apply", "undo", "reapply", "checkpoint"]
    id: str
    status: str
    message: str


class QaLabel(TypedDict):
    """Text the game squeezes or cuts off on a screen QA captured that QA
    holds no line of, for an Assistant-led assistant to shorten."""

    text: str
    title: Annotated[str, "The captured screen that shows it."]
    capture: Annotated[str, "The screen's capture file."]
    squeezed: NotRequired[
        Annotated[float, "The share of the width it needs the game drew it in."]
    ]
    clipped: NotRequired[Annotated[bool, "Its end is cut off at its window's edge."]]


class QaOutsideFile(TypedDict):
    file: Annotated[str, "A game file the census finds their text in."]
    units: int


class QaOutside(TypedDict):
    """The units an Assistant-led RPG Maker game's run translated that Text
    QA's review leaves out, which qa --check checks instead."""

    units: int
    files: list[QaOutsideFile]
    open: NotRequired[
        Annotated[
            int,
            "Hits of qa --check's current report of them waiting for a correction or answer.",
        ]
    ]


class TextQaStatus(TypedDict):
    """Where the game's text QA stands, for the assistant's project helper."""

    focus: str
    task: str
    stage: str
    current: bool
    applied: bool
    findings: Annotated[int, "Findings with a correction."]
    questions: Annotated[int, "Open playtest or context questions."]
    message: str
    next: Annotated[str, "The step to run next."]
    progress: Annotated[dict[str, object], "The engine's checkpoint status."]
    labels: NotRequired[
        Annotated[
            list[QaLabel],
            "Assistant-led only: squeezed labels the assistant shortens before apply.",
        ]
    ]
    untranslated: NotRequired[
        Annotated[
            int,
            "Assistant-led only: never-translated text players can reach in the census's scope, which the assistant translates before apply.",
        ]
    ]
    outside: NotRequired[
        Annotated[
            QaOutside,
            "Assistant-led on RPG Maker only: translated units its review leaves out, which qa --check checks before the qa phase is complete.",
        ]
    ]
    left_out: NotRequired[
        Annotated[
            list[QaLeftOut],
            "Corrections the last apply, undo or apply again that chose them left as they were.",
        ]
    ]
    operation: NotRequired[TextQaOperation]
    report: NotRequired[Annotated[str, "The saved findings file."]]


class TextQaCheck(TypedDict):
    """Text QA's text-only rules over an Assistant-led game's exported
    translations, for an engine Text QA can't read."""

    report: Annotated[str, "The project-relative file listing each hit."]
    lines: Annotated[int, "Exported units with a translation."]
    hits: Annotated[int, "Hits: one per rule and distinct line."]
    open: Annotated[int, "Hits neither corrected nor answered."]
    answered: int
    rules: Annotated[dict[str, int], "Open hits by rule."]
    next: Annotated[str, "The step to run next."]


class QaState(TypedDict):
    current: bool
    # This task's findings were applied, that batch was not restored and
    # nothing QA made since, such as a follow-up round's finding, waits.
    applied: bool
    task: NotRequired[str]
    status: dict[str, object]
    message: str
    findings: list[QaFinding]
    questions: list[QaQuestion]
    # Corrections the last step that chose them left as they were, with why.
    left_out: NotRequired[list[QaLeftOut]]
    coverage: NotRequired[QaCoverage]
    activity: NotRequired[QaActivity]
    # An update changed QA's rules while this task was in review: it is
    # outdated and QA is prepared again. A finished task stays current.
    rules_changed: NotRequired[bool]
    # When this task was prepared; preparing again resumes a task, keeping it.
    prepared_at: NotRequired[str]
    # When its review last moved, such as a reviewer taking or handing in a
    # bundle, or preparing it again.
    updated_at: NotRequired[str]
    # The prepared task can't be read or trusted, so QA is blocked; message
    # says why, and preparing again sets it aside.
    unreadable: NotRequired[QaUnreadable]


class PlaytestSeen(TypedDict):
    """Where the playtest's tour saw a problem on screen."""

    stop: str
    scene: NotRequired[str]
    capture: NotRequired[Annotated[str, "Its capture, for guided_playtest_capture."]]


class PlaytestText(TypedDict):
    """One string of a grouped problem, such as a plugin's Japanese."""

    pointer: NotRequired[str]
    line: NotRequired[int]
    text: str
    reach: NotRequired[str]
    evidence: NotRequired[str]
    seen: NotRequired[PlaytestSeen]


type PlaytestFix = Literal["text-qa", "translate", "plugin-files", "game"]


class PlaytestProblem(TypedDict):
    kind: Annotated[
        Literal["crash", "japanese", "fit", "codes"],
        "The game stops, Japanese shows, text doesn't fit, or a name or code is lost.",
    ]
    check: Annotated[str, "Which check found it."]
    file: Annotated[
        str, "Game-relative path, or empty when the tour saw it with no file."
    ]
    note: str
    fix: Annotated[
        PlaytestFix, "The task that fixes it; game means the game's own code or data."
    ]
    pointer: NotRequired[str]
    line: NotRequired[int]
    plugin: NotRequired[str]
    text: NotRequired[str]
    original: NotRequired[str]
    count: NotRequired[Annotated[int, "Strings a grouped problem covers."]]
    reach: NotRequired[str]
    evidence: NotRequired[str]
    window: NotRequired[str]
    rows: NotRequired[int]
    codes: NotRequired[list[str]]
    reaches: NotRequired[dict[str, int]]
    texts: NotRequired[Annotated[list[PlaytestText], "Its first strings."]]
    seen: NotRequired[PlaytestSeen]
    new: NotRequired[Annotated[bool, "The previous playtest did not find it."]]
    review: NotRequired[
        Annotated[
            Literal["reviewing", "reviewed", "waiting", "outside", "off"],
            "Where text QA stands on a problem it corrects: in its review now, reviewed, waiting for QA to run again, outside the lines its focus holds, or off: an Assistant-led project whose Options turn the review off.",
        ]
    ]


class PlaytestStop(TypedDict):
    id: str
    title: NotRequired[str]
    status: Literal["done", "failed", "skipped", "not-reached", "running"]
    note: NotRequired[str]


class PlaytestCoverage(TypedDict):
    stops: list[PlaytestStop]
    reached: int
    messages: int
    choices: int
    battle_lines: int
    scenes: Annotated[int, "Screens the tour opened."]


class PlaytestSince(TypedDict):
    """Against the playtest before it: problems fixed, and problems new."""

    fixed: int
    new: int


class PlaytestState(TypedDict):
    """The latest release playtest of the game."""

    current: Annotated[bool, "The game's data and plugins are as it played them."]
    problems: list[PlaytestProblem]
    gaps: Annotated[list[str], "What the playtest could not reach or read."]
    report: NotRequired[str]
    finished_at: NotRequired[str]
    seconds: NotRequired[float]
    played: NotRequired[
        Annotated[bool, "The tour ran; false when only the files were checked."]
    ]
    complete: NotRequired[bool]
    coverage: NotRequired[PlaytestCoverage]
    since: NotRequired[PlaytestSince]
    unreadable: NotRequired[str]
    settled: Annotated[
        bool,
        "Nothing plays the game, the latest report is of the game as it is, and "
        "no text problem waits for QA; a report that could not play settles it "
        "once no crash stops it. MV/MZ's QA task finishes then.",
    ]
    stopping: Annotated[
        int,
        "Crashes that stop the game before the playtest can play it, which the "
        "assistant fixes; none once it played.",
    ]
    waiting: Annotated[
        int, "Text problems in a current report that wait for QA's next round."
    ]


class PlaytestOperation(TypedDict):
    id: str
    status: str
    message: str


class LayoutProbe(TypedDict):
    title: str
    fits: Annotated[
        bool, "Every row shows, with the check's headroom spare after the widest line."
    ]
    widest: Annotated[int, "Pixels the widest line takes."]
    room: Annotated[int, "Pixels the window gives a line."]
    spare: NotRequired[Annotated[int, "Pixels left after the widest line."]]
    spareCharacters: NotRequired[
        Annotated[int, "Whole characters left after the widest line."]
    ]
    suggested: NotRequired[
        Annotated[int, "The most characters that keep the headroom spare."]
    ]
    lines: int
    rows: Annotated[int, "Rows the window shows."]
    capture: NotRequired[Annotated[str, "The capture's file."]]


class FallbackGlyph(TypedDict):
    character: str
    code: str
    count: Annotated[int, "How often the game's text holds it."]
    counted: Annotated[int, "Characters the fitter counts it as."]
    pixels: NotRequired[Annotated[int, "Pixels the game's message window draws it."]]
    drawn: NotRequired[
        Annotated[float, "Characters the game's message window draws it as."]
    ]


class LayoutFallback(TypedDict):
    """The game's main font and the characters of its text it lacks."""

    font: NotRequired[str]
    fallbackFonts: NotRequired[str]
    unread: NotRequired[Annotated[str, "Why the font's characters were not read."]]
    glyphs: NotRequired[list[FallbackGlyph]]
    more: NotRequired[Annotated[int, "Lacking characters past the listed ones."]]


class LayoutLine(TypedDict):
    text: str
    pixels: Annotated[int, "Pixels the line takes."]
    spare: Annotated[
        int, "Pixels the box leaves after it; below 0 it is cut or squeezed."
    ]
    spareCharacters: NotRequired[Annotated[int | None, "The same in characters."]]


class LayoutNarrower(TypedDict):
    note: str
    characters: NotRequired[Annotated[int, "Characters the box holds."]]
    width: NotRequired[Annotated[int, "The Line width its text is fitted to."]]
    room: NotRequired[Annotated[int, "Pixels the box gives its widest line."]]
    pixels: NotRequired[Annotated[int, "Pixels that line takes."]]


class LayoutBox(TypedDict):
    """A text box the game draws text in: a window of a screen, apart for
    each Line widths entry its text is fitted to."""

    id: str
    scene: str
    window: NotRequired[str]
    area: NotRequired[Annotated[str, "The Line widths entry its text is fitted to."]]
    plugin: NotRequired[Annotated[str, "The plugin whose code drew its tightest line."]]
    room: NotRequired[Annotated[int, "Pixels it gives a line."]]
    characters: NotRequired[
        Annotated[int | None, "Characters it holds, as Line widths count them."]
    ]
    font: NotRequired[str]
    lines: NotRequired[Annotated[int, "Lines it drew."]]
    line: NotRequired[Annotated[LayoutLine | None, "Its tightest translated line."]]
    narrower: NotRequired[LayoutNarrower]
    seen: NotRequired[Annotated[bool, "False for a box nothing could show."]]
    shown: NotRequired[Annotated[bool, "Shown and captured anew by this check."]]
    why: NotRequired[Annotated[str, "Why it was shown, skipped or not seen."]]
    capture: NotRequired[Annotated[str, "The capture's file."]]


class LayoutBudget(TypedDict):
    """The narrowest box whose text is fitted to one Line widths entry."""

    box: NotRequired[str]
    characters: NotRequired[int]
    suggested: NotRequired[
        Annotated[int, "The most characters that keep the headroom spare there."]
    ]
    boxes: NotRequired[Annotated[int, "Boxes fitted to the entry the check saw."]]
    note: NotRequired[
        Annotated[
            str, "A width below the smallest Line width, or a check that stopped early."
        ]
    ]
    seen: NotRequired[bool]
    why: NotRequired[str]


class LayoutCheck(TypedDict):
    """English shown at given widths in the game's own windows, and every
    text box the game draws text in."""

    operation: NotRequired[PlaytestOperation]
    finished_at: NotRequired[str]
    widths: NotRequired[dict[str, int]]
    probes: NotRequired[list[LayoutProbe]]
    headroom: NotRequired[Annotated[int, "Characters each width keeps spare."]]
    fallback: NotRequired[LayoutFallback]
    missing: NotRequired[list[dict[str, str]]]
    unavailable: NotRequired[str]
    boxes: NotRequired[list[LayoutBox]]
    budgets: NotRequired[dict[str, LayoutBudget]]
    shown: NotRequired[Annotated[int, "Boxes this check showed and captured anew."]]
    skipped: NotRequired[
        Annotated[int, "Boxes it measured or answered as the record proved them."]
    ]
    answered: NotRequired[
        Annotated[str, "When the record it answered from was made; it started nothing."]
    ]
    unfinished: NotRequired[
        Annotated[str, "Why the check stopped before it reached every screen."]
    ]


class PlaytestFixCheck(TypedDict):
    finished_at: str
    fixed: Annotated[
        int, "Problems of the last playtest the play with the fixes no longer found."
    ]
    new: int
    reason: NotRequired[Annotated[str, "Why the fixes stayed out of the game."]]
    publication: NotRequired[
        Annotated[str, "The batch that wrote them, which History restores."]
    ]


class PlaytestFixes(TypedDict):
    """The plugin that carries the assistant's fixes for the game's own code."""

    file: Annotated[str, "The working copy the assistant edits."]
    in_game: Annotated[
        bool, "The game has the working copy as it is, and its main.js loads it."
    ]
    other_in_game: NotRequired[
        Annotated[
            bool,
            "The game's main.js loads fixes other than the working copy, such as an older copy.",
        ]
    ]
    check: NotRequired[PlaytestFixCheck]


class PlaytestStatus(TypedDict):
    """Where the release playtest stands, for the assistant's project helper."""

    current: bool
    finished_at: str
    problems: Annotated[dict[str, int], "Problems by the task that fixes them."]
    waiting: Annotated[
        int,
        "Problems in translated text a complete QA task does not hold, for QA's next round.",
    ]
    settled: Annotated[
        bool, "The final check's playtest is done; QA's task finishes then."
    ]
    seen: Annotated[int, "Problems the tour saw on screen."]
    gaps: int
    reached: Annotated[str, "Stops reached, as 'done of total'."]
    next: Annotated[str, "The step to run next."]
    stops: Annotated[int, "Saved stops every run visits after the standard tour."]
    fixes: PlaytestFixes
    operation: NotRequired[PlaytestOperation]
    report: NotRequired[Annotated[str, "The saved report file."]]
    layout: NotRequired[LayoutCheck]


class PlaytestCapture(TypedDict):
    url: Annotated[str, "A data URL of the JPEG."]


class TextMisfit(TypedDict):
    file: str
    pointer: Annotated[str, "The text's JSON pointer in the file."]
    reason: Annotated[
        str, "Why it does not fit, such as needs 5 rows; its window shows 4."
    ]


class TextFitState(TypedDict):
    # New Line widths wait to fit the applied text until nothing else runs
    # and Git can take it; the job is the newest fit of it.
    pending: bool
    waiting: Annotated[
        str,
        "Why a pending fit waits on the game's Git checkout, such as a game "
        "update's unfinished merge, or empty.",
    ]
    job: str | None
    misfits: Annotated[
        list[TextMisfit],
        "The first texts the newest fit could not fit even wrapped again, "
        "while the game holds its text: until new widths or another write.",
    ]
    misfit_count: int


class Readiness(TypedDict):
    publications: list[PublicationStatus]
    restored: Annotated[
        list[str],
        "Every text batch restored since it was applied, by id, so History "
        "marks its row undone.",
    ]
    qa: QaState
    playtest: PlaytestState
    outputs: list[str]
    applied: list[str]
    unapplied: list[str]
    runtime_edited: list[str]
    text_fit: TextFitState
    delivery_available: bool


class ToolStatus(TypedDict):
    installed: bool
    present: bool
    message: str


class PlaytestTools(TypedDict):
    inspector: ToolStatus
    forge: ToolStatus


class AcePacking(TypedDict):
    required: bool
    current: bool
    message: str


class ReferenceSummary(TypedDict):
    id: str
    title: str


class GuidedProvider(TypedDict):
    connection: str
    model: str
    defaultMode: RunMode
    # Why the connection cannot run Batch, "" when it can or none is ready;
    # the method then reads and runs as Live.
    batchUnavailable: str
    # Why whether it runs Batch isn't read yet, "" once it is; the method
    # keeps Batch and estimates wait.
    batchUnread: str
    ready: bool
    enabled: bool


class FullEstimateTask(TypedDict):
    """One Translate task's share of the whole game's estimate."""

    phase: Literal["database", "dialogue", "advanced"]
    files: int
    # Other event text with no source chosen has nothing to translate.
    noSources: bool
    requests: int
    inputTokens: int
    outputTokens: int
    liveCost: float
    # With prompt caching where the provider offers it.
    batchCost: float
    # The most a Batch costs, with no cached instruction reused; estimates
    # saved before it was added hold batchNocacheCost instead.
    batchMaxCost: NotRequired[float]
    promptCache: bool
    # Claude's own token count could not run, so its input is approximate.
    approximateInput: bool
    # Thinking tokens are billed as output and cannot be predicted.
    unestimatedThinking: bool


class FullEstimateResult(TypedDict):
    model: str
    batchSupported: bool
    tasks: list[FullEstimateTask]


class FullEstimateTaskProgress(TypedDict):
    """Where one task of a working whole-game estimate stands."""

    phase: Literal["database", "dialogue", "advanced"]
    # Waiting for its turn, starting its worker, estimating its files, priced
    # by Claude's own count, or done.
    state: Literal["waiting", "starting", "estimating", "counting", "done"]
    # Its files estimated so far and its file count.
    current: int
    total: int
    # Seconds it took, once done.
    took: float | None


class FullEstimateProgress(TypedDict):
    """Where a working whole-game estimate stands: copying the game's text
    before any task, then each task with files to estimate, in order."""

    copying: bool
    tasks: list[FullEstimateTaskProgress]


class FullEstimate(TypedDict):
    """Context's whole-game cost estimate: the newest attempt's state and the
    newest saved result, current while every task's inputs are unchanged."""

    status: Literal["none", "working", "complete", "failed", "stopped"]
    message: str
    # When the newest attempt started, where it stands while working, and
    # whether Stop was clicked.
    started: str | None
    progress: FullEstimateProgress | None
    stopping: bool
    result: FullEstimateResult | None
    finished: str | None
    # Seconds the saved estimate took, as a guide to the next one.
    took: float | None
    # None while readers still read Other event text's selected event files.
    current: bool | None


class GuidedState(TypedDict):
    eventText: EventTextState
    fullEstimate: FullEstimate
    contextDocument: str
    contextSetup: ContextSetup
    speakerSetup: SpeakerSetup
    speakerScan: SpeakerScan
    projectId: str
    source: str
    engine: Literal["MVMZ", "ACE"]
    dataPath: str
    encrypted: list[str]
    hasPlugins: bool
    step: GuidedStep
    task: str | None
    positions: dict[GuidedStep, str | None]
    form: GuidedForm
    preparation: Preparation
    preferences: GuidedPreferences
    optionsDraft: GuidedPreferences | None
    engineSchema: list[EngineSetting]
    files: list[GuidedFile]
    selection: list[str]
    importedFiles: list[str]
    collectionError: str
    operations: list[Job]
    run: Job | None
    runs: list[Job]
    activeJobId: str | None
    phase: Phase
    phaseFiles: list[str]
    estimates: dict[Phase, PhaseEstimate]
    phaseRuns: dict[Phase, Job]
    comparisons: Comparisons
    sourceStatus: SourceStatus
    readiness: Readiness
    documents: Documents
    drafts: DocumentDrafts
    tools: PlaytestTools | None
    artifacts: list[ReleaseArtifact]
    acePacking: AcePacking
    references: list[ReferenceSummary]
    referenceFolders: list[ReferenceFolder]
    provider: GuidedProvider


class ShowTextHeader(TypedDict):
    faceName: str
    faceIndex: int
    name: str


class HeaderFlag(TypedDict):
    kind: Literal["face", "self-address", "pronoun", "sound-effect", "unnamed-line"]
    file: str
    pointer: str
    faceName: str
    faceIndex: int
    name: str
    text: str
    evidence: str
    # The setup assistant's decision after checking the scene, and its reason.
    decision: Literal["fixed", "kept"] | None
    reason: str
    fixedTo: ShowTextHeader | None


class HeaderCheck(TypedDict):
    total: int
    fixed: int
    kept: int
    flags: list[HeaderFlag]


class SpeakerScan(TypedDict):
    job: Job | None
    available: bool
    current: bool
    names: list[str]
    actorNames: dict[str, str]
    variableActorIds: dict[str, int]
    # Likely Show Text header slips; null for a scan saved before the check.
    headers: HeaderCheck | None
    files: int
    path: str | None
    savedAt: str | None
    issue: str


class PublicationChange(TypedDict):
    path: str
    destination: str
    before: Annotated[str | None, "None for a file the batch adds."]
    after: Annotated[str | None, "None for a file the batch takes out."]
    size: int
    later_edits: bool
    # Translate's Apply: the task whose run saved the file's newest copy.
    task: NotRequired[Phase]
    # A restore's review compares the text; other publications list files.
    diff: NotRequired[str]
    truncated: NotRequired[bool]
    before_text: NotRequired[str]
    after_text: NotRequired[str]


class PreviewRun(TypedDict):
    model: str
    connection: str
    mode: str


class PreviewEstimate(TypedDict):
    jobId: str
    fingerprint: str
    value: RunEstimate
    model: str
    connection: str
    repeatSubmission: NotRequired[bool]


class PackageExclusion(TypedDict):
    path: str
    reason: str


class PackageSummary(TypedDict):
    included: int
    excluded: int
    exclusions: NotRequired[list[PackageExclusion]]
    updater: NotRequired[str]
    generated: NotRequired[list[str]]


# The registry builds the names' Literal from its rows, which only a run sees.
type GuidedAction = actions.GuidedAction  # pyright: ignore[reportInvalidTypeForm]
type ActionFamily = actions.Family


class ActionView(TypedDict):
    """An action's row in the registry, as the renderer reads it."""

    label: str
    family: ActionFamily
    restorable: bool
    reports_outcome: bool
    step: NotRequired[str]
    counterpart: NotRequired[GuidedAction]


class Preview(TypedDict):
    publication: NotRequired[list[PublicationChange]]
    run: NotRequired[PreviewRun | None]
    estimate: NotRequired[PreviewEstimate | None]
    package: NotRequired[PackageSummary | None]
    overwrite: NotRequired[bool]
    game_version: NotRequired[str | None]
    additions: NotRequired[list[str]]
    token: str
    label: str
    destination: str
    files: int
    action: GuidedAction
    paths: list[str]
    confirmation: bool
    options: dict[str, object]


class EventTextRequest(TypedDict):
    request: dict[str, object] | None
    findings: EventTextState


class SkillText(TypedDict):
    text: str


class OutputFolder(TypedDict):
    path: str


class ReleaseDestination(TypedDict):
    """Why a release ZIP cannot be written to the chosen path, or empty, and
    whether the archive name alone or the whole path is at fault."""

    error: str
    field: Literal["", "name", "path"]
