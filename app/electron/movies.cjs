// The movies the Movies view plays, streamed from files the backend vouches
// for. An address names a project and one of its movies, never a path, so
// the page plays only a movie of a project, or DazedTL's playable copy of
// one (movies_playable), and Chromium's own file loader reads the range of
// it each request asks for, which seeking needs.
const { protocol, net } = require("electron");
const fs = require("node:fs");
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
      const response = await net.fetch(pathToFileURL(found.path).toString(), {
        headers: incoming.headers,
      });
      return await ranged(response, incoming.headers.get("range"), found.path);
    } catch {
      return new Response(null, { status: 404 });
    }
  });
}

/**
 * The file loader's answer to a range request: the range's bytes, but
 * answered as the whole file, 200 without Content-Range, which the player
 * takes for a movie it can't seek in once it has more than it buffered.
 * Says it is that range, as a web server does.
 */
async function ranged(response, range, file) {
  const asked = /^bytes=(\d+)-(\d*)$/.exec(range || "");
  if (!asked || response.status !== 200) return response;
  const size = (await fs.promises.stat(file)).size;
  const start = Number(asked[1]);
  if (start >= size) {
    await response.body?.cancel();
    return new Response(null, {
      status: 416,
      headers: { "Content-Range": `bytes */${size}` },
    });
  }
  const end = Math.min(asked[2] ? Number(asked[2]) : size - 1, size - 1);
  return new Response(response.body, {
    status: 206,
    headers: {
      "Content-Type":
        response.headers.get("content-type") || "application/octet-stream",
      "Content-Range": `bytes ${start}-${end}/${size}`,
      "Content-Length": String(end - start + 1),
      "Accept-Ranges": "bytes",
    },
  });
}

module.exports = { registerMovieScheme, serveMovies };
