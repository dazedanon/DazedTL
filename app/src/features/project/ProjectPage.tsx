import { useRef, useState } from "react";
import { ArrowRight, Check, Folder, FolderOpen, X } from "lucide-react";
import { api } from "../../api/client";
import type { AppState, Project } from "../../api/contracts";
import { useApplication } from "../../app/ApplicationProvider";
import { flushDrafts } from "../../state/leaveGuards";
import { useAction } from "../../state/useAction";
import { ActionBar } from "../../ui/ActionBar";
import { ActionControl } from "../../ui/ActionControl";
import { ActionList, ActionRow } from "../../ui/ActionList";
import { Button } from "../../ui/Button";
import { CatMark } from "../../ui/CatMark";
import { HelpPopover } from "../../ui/HelpPopover";
import { JobStatus } from "../../ui/JobStatus";
import { Notice } from "../../ui/Notice";
import { PageBody, PageHeader, PageLayout } from "../../ui/PageLayout";
import { PathText } from "../../ui/PathText";
import { Section } from "../../ui/Section";
import { StatusIcon } from "../../ui/StatusIcon";
import { TabPanel, Tabs, type Tab } from "../../ui/Tabs";
import { displayLabels, displayMarks } from "../../ui/displayStatus";
import { useRefocus } from "../../ui/useRefocus";
import { engineLabel, sentence } from "../../ui/displayText";
import { AssistantTaskList } from "../assistant/AssistantTaskList";
import { RecentProjectName } from "./RecentProject";
import { useAssistantTasks } from "../assistant/useAssistantTasks";
import type { GuidedProgress, projectAmounts } from "../guided/progress";
import { guidedReview } from "../runs/RunStrip";
import type { GuidedIntent } from "../guided/workspace/model";
import { VersionsPanel } from "../translation/VersionsPanel";
import type { SettingsSection } from "../settings/Settings";
import { CheckpointsPanel, type CheckpointsView } from "./CheckpointsPanel";
import { methodLabels } from "./MethodDialog";
import { ExportImport } from "./TranslationFile";

export type ProjectTab = "status" | "checkpoints" | "exchange";
/** What removing a game from the recent list does, wherever it is offered. */
export const removeHint =
  "Remove from list. Opening the game again brings it back with its work.";
type Amounts = ReturnType<typeof projectAmounts>;

/**
 * The game's own page: where it stands, its checkpoints and runs, and its
 * translation file. Every translation method shares these tools here.
 */
export default function ProjectPage({
  state,
  busy,
  open,
  select,
  recent,
  remove,
  report,
  progress,
  amounts,
  tab,
  onTab,
  checkpointsView,
  onCheckpointsView,
  openTask,
  openTranslation,
  openLines,
  chooseMethod,
  settings,
  openGuided,
}: {
  state: AppState;
  busy: boolean;
  open: () => void;
  select: (id: string) => void;
  /** The recent list, without games being removed. */
  recent: Project[];
  remove: (id: string) => void;
  report: (error: unknown) => void;
  progress: GuidedProgress | null;
  amounts: Amounts | null;
  tab: ProjectTab;
  onTab: (tab: ProjectTab) => void;
  /** Checkpoints' view: its changes or the Runs list. */
  checkpointsView: CheckpointsView;
  onCheckpointsView: (view: CheckpointsView) => void;
  openTask: (step: string, task: string) => void;
  openTranslation: (view?: "images" | "options") => void;
  /** Opens Lines, where lines handed to the assistant wait. */
  openLines: () => void;
  chooseMethod: () => void;
  /** Opens Settings, at a section when one is given. */
  settings: (section?: SettingsSection) => void;
  /** Opens Translation for a review that belongs to the Guided workspace. */
  openGuided: (intent: GuidedIntent) => void;
}) {
  const project = state.project;
  if (!project)
    return (
      <NoProject
        recent={recent}
        busy={busy}
        open={open}
        select={select}
        remove={remove}
      />
    );
  const available = !!project.available;
  const tabs: Tab<ProjectTab>[] = [
    { id: "status", label: "Status" },
    { id: "checkpoints", label: "Checkpoints", disabled: !available },
    // A file's lines belong to a method's work.
    {
      id: "exchange",
      label: "Export/Import",
      disabled: !available || !project.method,
    },
  ];
  // The panel is the tab the strip shows: a tab that became unavailable,
  // such as after the game moved, gives way to Status.
  const shown = tabs.find((item) => item.id === tab && !item.disabled)
    ? tab
    : "status";
  return (
    <PageLayout variant="editor" className="project-page" aria-label="Project">
      <PageHeader
        title={project.name}
        description={
          // Each action sits beside what it changes: the method, and the
          // folder the path names.
          <span className="path-line">
            <span>{engineLabel(project.engine_label || project.engine)}</span>
            <span>·</span>
            <span>
              {project.method
                ? methodLabels[project.method]
                : "No method chosen"}
            </span>
            {/* Every game has another method to switch to: Assistant-led
                and Manual take any engine. */}
            {project.method && (
              <Button
                variant="link"
                disabled={busy || !available}
                onClick={chooseMethod}
              >
                Change method
              </Button>
            )}
            <span>·</span>
            {available ? (
              <Button
                variant="link"
                aria-label="Open folder"
                onClick={() =>
                  window.dazedtl.openFolder("project").catch(report)
                }
              >
                <FolderOpen size={14} aria-hidden="true" />
                <PathText path={project.source} />
              </Button>
            ) : (
              <PathText path={project.source} />
            )}
          </span>
        }
      />
      <div className="frame-row">
        <Tabs
          id="project"
          label="Project sections"
          value={shown}
          onChange={onTab}
          items={tabs}
        />
      </div>
      <TabPanel id="project" value={shown}>
        {shown === "status" && (
          <ProjectStatus
            state={state}
            project={project}
            busy={busy}
            progress={progress}
            amounts={amounts}
            openTask={openTask}
            openTranslation={openTranslation}
            openLines={openLines}
            chooseMethod={chooseMethod}
            settings={settings}
          />
        )}
        {shown === "checkpoints" && (
          <ProjectCheckpoints
            project={project}
            view={checkpointsView}
            onView={onCheckpointsView}
            openTask={openTask}
            openGuided={openGuided}
            openTranslation={openTranslation}
          />
        )}
        {shown === "exchange" && (
          <ExportImport project={project} disabled={busy} />
        )}
      </TabPanel>
    </PageLayout>
  );
}

function ProjectStatus({
  state,
  project,
  busy,
  progress,
  amounts,
  openTask,
  openTranslation,
  openLines,
  chooseMethod,
  settings,
}: {
  state: AppState;
  project: Project;
  busy: boolean;
  progress: GuidedProgress | null;
  amounts: Amounts | null;
  openTask: (step: string, task: string) => void;
  openTranslation: (view?: "images" | "options") => void;
  openLines: () => void;
  chooseMethod: () => void;
  settings: (section?: SettingsSection) => void;
}) {
  const operation = project.operation;
  const active =
    !!operation && ["ready", "running", "waiting"].includes(operation.status);
  const guided = project.method === "guided" && progress;
  // The latest operation shows once. Guided's card names the next task, so
  // the operation sits beside it; every other card is the operation itself.
  const beside = guided && operation;
  // One Continue: the next required task, or the last opened task once every
  // required task is done.
  const target = guided ? progress.next || progress.last : null;
  const assistantTasks = useAssistantTasks();
  const assistantList = project.available && (
    <AssistantTaskList
      projectId={project.id}
      tasks={assistantTasks}
      busy={busy}
      open={(task) =>
        "page" in task.place
          ? openLines()
          : project.method === "guided"
            ? openTask(task.place.step, task.place.task)
            : openTranslation("images")
      }
    />
  );
  const primary = !project.available ? (
    <FindGameFolder project={project} disabled={busy || state.running} />
  ) : !project.method ? (
    <Button variant="primary" disabled={busy} onClick={chooseMethod}>
      Choose translation method
    </Button>
  ) : guided && target ? (
    <Button
      variant="primary"
      disabled={busy}
      onClick={() => openTask(target.step, target.task)}
    >
      {/* Nothing done yet is a start, not a return to saved work. */}
      {!progress.stages.some((stage) => stage.done)
        ? "Start"
        : progress.next
          ? "Continue"
          : "Resume"}
      : {target.title}
      <ArrowRight size={15} aria-hidden="true" />
    </Button>
  ) : (
    <Button variant="primary" disabled={busy} onClick={() => openTranslation()}>
      Open {methodLabels[project.method]}
      <ArrowRight size={15} aria-hidden="true" />
    </Button>
  );
  return (
    <>
      <PageBody className="project-status">
        {beside && active && <JobStatus job={beside} />}
        {!project.available || !project.method ? (
          <ActionList>
            <ActionRow
              title={
                !project.available
                  ? project.status
                  : "Choose how to translate this game"
              }
              description={
                !project.available
                  ? project.detail
                  : "Guided steps walk through each stage with estimates; Assistant-led hands the whole game to your coding assistant; Manual translates a file your own tools extracted."
              }
            />
          </ActionList>
        ) : guided ? (
          <>
            <ActionList>
              <ActionRow
                label={
                  progress.next ? (
                    <>
                      <span className="project-next-stage">
                        Next step · {progress.next.stage}
                      </span>
                      <strong>{progress.next.title}</strong>
                      <small>{progress.next.description}</small>
                      {progress.last && (
                        <Button
                          variant="link"
                          className="project-last-opened"
                          disabled={busy}
                          onClick={() =>
                            openTask(progress.last!.step, progress.last!.task)
                          }
                        >
                          Last opened: {progress.last.title}
                        </Button>
                      )}
                    </>
                  ) : (
                    <>
                      <span className="project-next-stage">Next step</span>
                      <strong>Required tasks are done</strong>
                      <small>
                        Build a release when the translation is ready.
                      </small>
                    </>
                  )
                }
              />
            </ActionList>
            {assistantList}
            {amounts && <ProjectAmounts amounts={amounts} />}
            <Section title="Tasks" className="project-tasks-section">
              <ol className="project-stages">
                {progress.stages.map((stage, index) => (
                  <li key={stage.id}>
                    <h3>
                      <span
                        className="guided-stage-marker"
                        data-state={
                          stage.complete
                            ? "done"
                            : stage.tasks.some((task) => task.done)
                              ? "started"
                              : undefined
                        }
                        aria-hidden="true"
                      >
                        {stage.complete ? (
                          <Check size={12} strokeWidth={3} />
                        ) : (
                          index + 1
                        )}
                      </span>
                      {stage.short}
                      {/* With one required task, the mark already says it all. */}
                      {stage.total > 1 && (
                        <span className="project-stage-count">
                          {stage.done}/{stage.total}
                        </span>
                      )}
                    </h3>
                    <ul>
                      {stage.tasks.map((task) => (
                        <li key={task.id}>
                          {task.review ? (
                            <StatusIcon
                              status={displayMarks.needs_review}
                              label={displayLabels.needs_review}
                              size={14}
                            />
                          ) : task.done || !task.optional ? (
                            <StatusIcon
                              status={task.done ? "done" : "idle"}
                              label={task.done ? "Complete" : "Not done"}
                              size={14}
                            />
                          ) : (
                            <span className="project-task-mark" />
                          )}
                          {/* Inline, so Optional wraps with a long title. */}
                          <span>
                            <Button
                              variant="link"
                              disabled={busy}
                              aria-current={
                                task.id === target?.task ? "step" : undefined
                              }
                              onClick={() => openTask(stage.id, task.id)}
                            >
                              {task.title}
                            </Button>
                            {(task.review || (task.optional && !task.done)) && (
                              <>
                                {" "}
                                <span className="project-task-optional">
                                  {task.review
                                    ? displayLabels.needs_review
                                    : "Optional"}
                                </span>
                              </>
                            )}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </li>
                ))}
              </ol>
            </Section>
          </>
        ) : (
          <ActionList>
            <ActionRow
              label={
                <>
                  <span className="project-next-stage">
                    {methodLabels[project.method]}
                  </span>
                  {operation ? (
                    <JobStatus job={operation} />
                  ) : (
                    <>
                      <strong>{project.status}</strong>
                      {project.detail && <small>{project.detail}</small>}
                    </>
                  )}
                </>
              }
            />
          </ActionList>
        )}
        {/* A Manual game has no assistant; another method's tasks return
            with it. */}
        {project.method === "len" && assistantList}
        {beside && !active && (
          <p className="project-activity">
            Last activity: {beside.label}
            {beside.status !== "complete" &&
              ` · ${sentence(beside.status.replaceAll("_", " "))}`}
          </p>
        )}
        {!state.provider_ready && (
          <Notice tone="warning">
            <span>Choose a connection and model before API translation.</span>
            <Button
              variant="link"
              disabled={busy}
              onClick={() => settings("api")}
            >
              Open Settings
            </Button>
          </Notice>
        )}
      </PageBody>
      <ActionBar feedback={null}>{primary}</ActionBar>
    </>
  );
}

/**
 * Find game folder: the user picks where the game is now, and the project
 * continues there once the backend finds the same game in it.
 */
function FindGameFolder({
  project,
  disabled,
}: {
  project: Project;
  disabled: boolean;
}) {
  const application = useApplication();
  const action = useAction({ observer: application });
  return (
    <ActionControl
      label="Find game folder"
      variant="primary"
      icon={<FolderOpen size={16} aria-hidden="true" />}
      disabled={disabled || action.busy}
      pending={action.busy}
      pendingText="Checking the folder…"
      error={action.error}
      onClick={() =>
        action.run(async () => {
          const source = await window.dazedtl.chooseFolder();
          if (!source) return;
          await flushDrafts();
          await api.locate(project.id, source);
        })
      }
    />
  );
}

/** Amounts appear once there is something to count; zeroes stay hidden. */
function ProjectAmounts({ amounts }: { amounts: Amounts }) {
  const figures = [
    (amounts.done > 0 || amounts.counting) && {
      key: "lines",
      // Holds its place while the backend counts, so the others stay put.
      value: amounts.counting
        ? "Counting…"
        : amounts.total !== null
          ? `${amounts.done.toLocaleString()} / ${amounts.total.toLocaleString()}`
          : amounts.done.toLocaleString(),
      label: "lines translated",
    },
    (amounts.outputs > 0 || amounts.countingFiles) && {
      key: "applied",
      // Saved files the count may still find translated are not known yet.
      value: amounts.countingFiles
        ? "Counting…"
        : `${amounts.applied} / ${amounts.outputs}`,
      label: "files applied",
    },
    amounts.cost > 0 && {
      key: "cost",
      value: `$${amounts.cost.toFixed(2)}`,
      label: "recorded cost",
      help: "The engine's per-file cost receipts and OpenRouter Batch charges. Other Batch charges appear only in your provider's billing.",
    },
  ].filter(Boolean) as {
    key: string;
    value: string;
    label: string;
    help?: string;
  }[];
  if (!figures.length) return null;
  return (
    <dl className="project-amounts">
      {figures.map((figure) => (
        <div key={figure.key}>
          <dt>
            {figure.label}
            {figure.help && (
              <>
                {" "}
                <HelpPopover label={figure.label}>{figure.help}</HelpPopover>
              </>
            )}
          </dt>
          <dd>{figure.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function ProjectCheckpoints({
  project,
  view,
  onView,
  openTask,
  openGuided,
  openTranslation,
}: {
  project: Project;
  view: CheckpointsView;
  onView: (view: CheckpointsView) => void;
  openTask: (step: string, task: string) => void;
  openGuided: (intent: GuidedIntent) => void;
  openTranslation: (view?: "images" | "options") => void;
}) {
  const { snapshot } = useApplication();
  const translation = snapshot?.translation;
  const [target, setTarget] = useState<HTMLDivElement | null>(null);
  if (!translation || translation.projectId !== project.id) return null;
  const guided = project.method === "guided";
  return (
    <>
      <PageBody>
        <CheckpointsPanel
          project={project}
          state={translation}
          review={guided ? guidedReview(openGuided) : undefined}
          view={view}
          onView={onView}
          update={
            <VersionsPanel
              guided={guided}
              project={project}
              state={translation}
              onPrepare={
                guided
                  ? () => openTask("setup", "setup")
                  : project.method === "len"
                    ? () => openTranslation("options")
                    : undefined
              }
              openTask={guided ? openTask : undefined}
              openFiles={
                guided
                  ? (group, files) =>
                      openGuided({ kind: "select", group, files })
                  : undefined
              }
              actionTarget={target}
            />
          }
        />
      </PageBody>
      <ActionBar feedback={null}>
        <div ref={setTarget} className="action-bar-slot" />
      </ActionBar>
    </>
  );
}

/** With no game open, the page offers to open one or a recent project. */
function NoProject({
  recent: all,
  busy,
  open,
  select,
  remove,
}: {
  recent: Project[];
  busy: boolean;
  open: () => void;
  select: (id: string) => void;
  remove: (id: string) => void;
}) {
  const recent = all.slice(0, 5);
  const list = useRef<HTMLDivElement>(null);
  const refocus = useRefocus(() => [
    ...(list.current?.querySelectorAll<HTMLElement>("button:not(:disabled)") ||
      []),
  ]);
  return (
    <PageLayout className="project-page" aria-label="Project">
      <PageHeader title="Project" />
      <ActionList>
        <ActionRow
          label={
            <span className="project-welcome">
              <CatMark drawing="full" className="project-welcome-cat" />
              <span>
                <strong>No project open</strong>
                <small>
                  {`Open a game to get started${recent.length ? ", or choose a recent project below." : "."}`}
                </small>
              </span>
            </span>
          }
        >
          <Button variant="primary" disabled={busy} onClick={open}>
            <FolderOpen size={16} aria-hidden="true" />
            Open a game
          </Button>
        </ActionRow>
      </ActionList>
      {!!recent.length && (
        <Section title="Recent projects" className="project-recents">
          <div ref={list} className="project-recent-list">
            {recent.map((item) => (
              <div key={item.id} className="project-recent">
                <Button disabled={busy} onClick={() => select(item.id)}>
                  <Folder size={17} aria-hidden="true" />
                  <RecentProjectName project={item} />
                  <ArrowRight size={15} aria-hidden="true" />
                </Button>
                <Button
                  variant="quiet"
                  className="project-recent-remove"
                  aria-label={`Remove ${item.name} from the list`}
                  title={removeHint}
                  disabled={busy}
                  onClick={(event) => {
                    refocus(event.currentTarget);
                    remove(item.id);
                  }}
                >
                  <X size={15} aria-hidden="true" />
                </Button>
              </div>
            ))}
          </div>
        </Section>
      )}
    </PageLayout>
  );
}
