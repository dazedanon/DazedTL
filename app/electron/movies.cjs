// The movies the Movies view plays, streamed from files the backend vouches
// for. An address names a project and one of its movies, never a path, so
// the page plays only a movie of a project, or DazedTL's playable copy of
// one (movies_playable), and Chromium's own file loader answers its range
// requests, which seeking needs.
const { protocol, net } = require("electron");
const { pathToFileURL } = require("node:url");

const scheme = "dazedtl-movie";

/** Before the app is ready: lets the page stream and seek these addresses. */
function registerMovieScheme() {
  protocol.registerSchemesAsPrivileged([
    {
      scheme,
      privileges: {
        standard: true,
        secure: true,
        stream: true,
        supportFetchAPI: true,
      },
    },
  ]);
}

/** Once the backend runs: answers dazedtl-movie://play/<project>/<movie>. */
function serveMovies(request) {
  protocol.handle(scheme, async (incoming) => {
    const parts = new URL(incoming.url).pathname.split("/").filter(Boolean);
    if (parts.length !== 2) return new Response(null, { status: 404 });
    const [project, movie] = parts.map(decodeURIComponent);
    try {
      const found = await request("movies_playable", {
        project_id: project,
        movie,
      });
      if (!found?.path) return new Response(null, { status: 404 });
      return net.fetch(pathToFileURL(found.path).toString(), {
        headers: incoming.headers,
      });
    } catch {
      return new Response(null, { status: 404 });
    }
  });
}

module.exports = { registerMovieScheme, serveMovies };
