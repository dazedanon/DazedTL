"""Incremental disk index. Responses never materialize the entire image library."""

import hashlib
import json
import sqlite3
import threading
import warnings
from collections import OrderedDict
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from typing import cast

from dazedtl import freshness
from dazedtl.translation.files import project_path

from . import families


def sha_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def signature(path):
    """The file's stat signature, as a list as saved rows hold it."""
    return list(freshness.signature(path.stat()))


@contextmanager
def _verified(value):
    """The PNG image of bytes that passed verification."""
    from PIL import Image

    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(BytesIO(value)) as checked:
            checked.verify()
        with Image.open(BytesIO(value)) as image:
            yield image


def png_metadata(value):
    with _verified(value) as image:
        return describe_png(image)


def png_signature(value):
    """Metadata and family tile signature of verified PNG bytes, from one
    decode; the signature is None for a mode it can't read."""
    with _verified(value) as image:
        metadata = describe_png(image)
        try:
            return metadata, families.signature(image)
        except OSError, ValueError:
            return metadata, None


def png_preview(value, size):
    """Metadata, bytes and media type of a preview, from one decode.

    Without a size the preview is the PNG itself. A scaled copy is WebP,
    about as small at the screen's pixel density as a PNG at half of it.
    A preview only shows the image; indexing and application verify it with
    png_metadata, so a preview skips that separate pass.
    """
    from PIL import Image

    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(BytesIO(value)) as image:
            image.load()
            metadata = describe_png(image)
            if not size:
                return metadata, value, "image/png"
            image.thumbnail((size, size))
            stream = BytesIO()
            image.convert("RGBA").save(stream, format="WEBP", quality=90, method=2)
            return metadata, stream.getvalue(), "image/webp"


def describe_png(image):
    if image.format != "PNG":
        raise ValueError("Expected a PNG image.")
    alpha = (
        (image if image.mode == "RGBA" else image.convert("RGBA")).getchannel("A")
        if "A" in image.getbands() or "transparency" in image.info
        else None
    )
    # A single channel's extrema are its (minimum, maximum) values.
    alpha_range = (
        list(cast(tuple[int, int], alpha.getextrema()))
        if alpha is not None
        else [255, 255]
    )
    result = {
        "width": image.width,
        "height": image.height,
        "mode": image.mode,
        "transparency": alpha_range[0] < 255,
        "alphaRange": alpha_range,
        "alphaChannel": "A" in image.getbands() or "transparency" in image.info,
        "frames": getattr(image, "n_frames", 1),
    }
    if result["frames"] != 1:
        raise ValueError(
            "Animated PNGs require a separate workflow and cannot be patched here."
        )
    return result


def image_folder(state):
    """The game-relative folder the Image Manager reads, from its saved
    state: the loose image folder the user or an assistant chose, or the
    whole inventory when none is chosen, as for RPG Maker MV/MZ's img
    folder."""
    folder = (state.get("profile") or {}).get("imageRoot", "").rstrip("/")
    return "" if folder == "." else folder


# Images an investigation of the remaining images asks about: not examined
# yet, and neither in the game nor excluded, which settles them.
REMAINING = "examined=0 AND state!='applied' AND classification!='excluded'"
# The images among the ids a JSON list holds, such as those with revision notes.
LISTED = "id IN (SELECT value FROM json_each(?))"


def holds(folder, identity):
    """Whether an image, or a list folder, is in the folder the Image Manager
    reads, as Index.within() reads it; every image is when it has none."""
    folder = folder.rstrip("/")
    return not folder or identity == folder or identity.startswith(folder + "/")


class Index:
    def __init__(self, path, folder=""):
        self.path = path
        # The game-relative image folder the Image Manager reads; images
        # outside it, indexed while it read another, keep their rows, so
        # their findings and applied records return with the folder, but
        # leave the list, its counts and its folders.
        self.folder = folder
        self._prepare()

    def within(self):
        """The SQL condition that keeps the images under the folder."""
        if not self.folder:
            return "1", ()
        return "instr(id,?)=1", (self.folder.rstrip("/") + "/",)

    def holds(self, identity):
        """Whether an image, or a list folder, is in the folder."""
        return holds(self.folder, identity)

    def _prepare(self):
        """Create the parent folder, the sqlite file and the assets schema.
        Idempotent, so the connection path can call it to recover when the
        inventory file or its folder is deleted while the app runs."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS assets (id TEXT PRIMARY KEY, folder TEXT, name TEXT, "
                    "classification TEXT, state TEXT, selected INTEGER DEFAULT 0, examined INTEGER DEFAULT 0, generation TEXT, data TEXT)"
                )
                db.execute("CREATE INDEX IF NOT EXISTS image_folder ON assets(folder)")
                db.execute(
                    "CREATE INDEX IF NOT EXISTS image_state ON assets(state,classification)"
                )
                # Tile signatures of the untranslated originals, by size, for
                # families; the first table held an older signature.
                db.execute("DROP TABLE IF EXISTS tiles")
                db.execute(
                    "CREATE TABLE IF NOT EXISTS family_tiles (id TEXT PRIMARY KEY,"
                    " width INTEGER, height INTEGER, mode TEXT, data BLOB)"
                )
                db.execute(
                    "CREATE INDEX IF NOT EXISTS family_size ON family_tiles(width,height,mode)"
                )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS family_groups (id TEXT PRIMARY KEY, data TEXT)"
                )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)"
                )
        finally:
            db.close()

    @contextmanager
    def connection(self):
        # The inventory can disappear under us when the user deletes the game's
        # work folder outside the app, or restores the whole game folder from a
        # backup. Rebuild an empty one so the Image Manager stays open and the
        # next scan refills it, instead of failing the whole workspace snapshot.
        if not self.path.exists():
            self._prepare()
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def get(self, identity, db=None):
        if db is not None:
            result = db.execute(
                "SELECT data FROM assets WHERE id=?", (identity,)
            ).fetchone()
            return json.loads(result[0]) if result else None
        with self.connection() as connection:
            return self.get(identity, connection)

    @staticmethod
    def put(db, row, generation=""):
        # inspect_row hands over a new tile signature with the row; it is kept
        # in its own table so rows stay small, and families group again only
        # after a signature changed.
        if "familyTiles" in row:
            row = dict(row)
            original = row["original"]
            db.execute(
                "INSERT INTO family_tiles(id,width,height,mode,data) VALUES(?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET width=excluded.width,height=excluded.height,"
                "mode=excluded.mode,data=excluded.data",
                (
                    row["id"],
                    original["width"],
                    original["height"],
                    original["mode"],
                    row.pop("familyTiles"),
                ),
            )
            Index._regroup(db)
        elif (
            not row.get("original")
            and db.execute("DELETE FROM family_tiles WHERE id=?", (row["id"],)).rowcount
        ):
            Index._regroup(db)
        db.execute(
            "INSERT INTO assets(id,folder,name,classification,state,examined,generation,data) VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET folder=excluded.folder,name=excluded.name,"
            "classification=excluded.classification,state=excluded.state,examined=excluded.examined,generation=excluded.generation,data=excluded.data",
            (
                row["id"],
                row["folder"],
                row["filename"],
                row["classification"],
                row["state"],
                int(bool((row.get("finding") or {}).get("examined"))),
                generation,
                json.dumps(row, ensure_ascii=False, separators=(",", ":")),
            ),
        )

    def where(self, query="", folder="", filter="all", selected_only=False, noted=None):
        """The SQL that picks the images a view shows; `noted` are the ids of
        the images with revision notes, which the "noted" view lists and so
        requires."""
        within, parameters = self.within()
        parts, parameters = [within], list(parameters)
        if query:
            parts.append("instr(lower(id),?)>0")
            parameters.append(query.casefold())
        if folder:
            parts.append("(folder=? OR instr(folder,?)=1)")
            parameters.extend((folder.rstrip("/"), folder.rstrip("/") + "/"))
        # The list's own view and Unsure leave images already in the game to
        # Applied.
        if filter == "not_applied":
            parts.append("state!='applied'")
        elif filter == "remaining":
            parts.append(REMAINING)
        elif filter == "noted":
            if noted is None:
                raise ValueError("The Notes view needs the saved revision notes.")
            parts.append(LISTED)
            parameters.append(json.dumps(list(noted)))
        elif filter and filter != "all":
            parts.append("(classification=? OR state=?)")
            parameters.extend((filter, filter))
            # As Unsure, Background lettering leaves those in the game to
            # Applied.
            if filter in {"uncertain", "background_lettering"}:
                parts.append("state!='applied'")
        if selected_only:
            parts.append("selected=1")
        return " WHERE " + " AND ".join(parts), parameters

    def rows(self, **filters):
        where, parameters = self.where(**filters)
        with self.connection() as db:
            for record in db.execute(
                "SELECT data FROM assets" + where + " ORDER BY id COLLATE NOCASE",
                parameters,
            ):
                yield json.loads(record[0])

    def selected(self, identities):
        """Ticks exactly `identities`. A ticked image is one to translate, so
        ticking one the user chose not to translate takes that choice back;
        returns whether any was."""
        with self.connection() as db:
            db.execute("UPDATE assets SET selected=0 WHERE selected=1")
            db.executemany(
                "UPDATE assets SET selected=1 WHERE id=?",
                ((value,) for value in identities),
            )
            restored = False
            for (data,) in db.execute(
                "SELECT data FROM assets WHERE selected=1 AND classification='excluded'"
            ).fetchall():
                row = json.loads(data)
                if row.get("declined"):
                    row["classification"] = row.pop("declined")["classification"]
                    self._rewrite(db, row)
                    restored = True
            return restored

    def decline(self, identities):
        """Marks the images the user chose not to translate: Excluded, which
        later investigations of all, remaining or folders' images leave out,
        until the user ticks one again (`selected`)."""
        with self.connection() as db:
            for identity in identities:
                row = self.get(identity, db)
                if row and not row.get("declined"):
                    row["declined"] = {"classification": row["classification"]}
                    row["classification"] = "excluded"
                    self._rewrite(db, row)

    @staticmethod
    def _rewrite(db, row):
        """Saves a row's own fields, leaving its scan generation as it is."""
        db.execute(
            "UPDATE assets SET classification=?, data=? WHERE id=?",
            (
                row["classification"],
                json.dumps(row, ensure_ascii=False, separators=(",", ":")),
                row["id"],
            ),
        )

    def list(self, offset=0, limit=100, **filters):
        where, parameters = self.where(**filters)
        with self.connection() as db:
            total = db.execute(
                "SELECT count(*) FROM assets" + where, parameters
            ).fetchone()[0]
            # Ticked images already in the game have left the list's view, so
            # no view counts them as images in the list it hides.
            selected_where = where + " AND selected=1 AND state!='applied'"
            selected = db.execute(
                "SELECT count(*) FROM assets" + selected_where, parameters
            ).fetchone()[0]
            rows = db.execute(
                "SELECT data FROM assets"
                + where
                + " ORDER BY id COLLATE NOCASE LIMIT ? OFFSET ?",
                (*parameters, limit, offset),
            )
            result = {
                "items": [json.loads(row[0]) for row in rows],
                "total": total,
                "selectedMatched": selected,
                "offset": offset,
                "limit": limit,
            }
            # The first page counts each view within the same folder and
            # search, so the view switch shows what each view would list.
            if offset == 0:
                scope, values = self.where(
                    query=filters.get("query", ""), folder=filters.get("folder", "")
                )
                views = db.execute(
                    "SELECT count(*), total(selected=1 AND state!='applied'),"
                    " total(classification='uncertain' AND state!='applied'),"
                    " total(classification='background_lettering' AND state!='applied'),"
                    " total(classification='ready' OR state='ready'),"
                    " total(classification='applied' OR state='applied'),"
                    f" total({LISTED})"
                    " FROM assets" + scope,
                    (json.dumps(list(filters.get("noted") or ())), *values),
                ).fetchone()
                result["views"] = dict(
                    zip(
                        (
                            "all",
                            "list",
                            "uncertain",
                            "backgroundLettering",
                            "ready",
                            "applied",
                            "noted",
                        ),
                        (int(count) for count in views),
                    )
                )
            return result

    def counts(self, noted=()):
        """What the Image Manager counts; `noted` are the ids of the images
        with revision notes, of which it counts those the list holds."""
        within, values = self.within()
        with self.connection() as db:
            classifications = dict(
                db.execute(
                    "SELECT classification,count(*) FROM assets WHERE "
                    + within
                    + " GROUP BY classification",
                    values,
                )
            )
            states = dict(
                db.execute(
                    "SELECT state,count(*) FROM assets WHERE "
                    + within
                    + " GROUP BY state",
                    values,
                )
            )
            selected = dict(
                db.execute(
                    "SELECT state,count(*) FROM assets WHERE "
                    + within
                    + " AND selected=1 GROUP BY state",
                    values,
                )
            )
            indexed = sum(classifications.values())
            examined = db.execute(
                "SELECT count(*) FROM assets WHERE " + within + " AND examined=1",
                values,
            ).fetchone()[0]

            # An image in the game is no longer unsure, or background lettering
            # left out.
            def outside_game(classification):
                return db.execute(
                    "SELECT count(*) FROM assets WHERE "
                    + within
                    + " AND classification=? AND state!='applied'",
                    (*values, classification),
                ).fetchone()[0]

            remaining = db.execute(
                "SELECT count(*) FROM assets WHERE " + within + " AND " + REMAINING,
                values,
            ).fetchone()[0]
            noted = db.execute(
                "SELECT count(*) FROM assets WHERE " + within + " AND " + LISTED,
                (*values, json.dumps(list(noted))),
            ).fetchone()[0]
            return {
                "indexed": indexed,
                "examined": examined,
                "recommended": classifications.get("recommended", 0),
                "uncertain": outside_game("uncertain"),
                "backgroundLettering": outside_game("background_lettering"),
                "notExamined": remaining,
                "ready": states.get("ready", 0),
                "needsReview": states.get("needs_review", 0),
                "blocked": states.get("blocked", 0),
                "applied": states.get("applied", 0),
                "selected": sum(selected.values()),
                "selectedReady": selected.get("ready", 0),
                "selectedBlocked": selected.get("blocked", 0),
                "selectedNotPrepared": selected.get("not_prepared", 0),
                "selectedApplied": selected.get("applied", 0),
                "selectedSkipped": selected.get("skipped", 0),
                "selectedNeedsReview": selected.get("needs_review", 0),
                "selectedEditable": sum(selected.values())
                - selected.get("not_prepared", 0),
                "noted": noted,
                "missing": db.execute(
                    "SELECT count(*) FROM assets WHERE "
                    + within
                    + " AND instr(data,?)>0",
                    (*values, '"runtime":""'),
                ).fetchone()[0],
            }

    @staticmethod
    def _regroup(db):
        db.execute(
            "INSERT INTO meta(key,value) VALUES('familiesStale','1') "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
        )

    def families(self, db=None):
        """Variant families among the indexed originals in the folder, one
        size at a time."""
        if db is None:
            with self.connection() as connection:
                return self.families(connection)
        within, values = self.within()
        found = []
        for width, height, mode, count in db.execute(
            "SELECT width, height, mode, count(*) FROM family_tiles WHERE "
            + within
            + " GROUP BY width, height, mode HAVING count(*) > 1",
            values,
        ).fetchall():
            found += families.group_size(
                width,
                height,
                db.execute(
                    "SELECT id, data FROM family_tiles WHERE "
                    + within
                    + " AND width=? AND height=? AND mode IS ?",
                    (*values, width, height, mode),
                ),
                count,
            )
        return found

    def refresh_families(self):
        """Record each family in the folder once and on each member the
        family it belongs to, after a scan or a change of folder. Nothing is
        grouped again until a signature or the folder changes; images outside
        the folder belong to no family until it returns to theirs."""
        with self.connection() as db:
            grouped = dict(
                db.execute(
                    "SELECT key, value FROM meta"
                    " WHERE key IN ('familiesStale', 'familiesFolder')"
                )
            )
            if (
                grouped.get("familiesStale") == "0"
                and grouped.get("familiesFolder", "") == self.folder
            ):
                return [
                    json.loads(data)
                    for (data,) in db.execute("SELECT data FROM family_groups")
                ]
            found = self.families(db)
            db.execute("DELETE FROM family_groups")
            db.executemany(
                "INSERT INTO family_groups(id,data) VALUES(?,?)",
                (
                    (family["id"], json.dumps(family, ensure_ascii=False))
                    for family in found
                ),
            )
            # A member keeps only the family's ID, size and region, so rows stay
            # small however large the family.
            membership = {
                member: {
                    "id": family["id"],
                    "size": len(family["members"]),
                    "region": family["region"],
                }
                for family in found
                for member in family["members"]
            }
            # Rows are read in pages, so only a page of them is in memory.
            last = 0
            while page := db.execute(
                "SELECT rowid, id, data FROM assets WHERE rowid>? ORDER BY rowid LIMIT 512",
                (last,),
            ).fetchall():
                last = page[-1][0]
                changes = []
                for _rowid, identity, data in page:
                    row = json.loads(data)
                    if row.get("family") != membership.get(identity):
                        if identity in membership:
                            row["family"] = membership[identity]
                        else:
                            row.pop("family", None)
                        changes.append(
                            (
                                json.dumps(
                                    row, ensure_ascii=False, separators=(",", ":")
                                ),
                                identity,
                            )
                        )
                db.executemany("UPDATE assets SET data=? WHERE id=?", changes)
            db.executemany(
                "INSERT INTO meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (("familiesStale", "0"), ("familiesFolder", self.folder)),
            )
            return found

    def family(self, identity, db=None):
        """The family of an image, with where each member's original is and
        how far it is translated, or None."""
        if db is None:
            with self.connection() as connection:
                return self.family(identity, connection)
        summary = (self.get(identity, db) or {}).get("family")
        stored = (
            summary
            and db.execute(
                "SELECT data FROM family_groups WHERE id=?", (summary["id"],)
            ).fetchone()
        )
        if not stored:
            return None
        family = json.loads(stored[0])
        members = []
        for member in family["members"]:
            row = self.get(member, db) or {}
            members.append(
                {
                    "id": member,
                    "original": (row.get("original") or {}).get("path", ""),
                    "translated": families.translated(row),
                }
            )
        return {**family, "members": members}

    def folders(self):
        within, values = self.within()
        with self.connection() as db:
            return [
                {"path": path, "count": count}
                for path, count in db.execute(
                    "SELECT folder,count(*) FROM assets WHERE "
                    + within
                    + " GROUP BY folder ORDER BY folder COLLATE NOCASE",
                    values,
                )
            ]


class PreviewCache:
    """Recent previews as (metadata, bytes, media type, source hash), shared
    by threads."""

    def __init__(self, budget=24_000_000):
        self.values = OrderedDict()
        self.bytes, self.budget = 0, budget
        self.lock = threading.Lock()

    def get(self, key):
        with self.lock:
            value = self.values.get(key)
            if value is not None:
                self.values.move_to_end(key)
            return value

    def put(self, key, value):
        size = len(value[1])
        if size > self.budget:
            return
        with self.lock:
            old = self.values.pop(key, None)
            self.bytes += size - (len(old[1]) if old else 0)
            self.values[key] = value
            while self.bytes > self.budget:
                self.bytes -= len(self.values.popitem(last=False)[1][1])


def _observe(row, original, png_hash, metadata, tiles):
    """Record where a row's untranslated original is, and hand its tile
    signature to Index.put."""
    relative, _encrypted, stamp = original
    if tiles is None:
        row.pop("original", None)
        return
    row["familyTiles"] = tiles
    row["original"] = {
        "path": relative,
        "signature": stamp,
        "tiles": families.VERSION,
        "pngHash": png_hash,
        **{key: metadata[key] for key in ("width", "height", "mode")},
    }


def inspect_row(root, adapter, row, old, key):
    """Hash and inspect changed bytes only; cache is tied to file stat signatures."""
    row = {**(old or {}), **row}
    row.update(
        filename=Path(row["id"]).name,
        folder=Path(row["id"]).parent.as_posix(),
        classification=row.get("classification", "not_examined"),
        sourceIssue="",
    )
    runtime_changed = False
    # Hashes of game files whose pixels the game now holds in other bytes:
    # what was found or reviewed on them still holds.
    moved = {}
    # Families compare untranslated originals, so a member already translated
    # in the game still matches its siblings. An original is decoded for its
    # tile signature only when its file changed, and one that is the runtime
    # file shares that file's stat, hash and decode.
    try:
        original = families.original_file(root, row)
    except ValueError:
        original = None
    known = row.get("original") or {}

    def stale(relative, stamp):
        return (known.get("path"), known.get("signature"), known.get("tiles")) != (
            relative,
            stamp,
            families.VERSION,
        )

    # An image in another format than PNG is read into PNG bytes again, with
    # its original, when what reads it changed, since its saved hashes are of
    # those bytes.
    decoder = adapter.decoder() if hasattr(adapter, "decoder") else ""
    redecode = row.get("sourceDecoder", "") not in {"", decoder}
    pending = None
    if original and original[0] != row.get("runtime"):
        try:
            stamp = signature(project_path(root, original[0]))
            if stale(original[0], stamp) or redecode:
                pending = (*original, stamp)
        except OSError, ValueError:
            original = None
    try:
        if not row.get("runtime"):
            raise ValueError(
                "The runtime source is missing. Locate it before editing or applying this copy."
            )
        runtime = project_path(root, row["runtime"])
        current_signature = signature(runtime)
        if (
            original
            and original[0] == row["runtime"]
            and (stale(original[0], current_signature) or redecode)
        ):
            pending = (*original, current_signature)
        if row.get("encrypted") and key is None:
            raise ValueError(
                "The encryption key is unavailable. Restore System.json before preparing this asset."
            )
        if (
            current_signature != row.get("sourceSignature")
            or row.get("encrypted")
            or redecode
        ):
            source_hash = sha_file(runtime)
            try:
                raw = adapter.source_bytes(root, row, key)
                png_hash = hashlib.sha256(raw).hexdigest()
                if pending and pending[0] == row["runtime"]:
                    metadata, tiles = png_signature(raw)
                    _observe(row, pending, png_hash, metadata, tiles)
                    pending = None
                else:
                    metadata = png_metadata(raw)
            except OSError, ValueError:
                if not _earlier_output(row, source_hash, key):
                    raise
                # An image DazedTL applied under the game's earlier key, which
                # the current one no longer reads; Apply writes it again.
                png_hash, metadata = "", {}
            row.update(metadata)
            runtime_changed = bool(
                row.get("sourceHash") and row["sourceHash"] != source_hash
            )
            if runtime_changed and png_hash and png_hash == row.get("sourcePngHash"):
                # The same pixels in other bytes, as when the game's images
                # are encrypted with another key.
                moved[row["sourceHash"]] = source_hash
            row.update(
                sourceHash=source_hash,
                sourcePngHash=png_hash,
                sourceSignature=current_signature,
                # A PNG's copy is its own bytes, and an encrypted image is
                # read again each time.
                sourceDecoder=decoder
                if png_hash != source_hash and not row.get("encrypted")
                else "",
            )
    except (OSError, ValueError, KeyError) as exc:
        row["sourceIssue"] = str(exc)
        row["sourceHash"] = ""
        if original and original[0] == row.get("runtime"):
            original = pending = None
    if pending:
        try:
            raw = adapter.source_bytes(
                root, {"runtime": pending[0], "encrypted": pending[1]}, key
            )
            _observe(row, pending, hashlib.sha256(raw).hexdigest(), *png_signature(raw))
        except OSError, ValueError, KeyError:
            original = None
    if original is None:
        row.pop("original", None)
    path = project_path(root, row["editable"], exists=False)
    row["editablePath"] = row["editable"]
    row["editable"] = row["editablePath"]
    row["hasEditable"] = path.is_file()
    row["candidateIssue"] = ""
    previous_candidate = row.get("candidateHash", "")
    try:
        if path.exists():
            current_signature = signature(path)
            if current_signature != row.get("candidateSignature"):
                if current_signature[2] > 128_000_000:
                    raise ValueError(
                        "Editable image exceeds the supported 128 MB size limit."
                    )
                raw = path.read_bytes()
                row["candidateHash"] = hashlib.sha256(raw).hexdigest()
                row["candidateMetadata"] = png_metadata(raw)
                row["candidateSignature"] = current_signature
        else:
            row.update(
                candidateHash="", candidateSignature=None, candidateMetadata=None
            )
    except (OSError, ValueError) as exc:
        row["candidateHash"] = ""
        row["candidateIssue"] = str(exc)
    if not row["sourceIssue"]:
        moved.update(_rekey(root, adapter, row, key))
    for name in ("finding", "aiReview", "userReview", "proof"):
        if (record := row.get(name)) and record.get("sourceHash") in moved:
            row[name] = {**record, "sourceHash": moved[record["sourceHash"]]}
    if runtime_changed:
        applied = row.get("applied") or {}
        finding = row.get("finding") or {}
        # An image applied in another format than PNG holds its candidate's
        # pixels, not its bytes, so the file it was applied as tells too.
        if (
            row.get("sourcePngHash") != applied.get("candidateHash")
            and row.get("sourceHash") != applied.get("runtimeHash")
            and finding.get("sourceHash") != row.get("sourceHash")
        ):
            row.pop("finding", None)
            # The user's choice not to translate an image outlasts its source.
            if row.get("declined"):
                row["declined"]["classification"] = "not_examined"
            else:
                row["classification"] = "not_examined"
            row["staleReason"] = (
                "The source changed since discovery. Investigate this image again."
            )
    for name in ("aiReview", "userReview"):
        # A review holds for the source and edit it was made on.
        if (runtime_changed or row.get("candidateHash") != previous_candidate) and (
            row.get("candidateHash") != previous_candidate
            or (row.get(name) or {}).get("sourceHash") != row.get("sourceHash")
        ):
            row.pop(name, None)
    return row


def rekeyed(row):
    """The edit a new encryption key took out of the game, ready to apply
    again on the approval that applied it (`_rekey`), or, once applied again,
    the one that application replaced, whose file the game holds again when
    that apply is undone (ImageService `_apply`)."""
    return row.get("rekeyed") or (row.get("applied") or {}).get("replaced") or {}


def _earlier_output(row, source_hash, key):
    """Whether the game file hashing to `source_hash`, which the game's key
    `key` does not read, is an image DazedTL applied under an earlier key."""
    applied = row.get("applied") or {}
    return bool(
        row.get("encrypted")
        and key is not None
        and source_hash in {applied.get("runtimeHash"), rekeyed(row).get("earlier")}
    )


def _rekey(root, adapter, row, key):
    """Takes a prepared encrypted image over to the game's current key once
    the game shows the key changed: it holds the image's original pixels in
    other bytes, or an image DazedTL applied that the key no longer reads.

    An encrypted file is the same bytes for the same pixels and key, so the
    original's game file is the frozen original encrypted with the new key,
    which Restore writes when no record holds it. The application left the
    game with the old key; `rekeyed` keeps the approval that applied it, so
    the same edit is ready to apply again (`ImageService._status`), and the
    file it left, which Apply may replace. Returns the old hashes of the
    original's file mapped to the new one."""
    applied = row.get("applied") or {}
    source = row.get("sourceHash")
    reencoded = row.get("sourcePngHash") == row.get(
        "originalPngHash"
    ) and source != row.get("runtimeBackupHash")
    unreadable = bool(applied) and (
        source == applied.get("runtimeHash")
        and row.get("sourcePngHash") != applied.get("candidateHash")
    )
    if not (
        row.get("encrypted")
        and key is not None
        and row.get("frozen")
        and row.get("runtimeBackupHash")
        and (reencoded or unreadable)
    ):
        return {}
    try:
        frozen = project_path(root, row["frozen"]).read_bytes()
    except OSError, ValueError:
        frozen = None
    if frozen is None or hashlib.sha256(frozen).hexdigest() != row.get(
        "originalPngHash"
    ):
        # A missing or changed original is reported where originals are checked.
        return {}
    original = hashlib.sha256(adapter.encode(root, row, frozen, key)).hexdigest()
    moved = {
        row[name]: original
        for name in ("runtimeBackupHash", "originalRuntimeHash")
        if row.get(name)
    }
    row.update(originalRuntimeHash=original, runtimeBackupHash=original)
    # A copy kept before restores read Git holds the old key's bytes.
    row.pop("runtimeBackup", None)
    row.pop("restored", None)
    if applied:
        row.pop("applied")
        row["rekeyed"] = {
            "candidateHash": applied.get("candidateHash", ""),
            "review": applied.get("review", ""),
            "earlier": applied.get("runtimeHash", ""),
        }
    return moved
