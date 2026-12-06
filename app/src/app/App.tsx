import { useEffect, useEffectEvent, useRef, useState } from "react";
import {
  BookOpen,
  Bot,
  Columns2,
  Gamepad2,
  Route,
  Settings2,
  FolderOpen,
  ChevronDown,
  ListChecks,
  Check,
  FileJson,
  TextAlignStart,
  X,
} from "lucide-react";
import { api } from "../api/client";
import { flushDrafts } from "../state/leaveGuards";
import { useAction } from "../state/useAction";
import type { GuidedStep, Screen, TranslationMethod } from "../api/contracts";
import { useApplication } from "./ApplicationProvider";
import Settings, { type SettingsSection } from "../features/settings/Settings";
import Updates from "../features/settings/Updates";
import Guide from "../features/guide/Guide";
import { GuideOpener } from "../ui/GuideLink";
import type { GuideSection } from "../ui/guideSections";
import { PageHeader, PageLayout, PageMessages } from "../ui/PageLayout";
import { CatMark } from "../ui/CatMark";
import GuidedWorkflow from "../features/guided/GuidedWorkflow";
import { guidedProgress, projectAmounts } from "../features/guided/progress";
import type { GuidedIntent } from "../features/guided/workspace/model";
import ProjectPage, {
  removeHint,
  type ProjectTab,
} from "../features/project/ProjectPage";
import type { CheckpointsView } from "../features/project/CheckpointsPanel";
import { MethodDialog } from "../features/project/MethodDialog";
import { assistantTasksHeading } from "../features/assistant/AssistantTaskList";
import { useAssistantTasks } from "../features/assistant/useAssistantTasks";
import Translation, {
  type TranslationView,
} from "../features/translation/Translation";
import ManualTranslation from "../features/translation/ManualTranslation";
import Compare from "../features/compare/Compare";
import Lines from "../features/lines/Lines";
import { compareOffered } from "../features/compare/compareView";
import { Menu, MenuItem, MenuSeparator } from "../ui/Menu";
import { RecentProjectName } from "../features/project/RecentProject";
import { Button } from "../ui/Button";
import { Message } from "../ui/Feedback";
import { ShareActions } from "./ShareActions";
import { ErrorBoundary } from "./ErrorBoundary";
import { LanguagesProvider } from "./LanguagesProvider";
import { OriginalRecordProvider } from "../ui/OriginalRecord";
import { updateAttention, useUpdates } from "./updates";

const workspaces: readonly Screen[] = ["guided", "manual", "translation"];

export default function App() {
  const application = useApplication();
  const state = application.snapshot?.application;
  const action = useAction({ observer: application });
  // Settings stays mounted after its first visit so its session survives.
  const [settingsOpened, setSettingsOpened] = useState(false);
  const [settingsDirty, setSettingsDirty] = useState(false);
  // A Settings section another page asked for, such as GameUpdate.
  const [settingsRequest, setSettingsRequest] = useState<{
    section: SettingsSection;
  }>();
  if (state?.screen === "settings" && !settingsOpened) setSettingsOpened(true);
  // The Guide too, so it keeps its place; each request opens it at a section.
  const [guideOpened, setGuideOpened] = useState(false);
  const [guideRequest, setGuideRequest] = useState<{
    section?: GuideSection;
  }>();
  if (state?.screen === "guide" && !guideOpened) setGuideOpened(true);
  const [projectTab, setProjectTab] = useState<ProjectTab>("status");
  const [checkpointsView, setCheckpointsView] =
    useState<CheckpointsView>("changes");
  const [methodOpen, setMethodOpen] = useState(false);
  // A newly opened game asks for its method once it is observed.
  const [askMethod, setAskMethod] = useState(false);
  const [intent, setIntent] = useState<GuidedIntent | null>(null);
  const project = state?.project;
  // Compare stays mounted after its first visit too, keeping each tab's
  // choices and results while another page shows; each game starts fresh.
  const [compareOpened, setCompareOpened] = useState(false);
  if (state?.screen === "compare" && !compareOpened) setCompareOpened(true);
  // Lines stays mounted the same way, keeping its open file and its place.
  const [linesOpened, setLinesOpened] = useState(false);
  if (state?.screen === "lines" && !linesOpened) setLinesOpened(true);
  // A file another page asked Lines to show; each request opens it again.
  const [linesRequest, setLinesRequest] = useState<{ file: string }>();
  // Project tabs and requests belong to one game; switching starts fresh.
  const [owner, setOwner] = useState(project?.id);
  if (owner !== project?.id) {
    setOwner(project?.id);
    setProjectTab("status");
    setCheckpointsView("changes");
    setIntent(null);
    setMethodOpen(false);
    setCompareOpened(state?.screen === "compare");
    setLinesOpened(state?.screen === "lines");
    setLinesRequest(undefined);
  }
  if (askMethod && project) {
    setAskMethod(false);
    if (!project.method && project.available) setMethodOpen(true);
  }
  const loaded = !!state;
  const reportReady = useEffectEvent((error: unknown) => action.report(error));
  const ready = useRef(false);
  useEffect(() => {
    if (!loaded || ready.current) return;
    ready.current = true;
    window.dazedtl.ready().catch(reportReady);
  }, [loaded]);
  const open = () =>
    action.run(async () => {
      const source = await window.dazedtl.chooseFolder();
      if (!source) return;
      await flushDrafts();
      await api.open(source);
      await application.settle();
      application.navigate("project");
      setAskMethod(true);
    });
  const select = (id: string) =>
    action.run(async () => {
      await flushDrafts();
      await api.select(id);
      await application.settle();
      application.navigate("project");
    });
  // Other games leave the list at once, so several can go in a row; one
  // whose removal fails comes back, and the error shows.
  const [removing, setRemoving] = useState<ReadonlySet<string>>(new Set());
  const recent = state?.recent.filter((item) => !removing.has(item.id)) ?? [];
  const remove = (id: string) => {
    if (id === project?.id) {
      void action.run(async () => {
        await flushDrafts();
        await api.remove(id);
        await application.settle();
        application.navigate("project");
      });
      return;
    }
    if (removing.has(id)) return;
    setRemoving((ids) => new Set(ids).add(id));
    const since = application.mark();
    void api
      .remove(id)
      .then(() => application.settle(since))
      .catch(action.report)
      .finally(() =>
        setRemoving((ids) => {
          const next = new Set(ids);
          next.delete(id);
          return next;
        }),
      );
  };
  const navigate = (screen: Screen) =>
    action.run(async () => {
      await flushDrafts();
      application.navigate(screen);
      // Linking a new Guided project is real setup work. Existing pages use
      // their observed data and do not send a navigation request to Python.
      if (
        ["guided", "manual"].includes(screen) &&
        !application.snapshot?.guided
      ) {
        await api.navigate(screen);
      }
    });
  const openSettings = (section?: SettingsSection) => {
    if (section) setSettingsRequest({ section });
    void navigate("settings");
  };
  const openLines = (file: string) => {
    setLinesRequest({ file });
    void navigate("lines");
  };
  const openGuide = (section?: GuideSection) => {
    setGuideRequest({ section });
    void navigate("guide");
  };
  // The one Translation entry opens the method the game uses, or asks.
  const [translationView, setTranslationView] = useState<TranslationView>();
  const openTranslation = (view?: TranslationView) => {
    setTranslationView(view);
    if (!project?.method) setMethodOpen(true);
    else void navigate(project.method === "guided" ? "guided" : "translation");
  };
  const chooseMethod = (method: TranslationMethod) =>
    void action.run(async () => {
      await flushDrafts();
      await api.method(project!.id, method);
      await application.settle();
      setMethodOpen(false);
      application.navigate(method === "guided" ? "guided" : "translation");
    });
  // Checkpoints opens on its changes, or on the Runs list for a run.
  const openProject = (place: "checkpoints" | "runs") =>
    void action.run(async () => {
      await flushDrafts();
      setProjectTab("checkpoints");
      setCheckpointsView(place === "runs" ? "runs" : "changes");
      application.navigate("project");
    });
  // The top bar's count opens the Project page's list of copied tasks.
  const assistantTasks = useAssistantTasks();
  const openAssistantTasks = () =>
    void action.run(async () => {
      await flushDrafts();
      setProjectTab("status");
      application.navigate("project");
      requestAnimationFrame(() =>
        document
          .getElementById(assistantTasksHeading)
          ?.scrollIntoView({ block: "nearest" }),
      );
    });
  const openTask = (step: string, task: string) =>
    void action.run(async () => {
      await flushDrafts();
      application.navigateGuided(project!.id, {
        step: step as GuidedStep,
        task,
      });
      application.navigate("guided");
    });
  const openGuided = (request: GuidedIntent) =>
    void action.run(async () => {
      await flushDrafts();
      if (request.kind === "select")
        application.navigateGuided(project!.id, {
          step: "translate",
          task: request.group,
        });
      application.navigate("guided");
      setIntent(request);
    });
  // The Project page reads Guided progress from the observed snapshot.
  const guidedState = application.snapshot?.guided;
  const translationState = application.snapshot?.translation;
  const progress =
    project &&
    guidedState?.projectId === project.id &&
    translationState?.projectId === project.id
      ? guidedProgress(guidedState, translationState, {
          plugins: application.snapshot?.plugins,
          images: application.snapshot?.images,
          pluginsForeign: application.snapshot?.pluginsForeign,
          imagesForeign: application.snapshot?.imagesForeign,
          assistantTasks: application.snapshot?.assistantTasks,
        })
      : null;
  const amounts = progress && guidedState ? projectAmounts(guidedState) : null;
  const error = application.stopped
    ? application.error
    : action.error || application.error;
  // The workspace never opening is not still starting.
  const unopened = !state && !!application.error;
  const connection = application.stopped
    ? "App unavailable"
    : state
      ? "App ready"
      : unopened
        ? "Workspace unavailable"
        : "Starting…";
  const workspace = !!state && workspaces.includes(state.screen);
  const updates = useUpdates();
  return (
    <GuideOpener value={openGuide}>
      <div className="app">
        <header className="topbar">
          <div className="brand">
            <CatMark drawing="head" className="brand-mark" />
            <span>
              Dazed<span className="brand-accent">TL</span>
            </span>
          </div>
          {project && (
            <Menu
              variant="quiet"
              className="current-project"
              title={project.name}
              label="Switch project"
              align="start"
              disabled={action.busy}
              trigger={
                <>
                  <FolderOpen size={17} aria-hidden="true" />
                  <span>{project.name}</span>
                  <ChevronDown size={14} aria-hidden="true" />
                </>
              }
            >
              {recent.map((item) => (
                <div key={item.id} className="project-menu-row">
                  <MenuItem
                    className="project-menu-item"
                    current={item.id === project.id}
                    onSelect={() => {
                      if (item.id !== project.id) void select(item.id);
                    }}
                  >
                    <FolderOpen size={16} aria-hidden="true" />
                    <RecentProjectName project={item} />
                    {item.id === project.id && (
                      <Check size={15} aria-label="Open now" />
                    )}
                  </MenuItem>
                  <MenuItem
                    className="project-menu-remove"
                    aria-label={`Remove ${item.name} from the list`}
                    title={removeHint}
                    keepOpen={item.id !== project.id}
                    onSelect={() => remove(item.id)}
                  >
                    <X size={15} aria-hidden="true" />
                  </MenuItem>
                </div>
              ))}
              <MenuSeparator />
              <MenuItem onSelect={() => void open()}>Open a game…</MenuItem>
            </Menu>
          )}
          {project?.available && assistantTasks.length > 0 && (
            <Button
              variant="quiet"
              className="assistant-count"
              // Results to review stand out from tasks still with the assistant.
              data-attention={
                assistantTasks.some((task) => task.state !== "waiting") ||
                undefined
              }
              disabled={action.busy}
              onClick={openAssistantTasks}
            >
              <Bot size={16} aria-hidden="true" />
              <span>
                {assistantTasks.length}
                <span className="assistant-count-label">
                  {" "}
                  assistant {assistantTasks.length === 1 ? "task" : "tasks"}
                </span>
              </span>
            </Button>
          )}
          <span className="connection" title={connection}>
            <i
              className={application.stopped || unopened ? "disconnected" : ""}
            />
            <span className="connection-label">{connection}</span>
          </span>
        </header>
        <div className="app-body">
          <aside className="sidebar">
            <nav aria-label="Main navigation">
              {/* Pages open once the workspace is observed; until then the
                top bar says it is starting. */}
              <Button
                aria-current={state?.screen === "project" ? "page" : undefined}
                disabled={!state}
                onClick={() => navigate("project")}
              >
                <Gamepad2 size={18} />
                Project
              </Button>
              {project && (
                <Button
                  aria-current={workspace ? "page" : undefined}
                  disabled={action.busy || !project.available}
                  onClick={() => openTranslation()}
                >
                  {project.method === "len" ? (
                    <Route size={18} />
                  ) : project.method === "manual" ? (
                    <FileJson size={18} />
                  ) : (
                    <ListChecks size={18} />
                  )}
                  Translation
                </Button>
              )}
              {project && (
                <Button
                  aria-current={state?.screen === "lines" ? "page" : undefined}
                  disabled={action.busy || !project.available}
                  onClick={() => navigate("lines")}
                >
                  <TextAlignStart size={18} />
                  Lines
                </Button>
              )}
              {project && (
                <Button
                  aria-current={
                    state?.screen === "compare" ? "page" : undefined
                  }
                  // A game whose folder is missing keeps Compare while its
                  // comparison runs, as only Compare stops it.
                  disabled={
                    action.busy ||
                    !compareOffered(project, application.snapshot)
                  }
                  onClick={() => navigate("compare")}
                >
                  <Columns2 size={18} />
                  Compare
                </Button>
              )}
            </nav>
            <div className="sidebar-bottom">
              <Button
                aria-current={state?.screen === "guide" ? "page" : undefined}
                disabled={!state}
                onClick={() => openGuide()}
              >
                <BookOpen size={18} />
                Guide
              </Button>
              <ShareActions project={project} opened={!!state} />
              <Button
                aria-current={state?.screen === "settings" ? "page" : undefined}
                disabled={!state}
                onClick={() => navigate("settings")}
              >
                <Settings2 size={18} />
                Settings
                {settingsDirty && state?.screen !== "settings" ? (
                  <span
                    className="unsaved-dot"
                    role="img"
                    aria-label="Unsaved changes"
                  />
                ) : (
                  updateAttention(updates) &&
                  state?.screen !== "settings" && (
                    <span
                      className="update-dot"
                      role="img"
                      aria-label={
                        updates?.status === "ready"
                          ? "Update ready"
                          : "Update failed"
                      }
                    />
                  )
                )}
              </Button>
            </div>
          </aside>
          <main>
            {/* Before a workspace opens, its page says why instead. */}
            <PageMessages>
              <Message
                message={state ? error : ""}
                onDismiss={
                  application.stopped
                    ? undefined
                    : () => {
                        action.clear();
                        application.clearError();
                      }
                }
              />
            </PageMessages>
            {(settingsOpened || state?.screen === "settings") && (
              <div
                hidden={state?.screen !== "settings"}
                style={{ display: "contents" }}
              >
                <ErrorBoundary label="Settings">
                  <Settings
                    onDirty={setSettingsDirty}
                    request={settingsRequest}
                  />
                </ErrorBoundary>
              </div>
            )}
            {(guideOpened || state?.screen === "guide") && (
              <div
                hidden={state?.screen !== "guide"}
                style={{ display: "contents" }}
              >
                <ErrorBoundary label="Guide">
                  <Guide
                    visible={state?.screen === "guide"}
                    request={guideRequest}
                  />
                </ErrorBoundary>
              </div>
            )}
            <ErrorBoundary
              resetKey={`${project?.id}:${state?.screen}`}
              label="This view"
            >
              <LanguagesProvider project={project}>
                <OriginalRecordProvider
                  record={project?.originals}
                  stop={() =>
                    project ? api.stopOriginals(project.id) : Promise.resolve()
                  }
                >
                  {!state ? (
                    error ? (
                      // The reason says what to do; when it is a workspace this
                      // version cannot open, an update is the way out, so the
                      // updates stay reachable without it.
                      <PageLayout
                        variant="editor"
                        aria-label="Workspace unavailable"
                      >
                        <PageHeader
                          title="Workspace unavailable"
                          description={error}
                        />
                        <Updates running={false} />
                      </PageLayout>
                    ) : (
                      <p className="muted">Opening your workspace…</p>
                    )
                  ) : state.screen === "settings" ||
                    state.screen === "guide" ||
                    state.screen === "lines" ||
                    state.screen === "compare" ? null : workspace &&
                    project?.method === "guided" ? (
                    <GuidedWorkflow
                      key={project.id}
                      project={project}
                      opening={action.busy}
                      settings={openSettings}
                      openProject={openProject}
                      openLines={openLines}
                      intent={intent}
                      intentHandled={() => setIntent(null)}
                    />
                  ) : workspace && project?.method === "len" ? (
                    <Translation
                      key={project.id}
                      project={project}
                      settings={openSettings}
                      openProject={openProject}
                      view={translationView}
                    />
                  ) : workspace && project?.method === "manual" ? (
                    <ManualTranslation
                      key={project.id}
                      project={project}
                      settings={openSettings}
                    />
                  ) : (
                    <ProjectPage
                      state={state}
                      busy={action.busy}
                      open={open}
                      select={select}
                      recent={recent}
                      remove={remove}
                      report={action.report}
                      progress={progress}
                      amounts={amounts}
                      tab={projectTab}
                      onTab={(tab) =>
                        void action.run(async () => {
                          await flushDrafts();
                          setProjectTab(tab);
                        })
                      }
                      checkpointsView={checkpointsView}
                      onCheckpointsView={setCheckpointsView}
                      openTask={openTask}
                      openTranslation={openTranslation}
                      openLines={() => void navigate("lines")}
                      chooseMethod={() => setMethodOpen(true)}
                      settings={openSettings}
                      openGuided={openGuided}
                    />
                  )}
                  {project && (linesOpened || state?.screen === "lines") && (
                    <div
                      hidden={state?.screen !== "lines"}
                      style={{ display: "contents" }}
                    >
                      <ErrorBoundary label="Lines">
                        <Lines
                          key={project.id}
                          project={project}
                          visible={state?.screen === "lines"}
                          show={linesRequest}
                          openTranslation={() => openTranslation()}
                          openGuided={openGuided}
                        />
                      </ErrorBoundary>
                    </div>
                  )}
                  {project &&
                    (compareOpened || state?.screen === "compare") && (
                      <div
                        hidden={state?.screen !== "compare"}
                        style={{ display: "contents" }}
                      >
                        <ErrorBoundary label="Compare">
                          <Compare
                            key={project.id}
                            project={project}
                            visible={state?.screen === "compare"}
                          />
                        </ErrorBoundary>
                      </div>
                    )}
                </OriginalRecordProvider>
              </LanguagesProvider>
            </ErrorBoundary>
          </main>
        </div>
        {methodOpen && project && (
          <MethodDialog
            key={project.id}
            project={project}
            busy={action.busy}
            choose={chooseMethod}
            close={() => setMethodOpen(false)}
          />
        )}
      </div>
    </GuideOpener>
  );
}
