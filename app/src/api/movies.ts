import { request } from "./transport";
import type { MovieChange } from "./contracts";

export const moviesApi = {
  state: (project_id: string) => request("movies_state", { project_id }),
  update: (project_id: string, changes: Record<string, MovieChange>) =>
    request("movies_update", { project_id, changes }),
  action: (
    project_id: string,
    action: string,
    options: Record<string, unknown> = {},
  ) => request("movies_action", { project_id, action, options }),
  poster: (project_id: string, movie: string) =>
    request("movies_poster", { project_id, movie }),
  /** Whether the player can start the movie yet: a copy of a format it
   * can't play is made first. */
  playable: (project_id: string, movie: string) =>
    request("movies_playable", { project_id, movie }),
};

/** The address the app's player streams a movie from (electron/movies.cjs). */
export const movieUrl = (projectId: string, movie: string) =>
  `dazedtl-movie://play/${encodeURIComponent(projectId)}/${encodeURIComponent(movie)}`;
