import { useEffect, useRef, useState } from "react";
import { FolderOpen } from "lucide-react";
import { api } from "../../api/client";
import type {
  Project,
  TranslationOptions,
  TranslationState,
} from "../../api/contracts";
import { useApplication } from "../../app/ApplicationProvider";
import { useAction } from "../../state/useAction";
import { flushDrafts } from "../../state/leaveGuards";
import {
  saveKey,
  shortcutKeys,
  shortcutLabel,
  useShortcut,
} from "../../state/useShortcut";
import {
  PageLayout,
  PageHeader,
  PageBody,
  PageMessages,
} from "../../ui/PageLayout";
import { ActionBar } from "../../ui/ActionBar";
import { ActionControl } from "../../ui/ActionControl";
import { Tabs, TabPanel, type Tab } from "../../ui/Tabs";
import { Button } from "../../ui/Button";
import { Feedback, Message } from "../../ui/Feedback";
import { GameWarnings } from "../../ui/Notice";
import { FeedbackOwners, useOwnedFeedback } from "../../ui/FeedbackOwners";
import type { ProjectLink } from "../guided/workspace/model";
import type { SettingsSection } from "../settings/Settings";
import { useProjectOptions } from "./useProjectOptions";
import { ContextPanel } from "./ContextPanel";
import { GameUpdateConfig, OptionsPanel } from "./OptionsPanel";
import {
  approvableQuote,
  attemptJobs,
  estimateOutdated,
  latestApiRun,
} from "./apiRun";
import { ProgressPanel } from "./ProgressPanel";
import { operating } from "./launchLooks";
import { ImageManager } from "../images/ImageManager";
import { MovieManager } from "../movies/MovieManager";
import { ImageTextEditor } from "../images/ImageTextEditor";
import { StatusIcon } from "../../ui/StatusIcon";
import { displayLabels, displayMarks } from "../../ui/displayStatus";
import { unavailableReason } from "../../ui/displayText";
import { useOperationEnd } from "../../state/useOperationEnd";
import { TextQaTab } from "./TextQaTab";
import { PlaytestTab } from "./PlaytestTab";
import { ReleaseTab } from "./ReleaseTab";
import { ToolFeedbackRow } from "../assistant/ToolFeedback";
import { jobTime } from "../guided/workspace/model";
import { playtestActions } from "../guided/playtestView";
import { finalCheckOpen } from "../guided/qaView";
import { qaChecksOnly } from "../guided/qaUsage";
import { assistantRunState } from "./assistantPhases";
import { runnableMode } from "./runnableMode";

export type TranslationView =
  "progress" | "options" | "context" | "images" | "qa" | "playtest" | "release";
type View = TranslationView;

export default function Translation({
  project,
  settings,
  openProject,
  view,
}: {
  project: Project;
  settings: (section?: SettingsSection) => void;
  /** Checkpoints, versions and backups live on the Project page. */
  openProject: ProjectLink;
  /** The tab to open on, such as Images for a copied image task. */
  view?: View;
}) {
  const application = useApplication();
  const state = application.snapshot?.translation;
  if (!state || state.projectId !== project.id)
    return (
      <PageLayout>
        <PageHeader title="Assistant-led" />
        <Message
          message={
            application.snapshot?.translationError ||
            (project.available === false && unavailableReason(project)) ||
            "The project folder is unavailable."
          }
        />
      </PageLayout>
    );
  return (
    <FeedbackOwners key={project.id}>
      <Workspace
        project={project}
        state={state}
        settings={settings}
        openProject={openProject}
        initialView={view}
      />
    </FeedbackOwners>
  );
}

function Workspace({
  project,
  state,
  settings,
  openProject,
  initialView,
}: {
  project: Project;
  state: TranslationState;
  settings: (section?: SettingsSection) => void;
  openProject: ProjectLink;
  initialView?: View;
}) {
  const application = useApplication();
  const action = useAction({ observer: application });
  // A control that reports its own result, such as Run playtest again,
  // keeps its failure beside itself.
  const owned = useOwnedFeedback(action.key);
  const draft = useProjectOptions(state, action.report);
  // A draft's Batch reads as Live while the connection cannot run it.
  const options = {
    ...draft.value.options,
    mode: runnableMode(
      draft.value.options.mode,
      state.batchUnavailable,
      "live",
    ),
  };
  // Until the assistant first uses the project, the page opens on Options,
  // so the choices are made before the starting prompt is copied.
  // Images and Movies share the Images tab, each a view of its own.
  const [media, setMedia] = useState<"images" | "movies">("images");
  const [selected, setView] = useState<View>(
    initialView ??
      (state.assistantSeenAt || state.progress?.updated_at
        ? "progress"
        : "options"),
  );
  const [editorAssets, setEditorAssets] = useState<string[] | null>(null);
  const [imageFooter, setImageFooter] = useState<HTMLDivElement | null>(null);
  // An RPG Maker game's Text QA runs in the Guided game workspace its
  // first use opens; another engine's reads the assistant's units.
  const guided = application.snapshot?.guided;
  const own = guided?.projectId === project.id ? guided : null;
  const prepared = own ? own.readiness.qa : state.textQa;
  const qa = prepared?.task || prepared?.unreadable ? prepared : null;
  const questions = qa?.questions.filter((row) => !row.choice).length || 0;
  const finalCheck = !!own && finalCheckOpen(own);
  // The assistant follows the saved choice.
  const checksOnly = state.options.text_qa === qaChecksOnly[0];
  // The plays, oldest first: a playtest, or one with the assistant's fixes in
  // place. The release playtest shows once the assistant has run one.
  const plays = (own?.operations || [])
    .filter((item) => playtestActions.includes(item.action || ""))
    .sort((a, b) => jobTime(a) - jobTime(b));
  const playtest =
    own && (own.readiness.playtest.report || plays.length)
      ? own.readiness.playtest
      : null;
  const finished = useOperationEnd(
    [...(own?.operations || []), ...state.jobs],
    !!application.snapshot?.application.running,
  );
  const tabs: Tab<View>[] = [
    { id: "options", label: "Options" },
    { id: "progress", label: "Progress" },
    { id: "context", label: "Context" },
    {
      id: "images",
      label: "Images",
      // Image work another project saved here waits for a choice.
      status: application.snapshot?.imagesForeign && (
        <StatusIcon
          status={displayMarks.needs_review}
          label={displayLabels.needs_review}
          size={14}
        />
      ),
    },
    // QA shows once the assistant has prepared its task.
    ...(qa
      ? [
          {
            id: "qa" as const,
            label: "Text QA",
            status:
              questions > 0 ? (
                <StatusIcon
                  status={displayMarks.needs_review}
                  label={displayLabels.needs_review}
                  size={14}
                />
              ) : (
                qa.unreadable && (
                  <StatusIcon
                    status={displayMarks.blocked}
                    label={displayLabels.blocked}
                    size={14}
                  />
                )
              ),
          },
        ]
      : []),
    ...(playtest
      ? [
          {
            id: "playtest" as const,
            label: "Playtest",
            status: playtest.unreadable && (
              <StatusIcon
                status={displayMarks.blocked}
                label={displayLabels.blocked}
                size={14}
              />
            ),
          },
        ]
      : []),
    ...(state.release ? [{ id: "release" as const, label: "Release" }] : []),
  ];
  // A tab that goes, such as Text QA once it starts over, leaves Progress,
  // which stays when the tab comes back. One not here yet, such as Text QA
  // before the game's QA state arrives, is shown once it is.
  const present = tabs.some((tab) => tab.id === selected);
  const presentBefore = useRef(present);
  useEffect(() => {
    if (presentBefore.current && !present) setView("progress");
    presentBefore.current = present;
  }, [present]);
  const view = present ? selected : "progress";
  const disabled = state.active || action.busy || draft.committing;
  const edit = <K extends keyof TranslationOptions>(
    key: K,
    value: TranslationOptions[K],
  ) =>
    draft.session.edit((current) => ({
      ...current,
      options: { ...current.options, [key]: value },
    }));
  const show = (next: View) =>
    action.run(async () => {
      await flushDrafts();
      setView(next);
    });
  const copy = (key: string) =>
    action.run(
      async () => {
        await flushDrafts();
        if (draft.dirty) await draft.save();
        const result = await api.translation.prepare(project.id);
        await window.dazedtl.copyText(result.handoff);
      },
      "Starting prompt copied. Paste it into your coding assistant to begin or resume.",
      key,
    );
  // The same prompt starts and resumes; once the assistant has reported,
  // copying it again resumes the saved work.
  const started = !!state.progress?.updated_at;
  // An API run can wait hours at the provider, and the prompt hands its
  // results back to the assistant; only an operation changing the game holds
  // the prompt.
  const copyDisabled = operating(state.jobs) || action.busy || draft.committing;
  // The assistant records the version the user gives before it starts.
  const versionNeeded =
    state.git?.configured || state.gameVersion
      ? ""
      : "Set the game version on Options first.";
  const run = latestApiRun(attemptJobs(state));
  // The page's main action ends every tab's footer. A second copy, such as
  // the API run's reminder, reports under its own key beside itself.
  const copyControl = (
    variant: "primary" | "default" = "primary",
    key = "copy",
  ) => (
    <ActionControl
      variant={variant}
      label={
        (draft.dirty ? "Save and copy" : "Copy") +
        (started ? " prompt to resume" : " starting prompt")
      }
      disabled={copyDisabled || !!versionNeeded}
      disabledReason={versionNeeded}
      pending={action.busy && action.key === key}
      pendingText="Copying…"
      error={action.key === key ? action.error : ""}
      notice={action.key === key ? action.notice : ""}
      onClick={() => void copy(key)}
    />
  );
  const saveOptions = () =>
    void action.run(draft.save, "Project options saved.");
  const optionsBody = useRef<HTMLDivElement>(null);
  useShortcut(
    saveKey,
    draft.dirty && !action.busy ? saveOptions : null,
    optionsBody,
    { inFields: true },
  );
  return (
    <PageLayout
      variant="editor"
      wide={view === "images"}
      className="lens-method"
      aria-label="Assistant-led workspace"
    >
      <PageHeader
        title="Assistant-led"
        actions={
          // The workspace folder exists once the assistant sets it up.
          state.initialized && (
            <div className="actions">
              <Button
                disabled={action.busy}
                onClick={() =>
                  action.run(() =>
                    window.dazedtl.openFolder("projectWorkspace"),
                  )
                }
              >
                <FolderOpen size={16} />
                Open workspace folder
              </Button>
            </div>
          )
        }
      />
      <div className="frame-row">
        <Tabs
          id="translation"
          label="Assistant-led sections"
          items={tabs}
          value={view}
          disabled={action.busy}
          onChange={(next) => void show(next)}
        />
      </div>
      <PageMessages>
        <Message
          message={
            owned ||
            [
              "copy",
              "resume",
              "approve",
              "pause",
              "estimate-declined",
              "copy-declined",
            ].includes(action.key) ||
            action.key.startsWith("qa-")
              ? ""
              : action.error
          }
          onDismiss={action.clear}
        />
        <GameWarnings
          warnings={[...state.warnings, ...(state.progress?.warnings || [])]}
        />
      </PageMessages>
      <TabPanel id="translation" value={view}>
        {view === "progress" && (
          <>
            <PageBody>
              <ProgressPanel
                state={state}
                options={options}
                action={action}
                openProject={openProject}
                showOptions={() => void show("options")}
                settings={settings}
                disabled={disabled}
                resume={copyControl("default", "resume")}
                qa={qa}
                finalCheck={finalCheck}
                checksOnly={checksOnly}
                openQa={() => void show("qa")}
                feedback={
                  state.toolFeedback && (
                    <ToolFeedbackRow
                      project={project}
                      feedback={state.toolFeedback}
                    />
                  )
                }
              />
            </PageBody>
            <ActionBar feedback={<Feedback dirty={draft.dirty} />}>
              {/* An estimate the user can approve or estimate again holds
                  the one primary; declined lines estimate in their panel. */}
              {copyControl(
                (approvableQuote(run) || estimateOutdated(run)) &&
                  !(estimateOutdated(run) && run?.finishes)
                  ? "default"
                  : "primary",
              )}
            </ActionBar>
          </>
        )}
        {view === "options" && (
          <>
            <PageBody ref={optionsBody}>
              <OptionsPanel
                project={project}
                state={state}
                options={options}
                edit={edit}
                disabled={disabled}
                settings={settings}
              />
              <GameUpdateConfig
                project={project}
                state={state}
                disabled={disabled}
                settings={settings}
              />
            </PageBody>
            <ActionBar feedback={<Feedback dirty={draft.dirty} />}>
              {draft.dirty && (
                <>
                  <Button
                    disabled={action.busy}
                    onClick={() => action.run(draft.discard)}
                  >
                    Discard draft
                  </Button>
                  <Button
                    title={`Save project options (${shortcutLabel.save})`}
                    aria-keyshortcuts={shortcutKeys.save}
                    disabled={action.busy}
                    onClick={saveOptions}
                  >
                    Save project options
                  </Button>
                </>
              )}
              {copyControl()}
            </ActionBar>
          </>
        )}
        {view === "context" && (
          <ContextPanel state={state} copy={copyControl} />
        )}
        {view === "qa" && qa && (
          <TextQaTab
            projectId={project.id}
            qa={qa}
            byUnits={state.qaByUnits}
            outside={state.textQaOutside}
            playtest={playtest}
            action={action}
            disabled={disabled}
            finished={finished}
            copy={copyControl()}
          />
        )}
        {view === "playtest" && playtest && (
          <PlaytestTab
            projectId={project.id}
            playtest={playtest}
            job={plays.at(-1)}
            release={plays
              .filter((item) => item.action === "release_playtest")
              .at(-1)}
            action={action}
            disabled={disabled}
            waiting={
              assistantRunState(state.progress, started, finalCheck) !== "done"
            }
            copy={copyControl()}
          />
        )}
        {view === "release" && state.release && (
          <ReleaseTab
            state={state}
            release={state.release}
            action={action}
            disabled={disabled}
            showOptions={() => void show("options")}
            copy={copyControl("default")}
          />
        )}
        {view === "images" && (
          <>
            <PageBody className="image-task-body">
              <Tabs
                id="media-views"
                label="Images views"
                variant="secondary"
                value={media}
                onChange={setMedia}
                items={[
                  { id: "images", label: "Images" },
                  { id: "movies", label: "Movies" },
                ]}
              />
              {media === "images" ? (
                <ImageManager
                  key={project.id}
                  projectId={project.id}
                  observed={application.snapshot?.images}
                  foreign={application.snapshot?.imagesForeign}
                  footer={{
                    target: imageFooter,
                    next: (variant) =>
                      copyControl(
                        variant === "primary" ? "primary" : "default",
                      ),
                  }}
                  onOpenEditor={setEditorAssets}
                />
              ) : (
                <MovieManager
                  key={project.id}
                  projectId={project.id}
                  footer={{
                    target: imageFooter,
                    next: (variant) =>
                      copyControl(
                        variant === "primary" ? "primary" : "default",
                      ),
                  }}
                />
              )}
            </PageBody>
            <div className="footer-slot" ref={setImageFooter} />
          </>
        )}
      </TabPanel>
      {editorAssets && (
        <ImageTextEditor
          projectId={project.id}
          assetIds={editorAssets}
          observationKey={application.snapshot}
          onClose={() => setEditorAssets(null)}
        />
      )}
    </PageLayout>
  );
}
