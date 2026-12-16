import {
  useEffect,
  useEffectEvent,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  Captions,
  ChevronDown,
  Ear,
  Eye,
  Film,
  MessageSquareText,
  MoreHorizontal,
  Pause,
  Play,
  Search,
  Volume2,
  VolumeX,
} from "lucide-react";
import type {
  Movie,
  MovieChange,
  MovieLine,
  MovieState,
} from "../../api/contracts";
import { moviesApi, movieUrl } from "../../api/movies";
import { messageOf } from "../../api/errors";
import { useAction } from "../../state/useAction";
import { ActionBar } from "../../ui/ActionBar";
import { ActionControl } from "../../ui/ActionControl";
import { ActionSlot } from "../../ui/ActionSlot";
import { AssistantTask, type AssistantTaskState } from "../../ui/AssistantTask";
import { Button } from "../../ui/Button";
import { DialogBody, DialogHeader } from "../../ui/Dialog";
import { Message } from "../../ui/Feedback";
import { FileName } from "../../ui/FileName";
import { Menu, MenuItem } from "../../ui/Menu";
import { Modal } from "../../ui/Modal";
import { SegmentedControl } from "../../ui/SegmentedControl";
import { StatusIcon } from "../../ui/StatusIcon";
import { StepProgress } from "../../ui/StepProgress";
import {
  displayLabels,
  displayMarks,
  type DisplayState,
} from "../../ui/displayStatus";
import { plural } from "../../ui/displayText";
import { ImageFolders } from "../images/ImageFolders";
import { imageSteps } from "../images/imageFlow";
import {
  lineAt,
  movieFlow,
  movieStatus,
  stamp,
  type MovieFilter,
} from "./movieFlow";

// While a copied task waits, its report is looked for this often; while
// DazedTL reads or draws movies, their state this often.
const REPORT_CHECK_MS = 5000;
const WORK_CHECK_MS = 1500;
const movieCount = (count: number) => plural(count, "movie");

export function MovieManager({
  projectId,
  footer: host,
}: {
  projectId: string;
  /** The host page's footer slot, which this manager's ActionBar fills. */
  footer: {
    target: HTMLElement | null;
    back?: ReactNode;
    next: (variant: "primary" | "quiet") => ReactNode;
  };
}) {
  const [state, setState] = useState<MovieState | null>(null);
  const [loadError, setLoadError] = useState("");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<MovieFilter>("all");
  const [folder, setFolder] = useState("");
  const [tileSize, setTileSize] = useState(136);
  const [current, setCurrent] = useState("");
  const [comparing, setComparing] = useState("");
  const action = useAction();
  const refresh = useEffectEvent(async (name = "") => {
    try {
      const value = name
        ? (await moviesApi.action(projectId, name)).state
        : await moviesApi.state(projectId);
      setState(value);
      setLoadError("");
    } catch (error) {
      setLoadError(messageOf(error));
    }
  });
  // A project's first visit reads its movies once; later visits find them.
  useEffect(() => {
    void (async () => {
      await refresh();
      const value = await moviesApi.state(projectId).catch(() => null);
      if (value && !value.scanned && !value.work.running) await refresh("scan");
    })();
  }, [projectId]);
  const working =
    !!state && (!!state.work.running || !!state.work.waiting.length);
  const waiting =
    !!state &&
    [state.investigation.status, state.subtitling.status].some(
      (status) => status === "waiting" || status === "partial",
    );
  useEffect(() => {
    if (!working) return;
    const timer = setInterval(() => void refresh(), WORK_CHECK_MS);
    return () => clearInterval(timer);
  }, [working]);
  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(() => void refresh("pickup"), REPORT_CHECK_MS);
    return () => clearInterval(timer);
  }, [waiting]);

  const flow = state ? movieFlow(state) : null;
  const movies = useMemo(() => state?.movies ?? [], [state]);
  const shown = useMemo(
    () =>
      movies.filter(
        (movie) =>
          (!folder || movie.folder === folder) &&
          (!query.trim() ||
            movie.path.toLowerCase().includes(query.trim().toLowerCase())) &&
          (filter === "all" ||
            (filter === "recommended" && movie.recommended) ||
            (filter === "translated" &&
              (movie.status === "ready" || movie.status === "applied"))),
      ),
    [movies, folder, query, filter],
  );
  const folders = useMemo(() => {
    const counts = new Map<string, number>();
    for (const movie of movies)
      counts.set(movie.folder, (counts.get(movie.folder) || 0) + 1);
    return [...counts].map(([path, count]) => ({ path, count }));
  }, [movies]);
  const viewed = movies.find((movie) => movie.path === current) || null;
  const compared = movies.find((movie) => movie.path === comparing) || null;

  /** Runs the movie action `name`, saving `changes` first when given, in
   * one action, so a save already running can't drop the action. */
  const perform = async (
    name: string,
    options = {},
    changes?: Record<string, MovieChange>,
  ) => {
    let copied = false;
    const result = await action.run(
      async () => {
        if (changes) setState(await moviesApi.update(projectId, changes));
        const reply = await moviesApi.action(projectId, name, options);
        setState(reply.state);
        if (reply.text) {
          await window.dazedtl.copyText(reply.text);
          copied = true;
        }
      },
      "",
      name,
    );
    if (result.ok && copied)
      action.succeed("Copied. Paste it into your coding assistant.", name);
  };
  /** Changes the movie `path`, or every movie in it when it lists several,
   * in one update: a second update while the first runs would be dropped. */
  const change = async (
    path: string | string[],
    value: Record<string, unknown>,
  ) => {
    const paths = typeof path === "string" ? [path] : path;
    await action.run(
      async () =>
        setState(
          await moviesApi.update(
            projectId,
            Object.fromEntries(paths.map((item) => [item, value])),
          ),
        ),
      "",
      "update",
    );
  };

  // Before the movies are read, and over another project's work, the
  // footer still holds the host's own controls.
  const hostFooter = (
    <ActionSlot target={host.target}>
      <ActionBar
        feedback={<div className="image-footer-context">{host.back}</div>}
      >
        {host.next("quiet")}
      </ActionBar>
    </ActionSlot>
  );
  if (!state || !flow)
    return (
      <section className="image-manager movie-manager" aria-label="Movies">
        <div className="image-grid-empty">
          <Film size={30} aria-hidden="true" />
          <span>{loadError || "Reading the game's movies…"}</span>
        </div>
        {hostFooter}
      </section>
    );

  if (state.foreign)
    return (
      <section className="image-manager movie-manager" aria-label="Movies">
        <div className="image-grid-empty">
          <Film size={30} aria-hidden="true" />
          <span>
            Movie work in this game folder was saved by another project.
          </span>
          <ActionControl
            label="Use this work"
            pending={action.busy}
            error={action.error}
            onClick={() => void perform("adopt")}
          />
        </div>
        {hostFooter}
      </section>
    );
  const counts = state.counts;
  const cardState: AssistantTaskState = flow.problem
    ? "blocked"
    : flow.waiting
      ? "waiting"
      : flow.step === "choose"
        ? "needs_review"
        : flow.step === "apply"
          ? "ready"
          : flow.step === "done"
            ? counts.applied
              ? "applied"
              : "done"
            : "not_started";
  const description = flow.problem
    ? flow.problem
    : !counts.movies && state.scanned
      ? "DazedTL found no movies in this game."
      : flow.step === "investigate"
        ? state.investigation.status === "waiting"
          ? "Your assistant is listing the game's movies and checking whether the game can show subtitles itself; if it can't, they are drawn into copies of the movies. Choose movies myself stops it and keeps what it found."
          : "Your assistant finds the movies with words in them and checks whether the game can show subtitles itself. To skip it, tick the movies to subtitle yourself."
        : flow.step === "choose"
          ? `${movieCount(counts.chosen)} to subtitle. Untick any to leave out, or tick other movies to add them.`
          : flow.step === "translate"
            ? state.subtitling.status === "waiting"
              ? `Your assistant is subtitling ${movieCount(counts.notStarted || counts.noted)}. Their lines appear as it saves them.`
              : `${movieCount(counts.notStarted)} in your list ${counts.notStarted === 1 ? "has" : "have"} no subtitles yet. Copy the subtitle task to continue.`
            : flow.step === "apply"
              ? `${movieCount(counts.ready)} subtitled. Watch ${counts.ready === 1 ? "it" : "them"}, Compare shows before and after, and tell your assistant about anything to redo.`
              : counts.applied
                ? `${movieCount(counts.applied)} ${counts.applied === 1 ? "has its" : "have their"} subtitles in the game.`
                : "Nothing is ticked to subtitle. Tick movies to subtitle them.";
  const method =
    state.shown === "game"
      ? "The game shows the subtitles itself: DazedTL's add-on draws them over each movie, so the movie files stay as they are."
      : "The subtitles are drawn into a copy of each movie, in its own format, since this game can't show them itself.";
  const steps = imageSteps.map((item) =>
    item.id === "investigate" &&
    flow.step !== "investigate" &&
    state.investigation.status === "stopped"
      ? { ...item, state: "started" as const }
      : item,
  );
  const busy = action.busy;
  const footer = (
    <ActionBar
      feedback={
        <div className="image-footer-context">
          {host.back}
          <Message message={action.error} />
          {action.notice && <span>{action.notice}</span>}
        </div>
      }
    >
      <Menu
        trigger={
          <>
            <MoreHorizontal size={16} aria-hidden="true" />
            More
          </>
        }
        label="More movie actions"
        align="end"
        disabled={busy}
      >
        <MenuItem disabled={working} onSelect={() => void perform("scan")}>
          Read the movies again
        </MenuItem>
        <MenuItem
          disabled={!counts.applied}
          onSelect={() => void perform("restore")}
        >
          Take the subtitles out of the game
        </MenuItem>
      </Menu>
      {state.investigation.status === "waiting" && (
        <ActionControl
          label="Choose movies myself"
          disabled={busy}
          pending={busy && action.key === "choose_myself"}
          onClick={() => void perform("choose_myself")}
        />
      )}
      {flow.step === "investigate" && (
        <ActionControl
          label="Copy investigation task"
          variant={
            state.investigation.status === "waiting" ? "default" : "primary"
          }
          disabled={busy || !counts.movies}
          disabledReason={counts.movies ? "" : "This game has no movies."}
          pending={busy && action.key === "investigation_task"}
          pendingText="Copying…"
          onClick={() => void perform("investigation_task")}
        />
      )}
      {(flow.step === "choose" || flow.step === "translate") && (
        <ActionControl
          label={`Copy subtitle task${counts.notStarted ? ` (${counts.notStarted})` : ""}`}
          variant={
            state.subtitling.status === "waiting" ? "default" : "primary"
          }
          disabled={busy || !counts.notStarted}
          disabledReason={
            counts.notStarted ? "" : "Tick the movies to subtitle first."
          }
          pending={busy && action.key === "subtitle_task"}
          pendingText="Copying…"
          onClick={() => void perform("subtitle_task")}
        />
      )}
      {counts.noted > 0 && !counts.notStarted && (
        <ActionControl
          label={`Copy revision task (${counts.noted})`}
          disabled={busy}
          pending={busy && action.key === "subtitle_task"}
          pendingText="Copying…"
          onClick={() => void perform("subtitle_task")}
        />
      )}
      {(counts.ready > 0 || flow.step === "apply") && (
        <ActionControl
          label={`Apply to game${counts.ready ? ` (${counts.ready})` : ""}`}
          variant={flow.step === "apply" ? "primary" : "default"}
          disabled={busy || !counts.ready || flow.drawing > 0}
          disabledReason={
            flow.drawing
              ? `Drawing the subtitles into ${movieCount(flow.drawing)}…`
              : counts.ready
                ? ""
                : "No movie in your list has new subtitles."
          }
          pending={busy && action.key === "apply"}
          pendingText="Applying…"
          onClick={() => void perform("apply")}
        />
      )}
      {host.next(flow.step === "done" ? "primary" : "quiet")}
    </ActionBar>
  );

  return (
    <section className="image-manager movie-manager" aria-label="Movies">
      <div className="image-manager-body">
        <div className="image-manager-work">
          <AssistantTask
            title="Movie subtitles"
            state={cardState}
            description={description}
          >
            {state.shownChecked && (
              <p className="movie-method">
                <Captions size={16} aria-hidden="true" />
                <span>{method}</span>
              </p>
            )}
            <StepProgress
              label="Movie subtitle steps"
              steps={steps}
              current={
                flow.step === "done"
                  ? steps.length
                  : Math.max(
                      0,
                      steps.findIndex((item) => item.id === flow.step),
                    )
              }
            />
          </AssistantTask>
          <div className="image-browser-toolbar">
            <div className="image-search">
              <Search size={16} aria-hidden="true" />
              <input
                type="search"
                aria-label="Search movies"
                placeholder="Search filenames or paths…"
                maxLength={200}
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </div>
            <Menu
              trigger={
                <>
                  Select
                  <ChevronDown size={14} aria-hidden="true" />
                </>
              }
              label="Tick movies"
              align="start"
              disabled={busy}
            >
              <MenuItem
                onSelect={() =>
                  void change(
                    shown.map((movie) => movie.path),
                    { chosen: true },
                  )
                }
              >
                Tick all shown ({shown.length})
              </MenuItem>
              <MenuItem
                onSelect={() =>
                  void change(
                    shown.map((movie) => movie.path),
                    { chosen: false },
                  )
                }
              >
                Untick all shown
              </MenuItem>
            </Menu>
            <label className="image-size-label">
              Size
              <input
                aria-label="Thumbnail size"
                type="range"
                min={96}
                max={208}
                step={8}
                value={tileSize}
                onChange={(event) => setTileSize(Number(event.target.value))}
              />
            </label>
          </div>
          <SegmentedControl
            label="Show movies"
            className="image-views movie-views"
            value={filter}
            options={(
              [
                ["recommended", "Recommended", counts.recommended],
                ["translated", "Translated", counts.ready + counts.applied],
                ["all", "All movies", counts.movies],
              ] as const
            )
              .filter(
                ([value, , count]) =>
                  count > 0 || value === "all" || value === filter,
              )
              .map(([value, label, count]) => ({
                value,
                label: (
                  <>
                    {label}
                    <span className="image-view-count" data-room={count}>
                      <span>{count}</span>
                    </span>
                  </>
                ),
              }))}
            onChange={(next) => next && setFilter(next)}
          />
          {state.work.running && (
            <div className="image-index-progress" role="status">
              <span>{state.work.running}…</span>
            </div>
          )}
          <div className="image-browser">
            <ImageFolders
              folders={folders}
              indexed={counts.movies}
              folder={folder}
              onChoose={setFolder}
            />
            <div className="image-grid-viewport movie-grid-viewport">
              {shown.length ? (
                <div
                  className="movie-grid"
                  aria-label="Movies"
                  style={{
                    gridTemplateColumns: `repeat(auto-fill, minmax(${tileSize}px, 1fr))`,
                  }}
                >
                  {shown.map((movie) => (
                    <MovieTile
                      key={movie.path}
                      projectId={projectId}
                      movie={movie}
                      viewed={movie.path === current}
                      disabled={busy}
                      onView={() => setCurrent(movie.path)}
                      onTick={(chosen) => void change(movie.path, { chosen })}
                      onCompare={() => setComparing(movie.path)}
                    />
                  ))}
                </div>
              ) : (
                <div className="image-grid-empty">
                  <Film size={30} aria-hidden="true" />
                  <span>
                    {state.scanned
                      ? "No movies match."
                      : "Reading the game's movies…"}
                  </span>
                </div>
              )}
            </div>
          </div>
        </div>
        <MovieViewer
          projectId={projectId}
          movie={viewed}
          onCompare={() => viewed && setComparing(viewed.path)}
        />
      </div>
      <ActionSlot target={host.target}>{footer}</ActionSlot>
      {compared && (
        <MovieCompare
          projectId={projectId}
          movie={compared}
          busy={busy}
          error={action.error}
          languages={state.languages}
          onClose={() => setComparing("")}
          onEdit={(index, text) =>
            void change(compared.path, { translations: { [index]: text } })
          }
          onNote={(note) => void change(compared.path, { note })}
          onRevise={(note) =>
            void perform(
              "subtitle_task",
              {},
              note === compared.note
                ? undefined
                : { [compared.path]: { note } },
            )
          }
        />
      )}
    </section>
  );
}

function usePoster(projectId: string, movie: Movie) {
  const [data, setData] = useState("");
  useEffect(() => {
    if (!movie.poster || data) return;
    let current = true;
    moviesApi
      .poster(projectId, movie.path)
      .then((value) => current && setData(value.data))
      .catch(() => undefined);
    return () => {
      current = false;
    };
  }, [projectId, movie.path, movie.poster, data]);
  return data;
}

function MovieTile({
  projectId,
  movie,
  viewed,
  disabled,
  onView,
  onTick,
  onCompare,
}: {
  projectId: string;
  movie: Movie;
  viewed: boolean;
  disabled: boolean;
  onView: () => void;
  onTick: (chosen: boolean) => void;
  onCompare: () => void;
}) {
  const poster = usePoster(projectId, movie);
  const display = movieStatus(movie);
  const name = movie.path.split("/").pop() || movie.path;
  return (
    <article
      className="image-tile movie-tile"
      data-selected={movie.chosen}
      data-highlighted={viewed}
      onClick={onView}
    >
      <label
        className="image-tile-select"
        onClick={(event) => event.stopPropagation()}
      >
        <input
          aria-label={`Select ${name}`}
          type="checkbox"
          checked={movie.chosen}
          disabled={disabled}
          onChange={(event) => onTick(event.target.checked)}
        />
      </label>
      <div
        className="image-tile-preview movie-tile-preview"
        title={[
          movie.path,
          displayLabels[display],
          movie.reason || movie.skipped,
        ]
          .filter(Boolean)
          .join("\n")}
      >
        {poster ? (
          <img src={poster} alt="" />
        ) : (
          <Film size={24} aria-hidden="true" />
        )}
        <span
          className="image-tile-status"
          role="img"
          aria-label={displayLabels[display]}
        >
          <StatusIcon status={displayMarks[display]} size={14} />
        </span>
        {movie.note && (
          <span
            className="image-tile-note"
            role="img"
            aria-label="Revision note"
            title={`Revision note: ${movie.note}`}
          >
            <MessageSquareText size={14} aria-hidden="true" />
          </span>
        )}
        {movie.info && (
          <span className="movie-tile-length">
            <Film size={12} aria-hidden="true" />
            {stamp(movie.info.duration, false)}
          </span>
        )}
      </div>
      <div className="image-tile-footer">
        <FileName className="image-tile-name" name={name} title={movie.path} />
        <Button
          variant="quiet"
          className="image-tile-compare"
          aria-label={`Compare ${name}`}
          title={`Compare ${name}`}
          onClick={(event) => {
            event.stopPropagation();
            onCompare();
          }}
        >
          <Eye size={14} aria-hidden="true" />
        </Button>
      </div>
    </article>
  );
}

/** Whether the player can play a movie yet, asking again while a copy it
 * can play is made. */
function usePlayable(projectId: string, movie: string | null) {
  const [ready, setReady] = useState<{ movie: string; error: string } | null>(
    null,
  );
  useEffect(() => {
    if (!movie) return;
    let current = true;
    let timer = 0;
    const ask = () =>
      moviesApi.playable(projectId, movie).then(
        (value) => {
          if (!current) return;
          if (value.path) setReady({ movie, error: "" });
          else timer = window.setTimeout(ask, WORK_CHECK_MS);
        },
        (error) => current && setReady({ movie, error: messageOf(error) }),
      );
    void ask();
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [projectId, movie]);
  return ready?.movie === movie ? ready : null;
}

/** The movie's picture with its subtitles drawn over it as the game shows
 * them, and a shared bar; `follower` plays a second picture in step. */
function MoviePlayer({
  projectId,
  movie,
  subtitled = true,
  time,
  onTime,
  seekTo,
  onPlaying,
  follower,
}: {
  projectId: string;
  movie: Movie;
  subtitled?: boolean;
  time: number;
  onTime: (time: number) => void;
  seekTo: { at: number } | null;
  onPlaying?: (playing: boolean) => void;
  /** A picture shown before this one, such as the original in Compare. */
  follower?: ReactNode;
}) {
  const video = useRef<HTMLVideoElement>(null);
  const playable = usePlayable(projectId, movie.path);
  const [playing, setPlayingState] = useState(false);
  const setPlaying = (value: boolean) => {
    setPlayingState(value);
    onPlaying?.(value);
  };
  const [muted, setMuted] = useState(false);
  const duration = movie.info?.duration || 0;
  useEffect(() => {
    if (seekTo && video.current) video.current.currentTime = seekTo.at;
  }, [seekTo]);
  const caption = subtitled ? lineAt(movie.lines, time)?.translation || "" : "";
  const marks = movie.lines.map((line) => ({
    left: duration ? (line.start / duration) * 100 : 0,
    width: duration ? ((line.end - line.start) / duration) * 100 : 0,
  }));
  return (
    <div className="movie-player">
      <div className="movie-stage-row">
        {follower}
        <div className="movie-stage">
          {playable && !playable.error ? (
            <video
              ref={video}
              src={movieUrl(projectId, movie.path)}
              muted={muted}
              preload="metadata"
              onTimeUpdate={(event) => onTime(event.currentTarget.currentTime)}
              onSeeked={(event) => onTime(event.currentTarget.currentTime)}
              onPlay={() => setPlaying(true)}
              onPause={() => setPlaying(false)}
              onEnded={() => setPlaying(false)}
            />
          ) : (
            <span className="movie-stage-note">
              {playable?.error || "Making a copy the player can play…"}
            </span>
          )}
          {caption && <span className="movie-caption">{caption}</span>}
        </div>
      </div>
      <div className="movie-bar">
        <Button
          variant="quiet"
          aria-label={playing ? "Pause" : "Play"}
          disabled={!playable || !!playable.error}
          onClick={() =>
            video.current?.paused
              ? void video.current.play()
              : video.current?.pause()
          }
        >
          {playing ? (
            <Pause size={16} aria-hidden="true" />
          ) : (
            <Play size={16} aria-hidden="true" />
          )}
        </Button>
        <span className="movie-time">
          {stamp(time)} / {stamp(duration, false)}
        </span>
        <div className="movie-track">
          {marks.map((mark, index) => (
            <span
              key={index}
              className="movie-track-line"
              style={{ left: `${mark.left}%`, width: `${mark.width}%` }}
            />
          ))}
          <input
            type="range"
            aria-label="Position"
            min={0}
            max={duration || 1}
            step={0.1}
            value={Math.min(time, duration || 1)}
            disabled={!playable || !!playable.error}
            onChange={(event) => {
              if (video.current)
                video.current.currentTime = Number(event.target.value);
            }}
          />
        </div>
        <Button
          variant="quiet"
          aria-label={muted ? "Sound on" : "Sound off"}
          onClick={() => setMuted(!muted)}
        >
          {muted ? (
            <VolumeX size={16} aria-hidden="true" />
          ) : (
            <Volume2 size={16} aria-hidden="true" />
          )}
        </Button>
      </div>
    </div>
  );
}

function LineList({
  lines,
  time,
  onSeek,
}: {
  lines: MovieLine[];
  time: number;
  onSeek: (at: number) => void;
}) {
  const shown = lineAt(lines, time);
  return (
    <ol className="movie-lines" aria-label="Lines">
      {lines.map((line, index) => (
        <li key={index} data-current={line === shown || undefined}>
          <button type="button" onClick={() => onSeek(line.start)}>
            <span className="movie-line-time">{stamp(line.start)}</span>
            <span className="movie-line-text">
              <span>{line.source}</span>
              <span>{line.translation}</span>
            </span>
            {line.heard && (
              <span
                className="movie-heard"
                title="Heard only: nothing printed or in the game's files confirms these words."
              >
                <Ear size={14} aria-hidden="true" />
                Heard only
              </span>
            )}
          </button>
        </li>
      ))}
    </ol>
  );
}

function MovieViewer({
  projectId,
  movie,
  onCompare,
}: {
  projectId: string;
  movie: Movie | null;
  onCompare: () => void;
}) {
  const [time, setTime] = useState(0);
  const [seekTo, setSeekTo] = useState<{ at: number } | null>(null);
  if (!movie)
    return (
      <figure className="image-viewer movie-viewer" aria-label="Movie viewer">
        <div className="image-viewer-canvas image-viewer-empty">
          <Film size={24} aria-hidden="true" />
          <span>Click a movie to preview it.</span>
        </div>
      </figure>
    );
  const display = movieStatus(movie);
  return (
    <figure className="image-viewer movie-viewer" aria-label="Movie viewer">
      <MoviePlayer
        key={movie.path}
        projectId={projectId}
        movie={movie}
        time={time}
        onTime={setTime}
        seekTo={seekTo}
      />
      {movie.lines.length ? (
        <LineList
          lines={movie.lines}
          time={time}
          onSeek={(at) => setSeekTo({ at })}
        />
      ) : (
        <p className="movie-lines-empty">
          {movie.skipped
            ? `Skipped: ${movie.skipped}`
            : "Its lines show here once your assistant subtitles it."}
        </p>
      )}
      <figcaption className="movie-viewer-footer">
        <FileName
          name={movie.path.split("/").pop() || movie.path}
          title={movie.path}
        />
        {movie.info && (
          <span className="muted">
            {movie.info.width} × {movie.info.height} ·{" "}
            {stamp(movie.info.duration, false)}
          </span>
        )}
        <span className="movie-viewer-status">
          <StatusIcon status={displayMarks[display]} size={14} />
          {displayLabels[display]}
        </span>
        <Button variant="link" onClick={onCompare}>
          Compare
        </Button>
      </figcaption>
    </figure>
  );
}

function MovieCompare({
  projectId,
  movie,
  busy,
  error,
  languages,
  onClose,
  onEdit,
  onNote,
  onRevise,
}: {
  projectId: string;
  movie: Movie;
  busy: boolean;
  error: string;
  languages: MovieState["languages"];
  onClose: () => void;
  onEdit: (index: number, text: string) => void;
  onNote: (note: string) => void;
  /** Copies the revision task, saving `note` first when it changed. */
  onRevise: (note: string) => void;
}) {
  const [time, setTime] = useState(0);
  const [seekTo, setSeekTo] = useState<{ at: number } | null>(null);
  const [note, setNote] = useState(movie.note);
  const [playing, setPlaying] = useState(false);
  const display: DisplayState = movieStatus(movie);
  const heard = movie.heard;
  const original = (
    <div className="movie-stage movie-stage-original" aria-label="Original">
      <MovieMirror
        projectId={projectId}
        movie={movie}
        time={time}
        playing={playing}
      />
    </div>
  );
  return (
    <Modal
      label="Compare movies"
      size="lg"
      className="movie-compare"
      onDismiss={onClose}
    >
      <DialogHeader
        title="Compare movies"
        description={movie.path}
        onClose={onClose}
      />
      <DialogBody className="movie-compare-body">
        <div className="movie-compare-status">
          <StatusIcon status={displayMarks[display]} size={14} />
          <span>{displayLabels[display]}</span>
          <span className="muted">
            {plural(movie.lines.length, "line")}
            {heard ? `, ${heard} heard only` : ""}
          </span>
        </div>
        <div className="movie-compare-heads">
          <span>Original</span>
          <span>With subtitles</span>
        </div>
        <MoviePlayer
          projectId={projectId}
          movie={movie}
          time={time}
          onTime={setTime}
          seekTo={seekTo}
          onPlaying={setPlaying}
          follower={original}
        />
        <div className="movie-compare-lines" role="table" aria-label="Lines">
          <div role="row" className="movie-compare-head">
            <span role="columnheader">Time</span>
            <span role="columnheader">{languages.source}</span>
            <span role="columnheader">{languages.target}</span>
            <span role="columnheader" />
          </div>
          {movie.lines.map((line, index) => (
            <div
              role="row"
              key={index}
              data-current={lineAt(movie.lines, time) === line || undefined}
            >
              <span role="cell" className="movie-line-time">
                {stamp(line.start)}
              </span>
              <span role="cell">{line.source}</span>
              <span role="cell">
                <input
                  aria-label={`${languages.target} at ${stamp(line.start)}`}
                  defaultValue={line.translation}
                  maxLength={300}
                  disabled={busy}
                  onBlur={(event) =>
                    event.target.value.trim() !== line.translation &&
                    event.target.value.trim() &&
                    onEdit(index, event.target.value.trim())
                  }
                />
              </span>
              <span role="cell" className="movie-compare-actions">
                {line.heard && (
                  <span className="movie-heard">
                    <Ear size={14} aria-hidden="true" />
                    Heard only
                  </span>
                )}
                <Button
                  variant="link"
                  onClick={() => setSeekTo({ at: line.start })}
                >
                  Play line
                </Button>
              </span>
            </div>
          ))}
        </div>
        <label className="movie-compare-note">
          Revision notes
          <textarea
            rows={3}
            maxLength={4000}
            placeholder="Describe the change for your coding assistant…"
            value={note}
            onChange={(event) => setNote(event.target.value)}
            onBlur={() => note !== movie.note && onNote(note)}
          />
        </label>
      </DialogBody>
      <ActionBar feedback={<Message message={error} />}>
        <ActionControl
          label="Copy revision task"
          disabled={busy || !note.trim()}
          disabledReason={
            note.trim() ? "" : "Write a revision note for your assistant first."
          }
          // Keeps the press from leaving the note, whose save on leaving
          // would disable this button before the release; the click saves
          // the note itself.
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => onRevise(note)}
        />
        <Button variant="primary" onClick={onClose}>
          Done
        </Button>
      </ActionBar>
    </Modal>
  );
}

/** The original picture beside the subtitled one, playing and pausing with
 * it and kept at its time. */
function MovieMirror({
  projectId,
  movie,
  time,
  playing,
}: {
  projectId: string;
  movie: Movie;
  time: number;
  playing: boolean;
}) {
  const video = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    const element = video.current;
    if (!element) return;
    if (playing && element.paused) void element.play().catch(() => undefined);
    if (!playing && !element.paused) element.pause();
  }, [playing]);
  useEffect(() => {
    const element = video.current;
    // Seeking only when it drifts keeps a playing picture smooth.
    if (
      element &&
      Math.abs(element.currentTime - time) > (playing ? 0.3 : 0.05)
    )
      element.currentTime = time;
  }, [time, playing]);
  return (
    <video
      ref={video}
      muted
      preload="metadata"
      src={movieUrl(projectId, movie.path)}
    />
  );
}
