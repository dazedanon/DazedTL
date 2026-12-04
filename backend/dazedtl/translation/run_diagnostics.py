"""Save diagnostics: one file per run holding what the screens leave out
(docs/architecture.md, Run history and inspection), its record and log and
every request as it was sent with its responses, written where the user
chooses outside the game folder with every credential removed, so it can go
with a bug report."""

from datetime import UTC, datetime

from dazedtl import system
from dazedtl.compatibility.provider_responses import redacted

from .files import outside_game

FORMAT = "dazedtl-run-diagnostics"
VERSION = 1


def save(guided, project_id, run_id, path):
    """Writes run *run_id* of the project to *path*, a .json file outside
    its game folder, and says where and how many requests it holds."""
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("Choose a run of this project.")
    project = guided.projects.get(project_id)
    target = outside_game(path, project["source"], (".json",), "diagnostics file")
    if project.get("backend_id") and run_id in guided.backend.manual.jobs:
        run, requests, note = _guided(guided, project_id, run_id)
    else:
        run, requests, note = _assistant(guided.translation, project_id, run_id)
    secrets = guided.translation.secrets()
    log = run.pop("log", None)
    system.write_json(
        target,
        {
            "format": FORMAT,
            "version": VERSION,
            "saved": datetime.now(UTC).isoformat(),
            "game": {
                "title": project.get("name") or "",
                "engine": project.get("engine") or "",
                "method": project.get("method") or "",
            },
            "run": redacted(run, secrets),
            "log": redacted(log if isinstance(log, list) else [], secrets),
            # Requests are cleaned one by one, so a credential's field is
            # found however deep a request's own nesting goes.
            "requests": [redacted(request, secrets) for request in requests],
            **({"requestsNote": note} if note else {}),
        },
    )
    return {"path": str(target), "requests": len(requests)}


def _guided(guided, project_id, run_id):
    """A Guided run's full view with its log, and each saved request as the
    inspector's payload reads it."""
    from dazedtl.compatibility.process_view import Payloads

    run = guided.inspect(project_id, run_id)
    try:
        payloads = Payloads(
            guided.backend.manual.folder(run_id), guided.backend.manual.jobs[run_id]
        )
    except ValueError as error:
        return run, [], str(error)
    requests = []
    for index in range(payloads.total):
        try:
            requests.append(payloads.get(index))
        except ValueError as error:
            requests.append({"index": index, "error": str(error)})
    return run, requests, ""


def _assistant(translation, project_id, run_id):
    """An Assistant-led or Manual run's view, which holds each request's
    state and message, and each request as it was sent with its result and
    the provider's saved responses."""
    from .files import digest, read_json
    from .results import Results
    from .service import request_view

    run = translation.run(project_id, run_id)
    job, plan = translation.jobs.store.load(run_id, project_id)
    if plan["kind"] != "translation":
        return run, [], "This run sends no translation requests."
    folder = translation.jobs.store.folder(run_id) / "responses"
    results = Results(plan["source"])
    requests = []
    for index, request in enumerate(plan["requests"]):
        value = request_view(job, plan, index, results)
        value["state"] = job["states"].get(request["id"], {})
        responses = {}
        for kind, suffix in (("response", ""), ("clarified", "-clarified")):
            path = folder / (digest(request["id"]) + suffix + ".json")
            if path.is_file():
                try:
                    responses[kind] = read_json(path)
                except ValueError as error:
                    responses[kind] = {"error": str(error)}
        value["responses"] = responses
        requests.append(value)
    return run, requests, ""
