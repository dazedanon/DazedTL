/** Images: the shared Image Manager and, as its Movies view, the shared
 * Movie Manager, hosted in the Guided workspace. */
import { ImageManager } from "../../../images/ImageManager";
import { MovieManager } from "../../../movies/MovieManager";
import type { GuidedWorkspace } from "../useGuidedWorkspace";
import type { TaskView } from "./view";

export function imagesView(w: GuidedWorkspace): TaskView {
  const {
    project,
    application,
    taskFooter,
    setEditorAssets,
    advance,
    back,
    reviewPending,
  } = w;
  return {
    content: (
      <ImageManager
        key={project.id}
        projectId={project.id}
        observed={application.snapshot?.images}
        foreign={application.snapshot?.imagesForeign}
        footer={{
          target: taskFooter,
          back: back(),
          next: (variant) => advance(undefined, undefined, variant),
        }}
        onOpenEditor={setEditorAssets}
        // Applying goes through the shared review of a task's ready work.
        applyControl={(apply) =>
          reviewPending({
            only: "images",
            label: `Apply to game${apply.ready ? ` (${apply.ready.toLocaleString()})` : ""}`,
            variant: apply.primary ? "primary" : "default",
            blocked: apply.blocked || apply.reason,
            choice: { images: apply.ready },
          })
        }
      />
    ),
  };
}

export function moviesView(w: GuidedWorkspace): TaskView {
  const { project, taskFooter, advance, back } = w;
  return {
    heading: {
      title: "Movies",
      description: "Subtitle the game's movies.",
    },
    content: (
      <MovieManager
        key={project.id}
        projectId={project.id}
        footer={{
          target: taskFooter,
          back: back(),
          next: (variant) => advance(undefined, undefined, variant),
        }}
      />
    ),
  };
}
