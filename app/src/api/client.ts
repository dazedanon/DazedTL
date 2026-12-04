import { request } from "./transport";
import { imagesApi } from "./images";
import type {
  AssistantReleaseForm,
  AssistantTaskKind,
  CompareChoice,
  CompareKind,
  ImageEditorSave,
  LaunchStep,
  LineSavePart,
  Screen,
  TranslationMethod,
  SourceLanguage,
  Phase,
  GuidedOptions,
  GuidedPreferences,
  GuidedStep,
  GuidedForm,
  GuidedAction,
  DocumentDrafts,
  SettingsPayload,
  ConnectionInput,
  EffortLevel,
  PublishingSettings,
  TranslationOptions,
} from "./contracts";

export const api = {
  images: {
    ...imagesApi,
    editorState: (project_id: string, asset_ids: string[] = []) =>
      request("images_editor_state", { project_id, asset_ids }),
    editorSave: (
      project_id: string,
      revision: string,
      images: ImageEditorSave[],
      asset_ids: string[] = [],
    ) =>
      request("images_editor_save", {
        project_id,
        revision,
        images,
        asset_ids,
      }),
    editorAction: (
      project_id: string,
      revision: string,
      action: string,
      asset_ids: string[],
      args: Record<string, unknown> = {},
    ) =>
      request("images_editor_action", {
        project_id,
        revision,
        action,
        asset_ids,
        arguments: args,
      }),
    editorTranslationState: (project_id: string) =>
      request("images_editor_translation_state", { project_id }),
    editorTranslationPreview: (
      project_id: string,
      mode: "estimate" | "translate" | "batch",
    ) => request("images_editor_translation_preview", { project_id, mode }),
    editorTranslationStart: (
      project_id: string,
      token: string,
      approved = false,
    ) =>
      request("images_editor_translation_start", {
        project_id,
        token,
        approved,
      }),
    editorTranslationAction: (
      project_id: string,
      run_id: string,
      action: string,
      args: Record<string, unknown> = {},
    ) =>
      request("images_editor_translation_action", {
        project_id,
        run_id,
        action,
        arguments: args,
      }),
  },
  translation: {
    speakers: (project_id: string, scan = false) =>
      request("translation_speakers", { project_id, scan }),
    resolve: (
      project_id: string,
      run_id: string,
      batch_id: string,
      request_sha256: string,
    ) =>
      request("translation_resolve_uncertain", {
        project_id,
        run_id,
        batch_id,
        request_sha256,
        retry_reviewed: true,
      }),
    save: (project_id: string, revision: string, values: TranslationOptions) =>
      request("translation_save", { project_id, revision, values }),
    draft: (
      project_id: string,
      section: "options" | "documents",
      value: unknown,
    ) => request("translation_draft", { project_id, section, value }),
    document: (
      project_id: string,
      name: string,
      revision: string,
      text: string,
    ) =>
      request("translation_save_document", {
        project_id,
        name,
        revision,
        text,
      }),
    prepare: (project_id: string) =>
      request("translation_prepare", { project_id }),

    updateTask: (project_id: string) =>
      request("translation_update_task", { project_id }),
    checkpoints: (project_id: string) =>
      request("project_checkpoints", { project_id }),
    exportFile: (project_id: string, path: string) =>
      request("project_translation_export", { project_id, path }),
    previewFile: (project_id: string, path: string) =>
      request("project_translation_preview", { project_id, path }),
    importFile: (project_id: string, path: string, sha256: string) =>
      request("project_translation_import", { project_id, path, sha256 }),
    diagnostics: (project_id: string, run_id: string, path: string) =>
      request("project_run_diagnostics", { project_id, run_id, path }),
    manualLoad: (project_id: string, path: string) =>
      request("manual_load", { project_id, path }),
    manualExample: (project_id: string, path: string) =>
      request("manual_example", { project_id, path }),
    manualEstimate: (project_id: string) =>
      request("manual_estimate", { project_id }),
    manualGameUpdate: (project_id: string, install: boolean) =>
      request("manual_gameupdate", { project_id, install }),
    checkpointChanges: (project_id: string, commit: string) =>
      request("project_checkpoint_changes", { project_id, commit }),
    checkpoint: (
      project_id: string,
      action: "checkpoint_back" | "checkpoint_undo" | "checkpoint_copy",
      commit: string,
      destination?: string,
    ) =>
      request("project_checkpoint", {
        project_id,
        action,
        commit,
        ...(destination === undefined ? {} : { destination }),
      }),
    release: (project_id: string, folder: string) =>
      request("translation_release", { project_id, folder }),
    compile: (project_id: string, input_path: string) =>
      request("translation_compile", { project_id, input_path }),
    request: (project_id: string, run_id: string, index: number) =>
      request("translation_request", { project_id, run_id, index }),
    requests: (project_id: string, run_id: string) =>
      request("translation_requests", { project_id, run_id }),
    start: (project_id: string, run_id: string, approval_token = "") =>
      request("translation_start", { project_id, run_id, approval_token }),
    stop: (project_id: string, run_id: string, cancel_provider = false) =>
      request("translation_stop", { project_id, run_id, cancel_provider }),
    accept: (
      project_id: string,
      run_id: string,
      batch_id: string,
      input_path: string,
    ) =>
      request("translation_accept", {
        project_id,
        run_id,
        batch_id,
        input_path,
      }),
    finish: (project_id: string, run_id: string) =>
      request("translation_finish", { project_id, run_id }),
    reestimate: (project_id: string, run_id: string) =>
      request("translation_reestimate", { project_id, run_id }),
    translatorPrompt: (project_id: string, run_id: string) =>
      request("translation_translator_prompt", { project_id, run_id }),
    review: (
      project_id: string,
      run_id: string,
      batch_id: string,
      request_sha256: string,
    ) =>
      request("translation_review", {
        project_id,
        run_id,
        batch_id,
        request_sha256,
      }),
    operation: (
      project_id: string,
      action: string,
      args: Record<string, unknown> = {},
    ) =>
      request("translation_operation", { project_id, action, arguments: args }),
    startOver: (project_id: string, keep_context: boolean) =>
      request("project_start_over", { project_id, keep_context }),
    /** The picture of a look, beside the problem the assistant reported. */
    launchPicture: (project_id: string, step: LaunchStep["step"]) =>
      request("project_launch_picture", { project_id, step }),
    releaseForm: (project_id: string, value: AssistantReleaseForm) =>
      request("project_release_form", { project_id, value }),
    releaseDestination: (
      project_id: string,
      output: string,
      kind: AssistantReleaseForm["kind"],
    ) => request("project_release_destination", { project_id, output, kind }),
    releasePreview: (
      project_id: string,
      kind: AssistantReleaseForm["kind"],
      output: string,
    ) => request("project_release_preview", { project_id, kind, output }),
    releaseBuild: (
      project_id: string,
      kind: AssistantReleaseForm["kind"],
      plan: string,
      sha256: string,
    ) => request("project_release_build", { project_id, kind, plan, sha256 }),
    gameUpdate: (
      project_id: string,
      action: "save" | "keep" | "replace" | "defaults",
      repo?: string,
    ) =>
      request("project_game_update", {
        project_id,
        action,
        ...(repo === undefined ? {} : { repo }),
      }),
    attach: (
      project_id: string,
      run_id: string,
      index: number,
      provider_job_id: string,
    ) =>
      request("translation_attach_batch", {
        project_id,
        run_id,
        index,
        provider_job_id,
      }),
  },

  snapshot: () => request("workspace_snapshot", {}),
  recheck: (project_id: string) => request("workspace_recheck", { project_id }),
  dismissAssistantTask: (project_id: string, kind: AssistantTaskKind) =>
    request("assistant_task_dismiss", { project_id, kind }),
  open: (source: string) => request("open_project", { source }),
  select: (project_id: string) => request("select_project", { project_id }),
  locate: (project_id: string, source: string) =>
    request("locate_project", { project_id, source }),
  remove: (project_id: string) => request("remove_project", { project_id }),
  stopOriginals: (project_id: string) =>
    request("originals_stop", { project_id }),
  navigate: (screen: Screen) => request("navigate", { screen }),
  method: (project_id: string, method: TranslationMethod) =>
    request("project_method", { project_id, method }),
  languages: (project_id: string, source: SourceLanguage, target: string) =>
    request("project_languages", { project_id, source, target }),
  languagesLock: (project_id: string) =>
    request("project_languages_lock", { project_id }),
  phase: (project_id: string, phase: Phase) =>
    request("guided_phase_select", { project_id, phase }),
  preview: (
    project_id: string,
    action: GuidedAction,
    files?: string[],
    options?: Record<string, unknown>,
  ) => request("guided_preview", { project_id, action, files, options }),
  execute: (project_id: string, token: string) =>
    request("guided_execute", { project_id, token }),
  /** Every line of a game's text and its translation, read by file. */
  lines: {
    files: (project_id: string) =>
      request("project_lines_files", { project_id }),
    rows: (
      project_id: string,
      file: string | null,
      query: string,
      untranslated: boolean,
      edited: boolean,
      after: string | null = null,
    ) =>
      request("project_lines", {
        project_id,
        file,
        query,
        untranslated,
        edited,
        after,
      }),
    /** A line's editor: its texts as the game holds them. */
    line: (project_id: string, file: string, line: string) =>
      request("project_line", { project_id, file, line }),
    /** Saves a line's texts as edited, or takes its edit back. */
    save: (
      project_id: string,
      file: string,
      line: string,
      parts: LineSavePart[],
      remove: boolean,
    ) =>
      request("project_line_save", { project_id, file, line, parts, remove }),
  },
  compare: {
    state: (project_id: string) => request("compare_state", { project_id }),
    estimate: (
      project_id: string,
      kind: CompareKind,
      file: string,
      lines: number,
      candidates: CompareChoice[],
    ) =>
      request("compare_estimate", {
        project_id,
        kind,
        file,
        lines,
        candidates,
      }),
    translate: (project_id: string, estimate_id: string) =>
      request("compare_translate", { project_id, estimate_id }),
    stop: (project_id: string, operation_id: string) =>
      request("compare_stop", { project_id, operation_id }),
    marks: (
      project_id: string,
      comparison_id: string,
      marks: Record<string, number>,
      blind: boolean,
      revealed: boolean,
    ) =>
      request("compare_marks", {
        project_id,
        comparison_id,
        marks,
        blind,
        revealed,
      }),
    request: (
      project_id: string,
      comparison_id: string,
      model: number,
      index: number,
    ) =>
      request("compare_request", { project_id, comparison_id, model, index }),
    model: (connection_id: string, model: string) =>
      request("compare_model", { connection_id, model }),
    use: (
      project_id: string,
      comparison_id: string,
      model: number,
      glossary?: "game" | "test",
    ) =>
      request("compare_use", {
        project_id,
        comparison_id,
        model,
        ...(glossary && { glossary }),
      }),
  },
  guided: {
    outputFolder: (project_id: string) =>
      request("guided_output_folder", { project_id }),
    releaseDestination: (
      project_id: string,
      output: string,
      kind: GuidedForm["release"]["kind"],
    ) => request("guided_release_destination", { project_id, output, kind }),
    eventTextApply: (project_id: string, revision: number, report_id: string) =>
      request("guided_event_text_apply", { project_id, revision, report_id }),
    eventTextView: (
      project_id: string,
      view: import("./contracts").EventTextState["view"],
    ) => request("guided_event_text_view", { project_id, view }),
    eventTextPicker: (
      project_id: string,
      value: import("./contracts").EventTextState["picker"],
    ) => request("guided_event_text_picker", { project_id, value }),
    comparisonsReview: (
      project_id: string,
      fingerprint: string | null,
      accepted: boolean,
    ) =>
      request("guided_comparisons_review", {
        project_id,
        fingerprint,
        accepted,
      }),
    applySpeakers: (
      project_id: string,
      revision: number,
      report_id: string,
      reset = false,
    ) =>
      request("guided_apply_speakers", {
        project_id,
        revision,
        report_id,
        reset,
      }),
    inspect: (project_id: string, run_id: string) =>
      request("guided_inspect", { project_id, run_id }),
    payload: (
      project_id: string,
      run_id: string,
      index: number,
      prepared = false,
    ) => request("guided_payload", { project_id, run_id, index, prepared }),
    requests: (
      project_id: string,
      run_id: string,
      group: string | null,
      index: number | null,
      unconfirmed: boolean,
    ) =>
      request("guided_requests", {
        project_id,
        run_id,
        group,
        index,
        unconfirmed,
      }),
    nameResults: (project_id: string, run_id: string, offset = 0) =>
      request("guided_name_results", { project_id, run_id, offset }),
    filePreview: (
      project_id: string,
      name: string,
      offset = 0,
      query = "",
      left = false,
    ) =>
      request("guided_file_preview", {
        project_id,
        name,
        offset,
        query,
        left,
      }),
    discardPreparation: (project_id: string, run_id: string) =>
      request("guided_discard_preparation", { project_id, run_id }),
    settleEmptyEstimate: (project_id: string, run_id: string) =>
      request("guided_settle_empty_estimate", { project_id, run_id }),
    fullEstimate: (project_id: string) =>
      request("guided_full_estimate", { project_id }),
    batchCancelPreview: (
      project_id: string,
      run_id: string,
      batch_id: string,
    ) =>
      request("guided_batch_cancel_preview", { project_id, run_id, batch_id }),
    batchCancel: (project_id: string, token: string) =>
      request("guided_batch_cancel", { project_id, token }),
    batchCollect: (project_id: string, run_id: string) =>
      request("guided_batch_collect", { project_id, run_id }),
    form: (project_id: string, value: GuidedForm) =>
      request("guided_form", { project_id, value }),
    position: (
      project_id: string,
      step: GuidedStep,
      task?: string,
      document?: string,
    ) => request("guided_position", { project_id, step, task, document }),
    draft: (project_id: string, value: GuidedPreferences | null) =>
      request("guided_options_draft", { project_id, value }),
    save: (project_id: string, revision: number, values: GuidedOptions) =>
      request("guided_save_options", { project_id, revision, values }),
    context: (project_id: string, retry_layout = false) =>
      request("guided_context_status", { project_id, retry_layout }),
    referenceAdd: (project_id: string, folder: string) =>
      request("guided_reference_add", { project_id, folder }),
    referenceRemove: (project_id: string, reference_id: string) =>
      request("guided_reference_remove", { project_id, reference_id }),
    reviewContext: (
      project_id: string,
      name: string,
      revision: string,
      choice: "empty" | "review" | "layout",
    ) =>
      request("guided_context_review", { project_id, name, revision, choice }),
    skill: (project_id: string, name: string) =>
      request("guided_skill", { project_id, name }),
    /** One text QA step, shared with the assistant's project helper. */
    qa: (
      project_id: string,
      step: "status" | "prepare" | "apply" | "undo" | "reapply" | "choose",
      details: {
        findings?: string[];
        question?: string;
        choice?: "keep" | "use";
      } = {},
    ) => request("translation_qa", { project_id, step, ...details }),
    qaReport: (project_id: string) =>
      request("guided_qa_report", { project_id }),
    /** About how much Text QA's review reads in the game, for its usage note. */
    qaSize: (project_id: string) => request("guided_qa_size", { project_id }),
    /** Starts text QA over, with the playtest's results when asked. */
    qaStartOver: (project_id: string, playtest: boolean) =>
      request("guided_qa_start_over", { project_id, playtest }),
    /** Starts the release playtest or reads where it stands, as the
     * assistant's project helper does. */
    playtest: (project_id: string, step: "status" | "run") =>
      request("translation_playtest", { project_id, step }),
    playtestCapture: (project_id: string, name: string) =>
      request("guided_playtest_capture", { project_id, name }),
  },
  answer: (project_id: string, token: string, approved: boolean) =>
    request("guided_answer", { project_id, token, approved }),
  stop: (project_id: string, run_id?: string) =>
    request("guided_stop", { project_id, ...(run_id ? { run_id } : {}) }),
  resume: (project_id: string, run_id?: string) =>
    request("guided_resume", { project_id, ...(run_id ? { run_id } : {}) }),
  draft: (project_id: string, documents: DocumentDrafts) =>
    request("guided_draft", { project_id, documents }),
  saveDocuments: (project_id: string, documents: DocumentDrafts) =>
    request("guided_save_documents", { project_id, documents }),
  settings: () => request("settings_get", {}),
  modelDefaults: (connection_id: string, model: string) =>
    request("settings_model_defaults", { connection_id, model }),
  revertSettings: ({ revision, activeConnectionId }: SettingsPayload) =>
    request("settings_revert", { revision, connection_id: activeConnectionId }),
  saveSettings: ({
    revision,
    values,
    modelOptions,
    activeConnectionId,
  }: SettingsPayload) =>
    request("settings_save", {
      revision,
      values,
      model_options: modelOptions,
      connection_id: activeConnectionId,
    }),
  settingsDraft: ({
    revision,
    values,
    modelOptions,
    activeConnectionId,
  }: SettingsPayload) =>
    request("settings_draft", {
      revision,
      values,
      model_options: modelOptions,
      connection_id: activeConnectionId,
    }),
  savePublishing: (revision: number, values: PublishingSettings) =>
    request("settings_publishing", { revision, ...values }),
  windowTitle: (translator: string) =>
    request("settings_window_title", { translator }),
  saveConnection: (revision: number, input: ConnectionInput) =>
    request("connection_save", { revision, ...input }),
  selectConnection: (revision: number, connection_id: string) =>
    request("connection_select", { revision, connection_id }),
  checkConnection: (revision: number, connection_id: string) =>
    request("connection_check", { revision, connection_id }),
  checkEffort: (connection_id: string, model: string, level: EffortLevel) =>
    request("connection_effort_check", { connection_id, model, level }),
  connectionUsage: (connection_id: string) =>
    request("connection_usage", { connection_id }),
  removeConnection: (
    revision: number,
    connection_id: string,
    unfinished: number,
  ) => request("connection_remove", { revision, connection_id, unfinished }),
  openrouterHosts: (model: string) => request("openrouter_hosts", { model }),
};
