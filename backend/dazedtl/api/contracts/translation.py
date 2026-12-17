"""Len's method translation projects and runs, and backups from before checkpoints."""

from typing import Literal, NotRequired, TypedDict

import typing_extensions

from dazedtl.api.contracts.common import DocumentDrafts, Documents
from dazedtl.api.contracts.guided import (
    PackageSummary,
    QaOutside,
    QaState,
    ReleaseArtifact,
    ReleaseNames,
)
from dazedtl.api.contracts.runs import LegacyRun
from dazedtl.api.contracts.settings import Forge


class TranslationOptions(TypedDict):
    mode: Literal["agent", "live", "batch"]
    instructions: str
    include_images: bool
    # Whether the assistant's job subtitles the game's movies too.
    include_movies: bool
    include_glossary_base: bool
    install_forge: bool
    install_gameupdate: bool
    install_tl_inspector: bool
    thorough_investigation: bool
    # What Text QA reviews after injection, or only its checks.
    text_qa: Literal["release", "database", "dialogue", "risky-codes", "checks"]


class ProjectOptions(TypedDict):
    options: TranslationOptions
    revision: str
    initialized: bool


class QuoteRates(TypedDict):
    input: float
    output: float
    source: str
    # An OpenRouter route's Batch rates, as its openrouterBatch policy
    # prices them; the renderer shows none of them.
    batch_input: NotRequired[float]
    batch_output: NotRequired[float]
    # A cache read's price as a multiple of input, where the route's own
    # model list sets it (settings/opencode cache_read_multiple).
    cache_read_multiple: NotRequired[float]
    # Only in quotes of older runs, which froze the Batch discount;
    # compatibility/estimate_prices decides it now.
    batch_factor: NotRequired[float | None]


class TranslationQuote(TypedDict):
    requests: int
    units: int
    input_tokens: int
    output_tokens: int
    cost: float
    live_cost: float
    # For Claude, the most a Batch costs, with every cached instruction
    # written again; batch_cost_reused when each one is reused.
    batch_cost: float | None
    batch_cost_reused: NotRequired[float]
    # OpenAI's automatic cache, counted for pricing the quote again.
    cache_read_tokens: NotRequired[int]
    cacheable_tokens: NotRequired[int]
    # The model thinks, billed as output the quote cannot predict.
    unestimated_thinking_tokens: NotRequired[bool]
    # The thinking effort the run sends (settings/effort summary).
    thinking_effort: NotRequired[str]
    # The price rules it was priced under (translation/repricing); quotes
    # before it name none.
    price_rules: NotRequired[int]
    # The rule its output tokens were counted by
    # (estimate_prices.OUTPUT_RULES_VERSION); quotes before it name none.
    output_rules: NotRequired[int]
    model: str
    provider: str
    # The Batch provider that priced it, None for a route without one
    # (translation/repricing.quote_route); quotes before it name none.
    route: NotRequired[str | None]
    basis: str
    rates: QuoteRates


class TranslationBatch(TypedDict):
    id: str
    state: str
    # The run's requests this Batch holds.
    requests: int
    api_status: NotRequired[str]
    counts: NotRequired[dict[str, int]]
    # The error class of a provider cancellation that failed.
    cancel_error: NotRequired[str]


class TranslationIssue(TypedDict):
    id: str
    # The request's position in the run, as translation_request reads it.
    index: int
    state: str
    message: str


class QaRequest(TypedDict):
    id: str
    index: int
    notes: int


class RunWorker(TypedDict):
    """A worker of an Assistant only run handed to workers (claims)."""

    worker: str
    # The AI helper it runs on, whose declines it shares.
    helper: str
    # The request it holds, since when, and whether it stopped answering.
    holds: str | None
    since: str | None
    stalled: bool
    saved: int
    characters: int
    run_over: bool


class WorkerStart(TypedDict):
    """A worker the orchestrator starts, with its one-line prompt."""

    worker: str
    prompt: str


class TranslationJob(TypedDict):
    id: str
    project_id: str
    kind: Literal["translation", "operation"]
    action: NotRequired[str | None]
    # The checkpoint a Checkpoints operation goes back to, undoes or copies.
    target: NotRequired[str | None]
    label: str
    status: str
    message: str
    created: str
    updated: str
    mode: NotRequired[Literal["agent", "live", "batch"] | None]
    quote: TranslationQuote | None
    approval_token: str
    approved: bool
    app_approved_at: str | None
    # Only on an estimate waiting for approval in a project's state: it is
    # outdated by the settings it priced, or by a pricing fix its counts
    # can't be priced again by (translation/repricing).
    settings_changed: NotRequired[bool]
    pricing_changed: NotRequired[bool]
    # Only on an Assistant-led estimate waiting for approval in a project's
    # state: its assistant still holds the extraction phase, so the text it
    # was organized from may change and approval waits (phases.preparing).
    preparing: NotRequired[bool]
    # Only in a project's state: the project's pages show it, as one of its
    # method that is still current (Translation.job_views).
    own: NotRequired[bool]
    # A change to the translations ended it, so it can't be resumed
    # (RunStore.retire).
    superseded: bool
    result: dict[str, object] | None
    usage: dict[str, float]
    # The recorded usage priced at the run's rates in a project's state;
    # None when the provider reports its own charge or the rates are unknown.
    usage_cost: NotRequired[float | None]
    counts: dict[str, int]
    units: int
    accepted_units: int
    # Lines the assistant declined that no run has translated yet.
    declined_units: int
    # The Assistant only run whose declined requests this API run translates.
    finishes: str | None
    requests: int
    stop_requested: bool
    cancel_requested: bool
    can_cancel_provider: NotRequired[bool]
    # Approved, it stopped sending with requests it has not sent and none at
    # the provider, so a cancel gives them up here (RunStore.give_up).
    held_back: bool
    batches: list[TranslationBatch]
    issues: list[TranslationIssue]
    qa_requests: NotRequired[list[QaRequest]]
    # Only from the helper's run, accept and decline of an Assistant only
    # run: who the caller is and its next move, and for the orchestrator of
    # a run handed to workers its workers and those to start (claims).
    role: NotRequired[Literal["orchestrator", "translator"]]
    next: NotRequired[str]
    workers: NotRequired[list[RunWorker]]
    start: NotRequired[list[WorkerStart]]


class ProgressMetric(TypedDict):
    total: int | None
    discovered: NotRequired[int]
    translated: int
    reviewed: int
    corpus_sha256: NotRequired[str]


class ProgressMetrics(TypedDict):
    text: ProgressMetric
    images: ProgressMetric
    # Only while the project's options include movie subtitles.
    movies: NotRequired[ProgressMetric]


class ActiveTime(TypedDict):
    """Cumulative active seconds the helper reported."""

    translated: NotRequired[float]
    reviewed: NotRequired[float]


class ProgressSample(TypedDict):
    corpus: str
    timing: ActiveTime
    translated: int
    reviewed: int


class RemainingEstimate(TypedDict):
    low_minutes: float
    high_minutes: float
    basis: str


class ArtifactFingerprint(TypedDict):
    path: str
    sha256: str
    size: int
    mtime_ns: int


class TranslationProgress(TypedDict):
    schema: int
    updated_at: str | None
    scope_sha256: str
    phase: str | None
    phases: dict[str, str]
    metrics: ProgressMetrics
    warnings: NotRequired[list[str]]
    blocker: str
    next_action: str
    evidence: list[ArtifactFingerprint]
    timing: NotRequired[ActiveTime]
    history: NotRequired[list[ProgressSample]]
    estimates: NotRequired[dict[str, RemainingEstimate]]


class OptionsDraft(TypedDict):
    options: TranslationOptions
    revision: str


class TranslationDrafts(TypedDict):
    options: OptionsDraft | None
    documents: DocumentDrafts


class GitStatus(TypedDict):
    configured: bool
    selected_root: str
    repo_root: str | None
    game_prefix: str
    original_exists: bool
    translation_exists: bool
    original_version: str | None
    translation_version: str | None
    original_commit: str | None
    translation_commit: str | None
    translation_branch: str | None
    current_branch: str | None
    worktree_clean: bool
    pending_cherry_pick: bool
    pending_operations: list[str]
    git_available: bool
    asset_sync_pending: bool
    # With assets pending, whether the update reached the translation: Finish
    # copies the assets, otherwise Cancel restores the version before it.
    asset_update_applied: bool
    asset_manifest_available: bool
    asset_baseline_repair_needed: bool
    applied_update_version: str | None
    preserve_game_files: bool
    available_original_refs: list[str]


class StartedOver(TypedDict):
    at: str
    # The game-relative folder holding the attempt set aside.
    archive: str


class DeliveryRecord(TypedDict):
    path: str
    commit: str
    game_version: str
    updater_stamp: bool
    files: NotRequired[int]


class VersionUpdate(TypedDict):
    version: str
    complete: bool


class Lifecycle(typing_extensions.TypedDict, extra_items=object):
    """Saved lifecycle evidence; further keys are internal to the backend,
    such as the backup records projects set up before their original files
    were kept in Git still hold."""

    version: int
    delivery: NotRequired[DeliveryRecord]
    incoming_version: NotRequired[str]
    version_update: NotRequired[VersionUpdate]
    discarded_release: NotRequired[str]
    # When the user last started over; earlier runs belong to that attempt.
    started_over: NotRequired[StartedOver]


class ConnectionSummary(TypedDict):
    name: str
    model: str
    # Whether its server bills nothing, as LM Studio's doesn't.
    free: bool


class ScopeRuleCount(TypedDict):
    # Built into DazedTL, or written by the user's assistant.
    by: Literal["tool", "assistant"]
    kind: str
    field: str
    reason: str
    file: NotRequired[str]
    # How many exact runs the rule names, when it names them.
    values: NotRequired[int]
    runs: int


class UncoveredField(TypedDict):
    kind: str
    field: str
    runs: int


class UnsentCoverage(TypedDict):
    """The census's lines of Japanese punctuation without letters that no
    rule sets aside, in runs, and how many units hold, which DazedTL writes
    without a request; outside coverage."""

    runs: int
    extracted: int


class Coverage(TypedDict):
    """How the tool's census of the game's Japanese text is covered, in
    Japanese runs: extracted, set aside by a rule, or not extracted."""

    runs: int
    extracted: int
    set_aside: int
    uncovered: int
    untraced: int
    unit_runs: int
    rules: list[ScopeRuleCount]
    stale: bool
    source: Literal["tool", "assistant_dump"]
    needs_dump: list[str]
    unreadable: int
    uncovered_fields: list[UncoveredField]
    # Absent from coverage organize saved before it counted them.
    unsent: NotRequired[UnsentCoverage]
    checked_at: NotRequired[str]


class GameUpdateValues(TypedDict):
    forge: Forge
    host: str
    owner: str
    repo: str
    branch: str


class GameUpdateStatus(TypedDict):
    """Where a game's gameupdate/patch-config.txt stands.

    absent: the game has no GameUpdate; unconfigured: no owner in Settings;
    needs_repo: the game's repository is unknown; pending: DazedTL writes it
    next; edited: changed after DazedTL wrote it, with other values; ready;
    unavailable: its status could not be read (see message).
    """

    state: Literal[
        "absent",
        "unconfigured",
        "needs_repo",
        "pending",
        "edited",
        "ready",
        "unavailable",
    ]
    message: str
    # Whether the game holds GameUpdate's scripts.
    installed: bool
    # The repository the game's settings keep, and the one origin suggests.
    repo: str
    suggested: str
    # What DazedTL writes; its repository is empty while unknown.
    values: GameUpdateValues | None
    # The complete values in the file, which players get.
    file: GameUpdateValues | None
    placeholder: bool
    differences: list[Literal["forge", "host", "owner", "repo", "branch"]]
    # Values the game sets itself instead of following Settings.
    overrides: list[Literal["forge", "host", "owner", "branch"]]
    # Why no Git remote is where players download from, or "".
    remote: str


class AssistantReleaseForm(TypedDict):
    """The Assistant-led Release options the user last chose."""

    kind: Literal["game", "patch"]
    name: str
    names: ReleaseNames
    directory: str


class AssistantRelease(TypedDict):
    form: AssistantReleaseForm
    # The last clean game ZIP Release built and the last patch ZIP, wherever
    # it was saved.
    artifacts: list[ReleaseArtifact]


class ReleasePreview(TypedDict):
    """The review of an Assistant-led release ZIP, and the plan its build
    runs."""

    action: Literal["release", "release_patch"]
    label: str
    destination: str
    files: int
    paths: list[str]
    package: PackageSummary
    overwrite: bool
    game_version: str | None
    # Why the patch isn't of a finished translation, in the user's terms,
    # which a patch is built without; empty for a game ZIP.
    unfinished: list[str]
    plan: str
    sha256: str


class ManualFile(TypedDict):
    """The translation file a Manual project last loaded
    (translation/manual)."""

    name: str
    path: str
    sha256: str
    loaded: str
    lines: int
    scenes: int
    # The file's translations the project holds since it loaded.
    translations: int
    # The digest of the units it became, which runs are compared with.
    units_sha256: NotRequired[str]


class ManualState(TypedDict):
    loaded: ManualFile | None


class SkippedLine(TypedDict):
    id: str
    reason: str


class GlossaryImport(TypedDict):
    added: int
    same: int
    differs: int


class TranslationFileImport(TypedDict):
    """What importing a translation file does, or did
    (translation_file.matched): its lines, those that add or replace a
    translation, those it holds unchanged or holds none for, and those
    skipped, up to 20 named with why."""

    name: str
    sha256: str
    lines: int
    added: int
    replaced: int
    unchanged: int
    empty: int
    unknown: int
    changed: int
    refused: int
    skipped: list[SkippedLine]
    glossary: GlossaryImport


class TranslationFileExport(TypedDict):
    path: str
    lines: int
    translated: int
    glossary: int


class RunDiagnostics(TypedDict):
    """Where a run's diagnostics file was saved and how many requests it
    holds."""

    path: str
    requests: int


class LinesFile(TypedDict):
    """A file the Lines page lists (translation/exchange `files`): a Guided
    game's data file or another method's group, the name its game gives it,
    the heading it lists under, and its lines and how many are translated.
    A Guided file's counts are None, where the Translate task's own apply,
    and so is a group's `translated` until it is counted (LinesFiles
    `more`)."""

    name: str
    title: str
    section: str
    lines: int | None
    translated: int | None


class LinesWaiting(TypedDict):
    lines: int
    files: list[str]


class LinesHanded(TypedDict):
    """The lines handed to the assistant from Lines while any waits
    (translation/line_tasks `current`): the task's lines, how many are in,
    and their files."""

    lines: int
    saved: int
    files: list[str]


class LinesFiles(TypedDict):
    # What the method still needs before it has lines: its text organized,
    # or its text file loaded.
    lacks: Literal["organize", "file"] | None
    files: list[LinesFile]
    # Whether some files' translated lines are still to count, which the
    # next read goes on with.
    more: bool
    # Whether the page edits these lines (translation/hand_edits,
    # unit_edits).
    editable: bool
    # The types of line the Type menu offers across files, in its order:
    # a Guided game's kinds of line and the code families Other event text
    # reads, another method's kinds of unit.
    types: list[str]
    # An Assistant-led game's lines saved by hand that the game doesn't
    # hold yet, which its assistant writes in (unit_edits `waiting`), and
    # the files they are in; None for another method's.
    waiting: LinesWaiting | None
    # The lines handed to the assistant while any waits, None after.
    handed: LinesHanded | None


class LineName(TypedDict):
    """The name box or nameplate heading a Guided line's text, as the game
    holds it with any codes, and its translation, None while it holds
    none."""

    source: str
    translation: str | None


class LinesRow(TypedDict):
    """A line as a person reads it: where it sits in words (`scene`), who
    says it or what it is (`label`), a Guided line's name box or nameplate
    (`name`), its translation, None while it holds none, whether the user edited it by hand, what Lines says beside it
    (`note`: Game code for text the game reads as code, and Saved, not in
    the game yet for an edit its assistant writes in, unit_edits `notes`),
    and for a line that is not translated the sentence saying why
    (`reason`, translation/left_reason, or that the game's new text dropped
    their edit), and what type of line it is in words (`type`, such as
    Choices (102), a code line's family, or Dialogue for another method's
    unit), which Lines' Type menu narrows by. A Guided line Other event
    text reads out of game code
    (translation/file_lines `code`) names that code in words (`family`,
    such as Variable assignments (122)) and is read-only; None for any
    other."""

    id: str
    file: str
    scene: str
    label: str
    name: LineName | None
    type: str
    family: str | None
    source: str
    translation: str | None
    translated: bool
    edited: bool
    note: str
    reason: str | None
    # Whether Lines can hand it to the assistant: not waiting for it
    # already, nor game code, a line Lines can't edit or one a run holds
    # at the provider (translation/line_tasks `handable`).
    handable: bool


class LinePart(TypedDict):
    """One text of a line in its editor (translation/hand_edits `view`): a
    name box (`name`) or the line's text, what the editor opens with
    (`text`), the text the game holds, which a save names it by (`loaded`),
    the codes it must keep, drawn as chips, whether it may hold line
    breaks, and what a choice plugin reads around a choice's label."""

    id: str
    name: bool
    source: str
    text: str
    loaded: str
    codes: list[str]
    breaks: bool
    before: str
    after: str


class LineEditor(TypedDict):
    id: str
    file: str
    # Why the line can't be edited, empty for one that can.
    locked: str
    edited: bool
    # Why only the words of text the game reads as code change, empty for
    # plain text (unit_edits `view`).
    care: str
    parts: list[LinePart]


class LineSave(TypedDict):
    """A save of a line: the operation that writes it, None where nothing
    changed, it was saved at once, with what its row says beside it if
    anything (`saved`, unit_edits `start`), or it was refused, with why
    (`problem`), the codes the text lacks (`missing`) and the text they
    are missing from (`part`)."""

    operation: str | None
    saved: str
    problem: str
    missing: list[str]
    part: str | None


class LinesCode(TypedDict):
    """An opened Guided file's code lines, which count apart from its own
    (translation/guided_lines `code`)."""

    lines: int
    translated: int


class LinesType(TypedDict):
    type: str
    lines: int


class LinesRows(TypedDict):
    rows: list[LinesRow]
    # An opened file's lines that are not translated, summed by reason in
    # words; None of a search across files or a file with none.
    reasons: str | None
    # An opened file's lines of each type it holds, whatever narrows its
    # rows, in the Type menu's order; None of a search across files.
    types: list[LinesType] | None
    # An opened file's code lines; None of a search across files, another
    # method's file or a file with none.
    code: LinesCode | None
    # A search found more lines than it lists.
    more: bool
    # What the next read passes as `after` for the `left` files this one
    # didn't reach, on a game too large to search in one read; None once
    # all are read.
    next: str | None
    left: int


class ManualLoad(TranslationFileImport):
    loaded: ManualFile


class ToolFeedback(TypedDict):
    """The tool feedback the assistant saved (translation/tool_feedback)."""

    text: str
    savedAt: str


class AssistantStop(TypedDict):
    """An Assistant-led phase its worker stopped, under the progress
    report's phase, and why, in one line."""

    phase: str
    reason: str


class GameVersion(TypedDict):
    """The version the user gave on Options before the assistant starts,
    which its Git setup records (translation/game_version)."""

    version: str
    untranslated: bool
    # The matching untranslated original; "" for an untranslated game.
    original: str


class TranslationState(ProjectOptions):
    engine: str
    legacyRun: LegacyRun | None
    projectId: str
    drafts: TranslationDrafts
    documents: Documents
    progress: TranslationProgress | None
    # When the user's assistant last used the project helper, so Progress
    # shows its run started before the first report.
    assistantSeenAt: str | None
    # Where the assistant stopped since the user last copied the prompt, and
    # why (phases.stopped_at); None while it goes on, and for another method.
    assistantStopped: AssistantStop | None
    # The census coverage organize last found; None before a census.
    coverage: Coverage | None
    git: GitStatus | None
    # The version the user gave on Options; None before they give it, and
    # for another method.
    gameVersion: GameVersion | None
    gameUpdate: GameUpdateStatus
    # Whether GameUpdate installs in this game's engine, so Options offers it.
    gameUpdateOffered: bool
    # What subtitling movies still downloads, such as "1.7 GB", or "" once
    # its tools are here, which the Movie subtitles option says.
    movieDownload: str
    # Whether its owner is still to be set in Settings, as the Options choice says.
    gameUpdateNeedsOwner: bool
    lifecycle: Lifecycle
    # Release's options and ZIPs; None for a Guided project.
    release: AssistantRelease | None
    # Where the launch check's steps stand; None for another method.
    launch: LaunchSteps | None
    # What the probes of a patch's plugin were last judged, for the assistant;
    # None for a patch without one and for another method.
    probes: HookProbeStatus | None
    # Whether the game's original files are kept: in its Git repository, or
    # in a backup saved before that.
    originalsRecorded: bool
    jobs: list[TranslationJob]
    active: bool
    warnings: list[str]
    # Why the game's Git checkout refuses every change, also among warnings;
    # "" when it takes them.
    checkoutIssue: str
    statusText: str
    # The assistant's tool feedback, saved as a translation's last step.
    toolFeedback: ToolFeedback | None
    providerEnabled: bool
    connection: ConnectionSummary | None
    # Why the connection cannot run Batch, "" when it can or none is ready;
    # the mode then reads and runs as Live.
    batchUnavailable: str
    # Why whether it runs Batch isn't read yet, "" once it is; the mode keeps
    # Batch and estimates wait.
    batchUnread: str
    legacyAvailable: bool
    # A Manual project's loaded file; None for another method's.
    manual: ManualState | None
    # Text QA's task of an Assistant-led game it reads by its units, an
    # engine other than RPG Maker; None for another, whose task the Guided
    # workspace's readiness holds.
    textQa: QaState | None
    # The units an Assistant-led RPG Maker game's run translated that Text
    # QA's review leaves out; None when it leaves none out.
    textQaOutside: QaOutside | None
    # Whether Text QA reads this game by its units, as on every engine but
    # RPG Maker MV/MZ and VX Ace, whose event codes it reads itself.
    qaByUnits: bool


class UpdateTask(TypedDict):
    version: str
    prompt: str


class CheckpointBlocker(TypedDict):
    """The later checkpoint to undo first, and the files both changed."""

    commit: str
    title: str
    files: list[str]


class Checkpoint(TypedDict):
    """One checkpoint on the translation branch; see
    compatibility/checkpoint_history.py."""

    commit: str
    title: str
    # The stage the view groups it under.
    group: str
    time: str
    files: int
    # The first few files it changed.
    names: list[str]
    # "setup" or "update" for the checkpoint that starts a game version.
    kind: Literal["change", "setup", "update"]
    release: str
    current: bool
    # The go back that took it out of the game, or "".
    taken_out_by: str
    # In the current game version, so it can be gone back to or undone.
    restorable: bool
    blocker: CheckpointBlocker | None


class CheckpointVersion(TypedDict):
    version: str
    current: bool
    checkpoints: list[Checkpoint]


class CheckpointTimeline(TypedDict):
    version: str
    # Files in the patch edited outside DazedTL, not yet in a checkpoint.
    outside: list[str]
    versions: list[CheckpointVersion]
    # The backup store from before checkpoints, when the game has one.
    backups: str | None


class CheckpointTextLine(TypedDict):
    kind: Literal["edited"]
    before: str | None
    translation: None
    after: str | None


class CheckpointFileText(TypedDict):
    path: str
    to_translate: int
    replaced: int
    kept: int
    edited: int
    lines: list[CheckpointTextLine]
    more: int


class CheckpointText(TypedDict):
    to_translate: int
    replaced: int
    kept: int
    edited: int
    files: list[CheckpointFileText]


class CheckpointFileChange(TypedDict):
    path: str
    change: Literal["Added", "Removed", "Changed"]
    result: str


class CheckpointChanges(TypedDict):
    title: str
    group: str
    time: str
    file_changes: list[CheckpointFileChange]
    text: CheckpointText


class ReleaseLayout(TypedDict):
    """How a release lines up with the game as one kind; see the engine's
    util/version_update/release_layout.py."""

    kind: Literal["game", "patch"]
    source: str
    target: str
    files: int
    replaced: int
    outside: int
    left_out: list[str]
    game_files: int
    covered: int


class ReleaseInspection(TypedDict):
    detected: Literal["game", "patch"]
    version: str
    game: ReleaseLayout
    patch: ReleaseLayout


class BackupSnapshot(TypedDict):
    id: str
    kind: Literal["source", "workspace"]
    created: str
    files: int
    version: int
    bytes_total: int | None


class BackupCatalog(TypedDict):
    snapshots: list[BackupSnapshot]
    warnings: list[str]


class NbspCoverage(TypedDict):
    """Whether the game's main font draws U+00A0, and its file; when that is
    unknown, why the font was not read. See engine/util/word_spacing.py."""

    drawn: bool | None
    font: NotRequired[str]
    fallbackFonts: NotRequired[str]
    unread: NotRequired[str]


class AssistantWindowTitle(TypedDict):
    """The exact window title an assistant gives the game, empty when it
    leaves the game's own, and its next step (engine/util/window_title)."""

    title: str
    next: str


class HookProbeProblem(TypedDict):
    """A line a runtime hook's self-test found without clean English."""

    unit: str
    source: str
    problem: str


class HookProbes(TypedDict):
    """The probe list a runtime hook's self-test answers, or the judgement of
    its answers, with the assistant's next step (translation/hook_probes)."""

    lines: int
    next: str
    probes: NotRequired[str]
    results: NotRequired[str]
    kept: NotRequired[str]
    unclean: NotRequired[int]
    problems: NotRequired[list[HookProbeProblem]]


class HookProbeStatus(TypedDict):
    """What hook-probes --check last judged of the patch's plugin, as one
    fact, and what it says (translation/hook_probes view)."""

    state: Literal["not-run", "outdated", "unjudged", "clean", "unclean"]
    status: str
    # Why the answers could not be judged.
    reason: str
    checked_at: str | None
    # The marks the game's English keeps on purpose, as --keep named them.
    kept: str
    unclean: int
    # The first of the unclean lines.
    problems: list[HookProbeProblem]


class LaunchWindow(TypedDict):
    """The game's window as the launch check found it: its title, its
    drawing area in pixels and the seconds after the start it appeared."""

    caption: str
    width: int
    height: int
    seconds: float


class LaunchPicture(TypedDict):
    """The window's picture: the share of it that differs from its most
    common colour, and whether that leaves it mostly blank."""

    drawn: float
    blank: bool
    width: int
    height: int


LaunchOutcome = Literal["seen", "no-window", "not-started", "running", "cannot-look"]


class LaunchStart(TypedDict):
    """What a start itself showed, picture or not (game_launch `start`):
    whether the game's own program came up, the seconds it ran until it
    ended or the look began to close it, how it ended, and the exit code of
    what the look started when it ended by itself and that is known."""

    ran: bool
    seconds: NotRequired[float]
    ended: Literal["asked", "forced", "itself"]
    code: NotRequired[int]


class LaunchProbes(TypedDict):
    """Whether a runtime hook's self-test wrote answers during a look's
    start, and for how many of the listed probes (hook_probes `answering`);
    `earlier` answers named another probe list, `unread` ones could not be
    read. Only hook-probes --check judges them."""

    listed: int
    written: bool
    answered: int
    earlier: NotRequired[bool]
    unread: NotRequired[bool]


class LaunchWay(TypedDict):
    """What one way of looking returned, where a look tried a hidden way and
    the real screen (game_launch `tried`): its fields are a check's."""

    outcome: LaunchOutcome
    summary: str
    screen: str
    cause: NotRequired[Literal["game", "computer"]]
    desktop: NotRequired[str]
    opened: NotRequired[str]
    started_at: NotRequired[str]
    window: NotRequired[LaunchWindow]
    picture: NotRequired[LaunchPicture]
    took: NotRequired[float]
    removed: NotRequired[list[str]]
    closed: NotRequired[bool]
    hidden: NotRequired[bool]
    # What its start showed, where it started something.
    start: NotRequired[LaunchStart]
    # A real screen not tried, for being locked or off.
    dark: NotRequired[Literal["locked", "off"]]


class LaunchCheck(TypedDict):
    """What the last launch check saw (translation/launch_check): `outcome`
    with its sentence, how and when the game was started, the window and
    picture a `seen` check found, and whether the patch's files are still
    the ones it saw (`current`)."""

    version: int
    checked_at: str
    executable: str
    outcome: LaunchOutcome
    # What kept a not-started game from starting: its own file or start, or
    # this computer, such as one where nothing opens that kind of file.
    cause: NotRequired[Literal["game", "computer"]]
    summary: str
    current: bool
    # How many files of the translation's patch the check stands for.
    files: int
    desktop: NotRequired[str]
    # The display the look was made on; a check from before it was kept has none.
    screen: NotRequired[str]
    opened: NotRequired[str]
    started_at: NotRequired[str]
    window: NotRequired[LaunchWindow]
    picture: NotRequired[LaunchPicture]
    # The seconds after the start its picture was taken.
    took: NotRequired[float]
    # The picture's path inside the game folder.
    capture: NotRequired[str]
    # What the game left in the temporary folder, which the check removed.
    removed: NotRequired[list[str]]
    # A seen window or game that then went away by itself.
    closed: NotRequired[bool]
    # A cannot-look check whose window nothing showed, as behind a locked screen.
    hidden: NotRequired[bool]
    # What the start of the way it answers for showed; a check from before it
    # was kept, or one that started nothing, has none.
    start: NotRequired[LaunchStart]
    # A runtime hook's self-test answers on this start, for a patch with one.
    probes: NotRequired[LaunchProbes]
    # What each way returned, where a look tried two, and why the real screen
    # was not tried when that is what the check holds.
    tried: NotRequired[list[LaunchWay]]
    dark: NotRequired[Literal["locked", "off"]]


LaunchStepName = Literal["untouched", "canary", "final"]


# The one fact a step's look ends in (launch_gate STATUS); a step's `status`
# is its words.
LaunchState = Literal[
    "not-looked",
    "could-not-look",
    "started",
    "did-not-start",
    "no-window",
    "blank",
    "closed",
    "drew",
    "seen",
    "not-shown",
]


class LaunchStep(TypedDict):
    """One of the points of a project's work the launch check is run for
    (translation/launch_gate), and the fact its look ended in."""

    step: LaunchStepName
    state: LaunchState
    status: str
    summary: str
    caption: str
    hidden: bool
    checked_at: str | None
    # The program it started, and where, as the look recorded it; empty before
    # a look, and `where` for one from before its screen was kept.
    executable: str
    where: list[str]
    # Whether its picture is kept, for project_launch_picture.
    picture: bool
    # The translated texts to look for, and those not read in its picture.
    texts: list[str]
    unread: list[str]
    # What its look's start showed and a runtime hook's self-test answers on
    # it; null for a look from before they were kept, or none.
    start: LaunchStart | None
    probes: LaunchProbes | None


class LaunchProblem(TypedDict):
    """A problem with the finished build that the assistant reported and
    could not fix, in its own words, while the patch's files are as they
    were when it reported it (translation/launch_gate `report`): the one
    thing the screens show of the launch check."""

    text: str
    at: str
    # Whether the finished build's look kept a picture, for
    # project_launch_picture.
    picture: bool


class LaunchSteps(TypedDict):
    """The launch check's early steps that were looked at and its final one,
    for the helper, and the problem the screens show."""

    steps: list[LaunchStep]
    problem: LaunchProblem | None


class LaunchCompared(TypedDict):
    """Plain facts comparing a look with the untouched game's look on the
    same way, made at `at`; with `at` null, why there is nothing to compare
    with. No status depends on them."""

    at: str | None
    facts: list[str]


class LaunchRecorded(TypedDict):
    """A look's record answering an ask that started no game: what it looked
    at is `unchanged`, or the step's looks reached their `limit`."""

    at: str | None
    why: Literal["unchanged", "limit"]


class LaunchLooked(TypedDict):
    """Where a step stands once its picture was read, or as its record
    answers an ask."""

    step: LaunchStepName
    state: LaunchState
    status: str
    where: list[str]
    unread: list[str]
    next: str
    # What the look's start showed, as its step keeps it.
    start: NotRequired[LaunchStart]
    probes: NotRequired[LaunchProbes]
    compared: NotRequired[LaunchCompared]
    # With `recorded`, what the record's look saw, as its summary said.
    summary: NotRequired[str]
    recorded: NotRequired[LaunchRecorded]


class LaunchCheckReply(TypedDict):
    """The operation a launch check runs as, or the `record` that answers an
    ask without starting one; with `report` the last check, null when there
    is none, and the steps; with `looked` where the step stands."""

    operation: NotRequired[TranslationJob]
    record: NotRequired[LaunchLooked]
    check: NotRequired[LaunchCheck | None]
    launch: NotRequired[LaunchSteps]
    looked: NotRequired[LaunchLooked]
    # With `problem` given: what the screens show of it, null once taken back.
    problem: NotRequired[LaunchProblem | None]


class ScreenProofReply(TypedDict):
    """A screen proof's step (translation/screen_proof): the operation a
    begin or look runs as, or the `answer` of a step that runs none, a look
    past its budget included, as the module's docstring describes it."""

    operation: NotRequired[TranslationJob]
    answer: NotRequired[dict[str, object]]


class LaunchPictureFile(TypedDict):
    """A launch check step's picture, as a data URL."""

    url: str


class WordSpacing(TypedDict):
    rule: str
    nbsp: NbspCoverage


class RequestContext(typing_extensions.TypedDict, extra_items=object):
    """Compiled request context; Len's method requests may carry further keys."""

    line_kinds: NotRequired[
        dict[str, Literal["dialogue", "narration", "ui", "unknown"]]
    ]
    speakers: NotRequired[dict[str, str | None]]
    qa_notes: NotRequired[dict[str, str]]


class PreparedRequest(TypedDict):
    id: str
    sources: dict[str, str]
    fingerprint: str
    constraints: dict[str, object]
    context: RequestContext
    params: NotRequired[dict[str, object]]


class RequestResult(TypedDict):
    translations: dict[str, str]
    result_sha256: str
    reviewed: NotRequired[dict[str, str]]


class RequestPreview(TypedDict):
    run_id: str
    # The request's position in the run; an earlier request whose lines
    # organize kept for it has none, but the IDs of those lines in kept.
    index: NotRequired[int]
    kept: NotRequired[list[str]]
    total: int
    request: PreparedRequest
    result: RequestResult | None


class AssistantLine(TypedDict):
    """A request's line as an assistant reads it (requests.assistant_view):
    its text as the model reads it, with what the request says of it."""

    text: str
    speaker: NotRequired[str]
    kind: NotRequired[str]
    ambiguity: NotRequired[str]
    skill_users: NotRequired[str]
    tokens: NotRequired[list[str]]
    max_lines: NotRequired[int]
    max_characters: NotRequired[int]


class WorkerRequest(TypedDict):
    """A request as a worker reads it: each line once, by ID, and its own
    context, without the fields every request of its run shares, which its
    brief printed once."""

    index: int
    total: int
    id: str
    fingerprint: str
    lines: dict[str, AssistantLine]
    # The note on the request's partly translated stretches.
    stretches: NotRequired[str]
    context: dict[str, object]


class WorkerReply(TypedDict):
    """The helper's brief, next, and accept or decline under a worker's name
    (claims): its role, its next move and the request it holds."""

    run_id: str
    role: Literal["worker", "translator"]
    next: str
    worker: NotRequired[str]
    # The request accept saved.
    saved: NotRequired[str]
    brief: NotRequired[str]
    # The context fields every request of the run shares, printed once.
    guidance: NotRequired[dict[str, object]]
    request: NotRequired[WorkerRequest]
    # The English saved for the earlier lines the request quotes.
    delivered: NotRequired[str]


class PhaseStart(TypedDict):
    """A phase's worker the orchestrator starts, with its one-line prompt."""

    phase: str
    worker: str
    prompt: str


class PhaseReply(TypedDict):
    """The helper's orchestrate, and brief, finish and release of a phase
    (phases): who the caller is and its next move, with the workers to
    start, a phase's brief, or who held it."""

    role: Literal["orchestrator", "worker"]
    next: str
    phase: str | None
    worker: NotRequired[str]
    brief: NotRequired[str]
    start: NotRequired[list[PhaseStart]]
    # The phase's holder, since when, while no report ended its start.
    holder: NotRequired[str]
    since: NotRequired[str]
    # What a phase's worker needs from the user.
    blocked: NotRequired[str]
    # Why a phase's worker can't go on, until the user copies the prompt again.
    stopped: NotRequired[str]
    # The worker a release freed, None for the session working alone.
    released: NotRequired[str | None]
    run_id: NotRequired[str]


class PreparedHandoff(TypedDict):
    handoff: str
    path: str


class TranslationResults(TypedDict):
    """Where the run's translations were written by line ID; counts only."""

    path: str
    translated: int
    missing: dict[str, int]
