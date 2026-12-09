"""Bind reported QA to the exact runtime files a local patch will contain."""

from .files import (
    evidence,
    project_path,
    read_json,
    verify_evidence,
    write_project_json,
)
from .project import WORK

RELATIVE = WORK + "/runtime-evidence.json"


def record(source, manifest_path, runtime_paths):
    paths = list(dict.fromkeys([manifest_path, *runtime_paths]))
    hashes = evidence(source, paths)
    stats = {}
    for relative in paths:
        stat = project_path(source, relative).stat()
        stats[relative] = [stat.st_size, stat.st_mtime_ns]
    value = {"version": 1, "files": hashes, "stats": stats}
    write_project_json(source, RELATIVE, value)
    return RELATIVE


def require_patch(source, manifest_path):
    """Refuses a patch whose runtime manifest QA did not record, or whose
    recorded files changed since."""
    if manifest_path not in verify(source, full=True)["files"]:
        raise ValueError(
            "Record QA for the patch's runtime manifest before packaging with Assistant-led."
        )


def verify(source, *, full=False):
    """The runtime QA evidence `record` saved, while every file it binds is
    as QA saw it; else a refusal that says why and that a progress report
    with QA complete records it again (service.progress), which Progress and
    the helper show as it is."""
    path = project_path(source, RELATIVE, exists=False)
    if not path.exists():
        raise ValueError(
            "No runtime QA evidence is recorded. Report progress with QA "
            "complete through the project helper to bind QA to the patch's "
            "runtime files."
        )
    try:
        value = read_json(path)
    except OSError as error:
        raise ValueError(
            f"DazedTL can't read {path}: {error.strerror or error}. Report "
            "progress with QA complete again to record it."
        ) from error
    if not isinstance(value, dict) or value.get("version") != 1:
        raise ValueError(
            "The saved runtime QA evidence needs a compatible app version. "
            "Report progress with QA complete again to record it."
        )
    try:
        if full:
            verify_evidence(source, value["files"])
        else:
            for relative, expected in value["stats"].items():
                stat = project_path(source, relative).stat()
                if [stat.st_size, stat.st_mtime_ns] != expected:
                    raise ValueError(relative)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
        raise ValueError(
            "Runtime files changed after QA. Review the affected checks, then "
            "report progress with QA complete again to record them."
        ) from error
    return value
