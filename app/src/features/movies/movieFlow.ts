import type { Movie, MovieLine, MovieState } from "../../api/contracts";
import type { DisplayState } from "../../ui/displayStatus";

/** The Movies view's filters: the movies with words, those with
 * subtitles, or every movie. */
export type MovieFilter = "recommended" | "translated" | "all";

/** Where the Movies steps stand: the step the backend names, whether a
 * copied task is with the assistant, the problem a report or work met, and
 * how many movies are still being drawn into. */
export function movieFlow(state: MovieState) {
  const problems = [
    ...(state.investigation.errors || []),
    ...(state.subtitling.errors || []),
    ...Object.values(state.work.errors),
  ];
  return {
    step: state.step === "scan" ? ("investigate" as const) : state.step,
    waiting: [state.investigation.status, state.subtitling.status].some(
      (status) => status === "waiting" || status === "partial",
    ),
    problem: problems[0] || "",
    drawing: state.movies.filter((movie) => movie.drawing).length,
  };
}

/** A movie's status as every screen names it. */
export function movieStatus(movie: Movie): DisplayState {
  if (movie.drawing) return "working";
  // A movie the investigation found without words is left out, as Images
  // leaves out an image without text.
  if (!movie.chosen && movie.words === "none" && movie.status === "not_started")
    return "skipped";
  return movie.status;
}

/** The line shown at `time`, if any. */
export function lineAt(lines: MovieLine[], time: number) {
  return lines.find((line) => line.start <= time && time < line.end) || null;
}

/** A time as people read it, such as 1:02.5, or 1:02 without `tenths`. */
export function stamp(seconds: number, tenths = true) {
  const total = Math.max(0, seconds);
  const minutes = Math.floor(total / 60);
  const rest = total - minutes * 60;
  return tenths
    ? `${minutes}:${rest.toFixed(1).padStart(4, "0")}`
    : `${minutes}:${String(Math.floor(rest)).padStart(2, "0")}`;
}
