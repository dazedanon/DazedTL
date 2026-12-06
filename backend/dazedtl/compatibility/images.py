"""Preserved image operations, without importing a GUI or provider modules."""

import hashlib
import os
from contextlib import nullcontext
from dataclasses import asdict
from pathlib import Path

from dazedtl import system
from dazedtl.languages import read_source
from dazedtl.storage import write_bytes
from dazedtl.translation.files import project_path, read_json


class ImageCompatibility:
    def __init__(self, backend):
        self.backend = backend

    def context(self):
        return (
            self.backend.context()
            if hasattr(self.backend, "context")
            else nullcontext()
        )

    def profile(self, root, engine, image_root="", decoded=False):
        """The image profile Images reads the game by. `decoded` marks a
        folder an assistant decoded from the game's archives, whose applied
        images ship only inside the archive it packs again."""
        from util.image_manager import (
            detect_image_engine,
            get_image_profile,
            normalize_generic_image_root,
        )

        reason = ""
        if engine == "MVMZ":
            identity, image_root = "rpgmaker_mvmz", ""
        else:
            identity = "generic"
            if not image_root:
                found = detect_image_engine(root)
                image_root = str(found.suggested_image_root or "")
            if image_root:
                # A chosen folder that is gone, such as an assistant's
                # decoded images it cleaned up, leaves Images unsupported
                # rather than unreadable.
                try:
                    image_root = (
                        normalize_generic_image_root(root, image_root)
                        .relative_to(root)
                        .as_posix()
                    )
                except (OSError, ValueError) as exc:
                    reason = str(exc)
            else:
                reason = "Choose a folder containing loose images."
        value = get_image_profile(identity)
        return {
            "id": identity,
            "label": value.label,
            "imageRoot": image_root,
            "decoded": bool(decoded and image_root not in {"", "."} and not reason),
            "context": value.translation_skill_context,
            "supported": not reason,
            "reason": reason,
        }

    @staticmethod
    def _walk(root, stopped):
        if not root.is_dir() or root.is_symlink():
            return
        for directory, folders, names in os.walk(root, followlinks=False):
            if stopped():
                return
            folders[:] = sorted(
                name
                for name in folders
                if name not in {".git", ".dazedtl", "__pycache__"}
                and not (Path(directory) / name).is_symlink()
            )
            for name in sorted(names):
                if stopped():
                    return
                path = Path(directory) / name
                if not path.is_symlink() and path.is_file():
                    yield path

    def inventory(self, root, profile, stopped=lambda: False):
        """Stream metadata instead of constructing the Qt manager's complete asset list."""
        from util.image_formats import LOOSE_IMAGE_EXTENSIONS, png_name, runtime_name
        from util.rpgmaker_images import resolve_content_root

        mvmz = profile["id"] == "rpgmaker_mvmz"
        base = resolve_content_root(root) if mvmz else root
        image_root = base / "img" if mvmz else root / profile["imageRoot"]
        editable_base = root / ".dazedtl/images" / base.relative_to(root)
        # An MV/MZ image is its PNG, encrypted or not; a loose image in
        # another format is its own file, edited as a PNG copy.
        extensions = {".png", ".png_", ".rpgmvp"} if mvmz else LOOSE_IMAGE_EXTENSIONS
        for path in self._walk(image_root, stopped):
            extension = path.suffix.casefold()
            if extension not in extensions:
                continue
            # A PNG's ID ends in .png, whatever case the file's name has.
            identity = (
                (path.with_suffix(".png") if mvmz or extension == ".png" else path)
                .relative_to(base)
                .as_posix()
            )
            yield {
                "id": identity,
                "path": identity,
                "profile": profile["id"],
                "runtime": path.relative_to(root).as_posix(),
                "destination": path.relative_to(root).as_posix(),
                "editable": (editable_base / png_name(identity))
                .relative_to(root)
                .as_posix(),
                "encrypted": mvmz and extension != ".png",
            }
        workspace_root = editable_base / image_root.relative_to(base)
        for path in self._walk(workspace_root, stopped):
            if path.suffix.casefold() != ".png":
                continue
            identity = path.relative_to(editable_base).as_posix()
            if not mvmz:
                identity = runtime_name(identity)
            # Merging is done by the index; editable-only assets remain visible and blocked.
            yield {
                "id": identity,
                "path": identity,
                "profile": profile["id"],
                "runtime": "",
                "destination": (base / identity).relative_to(root).as_posix(),
                "editable": path.relative_to(root).as_posix(),
                "encrypted": False,
            }

    @staticmethod
    def decoder():
        """What turns a game image in another format into its PNG copy."""
        from util.image_formats import decoder

        return decoder()

    def key(self, root, profile):
        if profile["id"] != "rpgmaker_mvmz":
            return None
        from util.rpgmaker_images import read_encryption_key

        try:
            return read_encryption_key(root)
        except ValueError, OSError, KeyError, TypeError:
            return None

    def source_bytes(self, root, asset, key):
        path = project_path(root, asset["runtime"])
        if path.stat().st_size > 128_000_000:
            raise ValueError("Image exceeds the supported 128 MB size limit.")
        value = path.read_bytes()
        if asset["encrypted"]:
            if key is None:
                raise ValueError(
                    "The encryption key is unavailable. Restore System.json before preparing this asset."
                )
            from util.rpgmaker_images import decrypt_image_bytes

            value = decrypt_image_bytes(value, key)
        from util.image_formats import to_png

        return to_png(value)

    def original_bytes(self, root, row, key, runtime=None):
        """The original Prepare freezes: an older publisher's backup of the
        image, which it only reads, else the runtime file, whose copy and
        bytes `runtime` holds when they were read already."""
        from dazedtl.images import families

        relative, _encrypted = families.original_file(root, row)
        original = project_path(root, relative)
        origin = (
            "Runtime source before image preparation"
            if relative == row["runtime"]
            else "Preserved Qt image backup"
        )
        if runtime and relative == row["runtime"]:
            return (*runtime, origin)
        if original.stat().st_size > 128_000_000:
            raise ValueError(
                "The preserved original exceeds the supported image size limit."
            )
        raw = original.read_bytes()
        plain = raw
        if row["encrypted"]:
            if key is None:
                raise ValueError(
                    "The encryption key is required to verify this preserved original."
                )
            from util.rpgmaker_images import decrypt_image_bytes

            plain = decrypt_image_bytes(raw, key)
        from util.image_formats import to_png

        return to_png(plain), raw, origin

    @staticmethod
    def _asset(root, row):
        from util.image_manager import ImageAsset

        runtime = project_path(root, row["runtime"]) if row.get("runtime") else None
        return ImageAsset(
            row["id"],
            Path(row["id"]),
            project_path(root, row["editable"], exists=False),
            runtime if row["encrypted"] else None,
            runtime if not row["encrypted"] else None,
            row["profile"],
        )

    @staticmethod
    def _manifest(root):
        path = project_path(root, ".dazedtl/image_manager/manifest.json", exists=False)
        if path.exists():
            value = read_json(path)
            if (
                not isinstance(value, dict)
                or value.get("version") != 1
                or not isinstance(value.get("assets"), dict)
            ):
                raise ValueError(
                    "The image baseline manifest is invalid. Preserve it and resolve it before changing images."
                )

    def prepare(self, root, profile, rows, key, progress=lambda _: None, copies=None):
        """Makes the editable copies, taking each from the file `copies`
        names by ID, with the hash of the game's file it was made from, while
        that file still has it."""
        from util.image_manager import make_profile_assets_editable

        self._manifest(root)
        with self.context():
            result = make_profile_assets_editable(
                profile["id"],
                root,
                [self._asset(root, row) for row in rows],
                key,
                progress=progress,
                copies=copies,
            )
        return self._result(root, result)

    def apply(self, root, profile, rows, key, progress=lambda _: None):
        from util.image_manager import (
            prepare_profile_assets_for_patch,
            record_asset_baselines,
        )

        self._manifest(root)
        auxiliary = [
            project_path(root, relative, exists=False)
            for relative in (
                ".gitignore",
                ".gitattributes",
                ".dazedtl/image_manager/manifest.json",
            )
        ]
        previous = {
            path: path.read_bytes() if path.exists() else None for path in auxiliary
        }
        try:
            # Freeze the approved bytes outside editable copies before the preserved
            # publisher reads them. Concurrent assistant writes cannot change this batch.
            stage = project_path(
                root, ".dazedtl/image_manager/guided/stage/placeholder", exists=False
            ).parent
            stage.mkdir(parents=True, exist_ok=True)
            with system.staging_folder(stage, "reviewed-") as temporary:
                frozen = []
                for row in rows:
                    raw = project_path(root, row["editable"]).read_bytes()
                    if hashlib.sha256(raw).hexdigest() != row["candidateHash"]:
                        raise ValueError(
                            "An included candidate changed after review. Nothing was applied."
                        )
                    if (
                        hashlib.sha256(
                            project_path(root, row["runtime"]).read_bytes()
                        ).hexdigest()
                        != row["sourceHash"]
                    ):
                        raise ValueError(
                            "An included runtime source changed after review. Nothing was applied."
                        )
                    staged = temporary / row["id"]
                    write_bytes(staged, raw)
                    frozen.append(
                        self._asset(
                            root,
                            {**row, "editable": staged.relative_to(root).as_posix()},
                        )
                    )
                # Images checked each game file against the image the user
                # reviewed, so the engine's record of what the game held
                # follows it, as after an update that encrypted the game's
                # images with another key.
                record_asset_baselines(root, frozen)
                with self.context():
                    result = prepare_profile_assets_for_patch(
                        profile["id"], root, frozen, key, progress=progress
                    )
            if result.errors:
                self._restore_auxiliary(previous, result.errors)
            elif profile.get("decoded"):
                # Images prepared before Prepare kept decoded originals join
                # the branch only here.
                self.withhold(root, profile["imageRoot"])
            return self._result(root, result)
        except Exception:
            self._restore_auxiliary(previous, [])
            raise

    @staticmethod
    def withhold(root, folder):
        """Keeps the decoded `folder` out of the downloads of the game's
        patch, which carry its images inside the archive packed again."""
        from util.paths import decoded_images_gitattributes_text

        path = project_path(root, ".gitattributes", exists=False)
        existing = (
            path.read_text(encoding="utf-8", errors="surrogateescape")
            if path.is_file()
            else ""
        )
        if (updated := decoded_images_gitattributes_text(existing, folder)) != existing:
            write_bytes(path, updated.encode("utf-8", errors="surrogateescape"))

    @staticmethod
    def _restore_auxiliary(previous, errors):
        for path, value in previous.items():
            try:
                if value is None:
                    system.unlink(path, missing_ok=True)
                else:
                    write_bytes(path, value)
            except OSError:
                errors.append(
                    "Image patch metadata rollback failed; inspect the saved baseline and ignore rules."
                )

    @staticmethod
    def _result(root, result):
        value = asdict(result)
        for key in ("patch_files", "gitignore_files"):
            value[key] = [
                Path(path).relative_to(root).as_posix() for path in value[key]
            ]
        return value

    def skill(self, root, profile):
        """The image skill filled in for a game: the one fill both methods'
        image tasks hand to an assistant. Reads the Skills tab's copy without
        context migration or other game writes."""
        scripts = Path(self.backend.source) / "scripts"
        from util.paths import SKILLS_DIR, runtime_data_file

        path = runtime_data_file(
            SKILLS_DIR / "image_translation.md", self.backend.workspace
        )
        # A Skills tab copy from before {{IMAGE_TOOL_PYTHON}} became a whole
        # command quoted it as a path; the command goes unquoted.
        value = path.read_text(encoding="utf-8").replace(
            '"{{IMAGE_TOOL_PYTHON}}"', "{{IMAGE_TOOL_PYTHON}}"
        )
        folder = root / ".dazedtl/images"
        from desktop.backend.guidance import documents

        glossary = documents(root)["glossary"]["path"]
        replacements = {
            "{{ENGINE_NAME}}": profile["label"],
            "{{ENGINE_CONTEXT}}": profile["context"],
            "{{GAME_ROOT}}": str(root),
            "{{EDITABLE_IMAGES_FOLDER}}": str(folder),
            "{{VOCAB_FILE}}": glossary,
            # DazedTL's own Python as a whole command: an assistant runs the
            # tools with the app's options, which keep compiled Python out of
            # the install.
            "{{IMAGE_TOOL_PYTHON}}": system.shell_command(system.python_command()),
            "{{IMAGE_INPAINT_CLI}}": str(scripts / "image_inpaint.py"),
            "{{IMAGE_VALIDATE_CLI}}": str(scripts / "image_validate.py"),
            "{{IMAGE_RECIPE_CLI}}": str(scripts / "image_recipe.py"),
            "{{IMAGE_FAMILY_CLI}}": str(scripts / "image_family.py"),
            "{{SOURCE_LANGUAGE}}": read_source(root),
        }
        for name, replacement in replacements.items():
            value = value.replace(name, replacement)
        return value

    def census_reference(self):
        return str(
            Path(self.backend.source)
            / "data/skills/game-translation/references/image-translation.md"
        )

    def output_hash(self, root, row, key):
        raw = project_path(root, row["editable"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != row["candidateHash"]:
            raise ValueError(
                "The edited image changed before publication was prepared."
            )
        return hashlib.sha256(self.encode(root, row, raw, key)).hexdigest()

    @staticmethod
    def encode(root, row, png, key):
        """The game's file for an image whose pixels are the PNG `png`. An
        encrypted image's is the same bytes for the same pixels and key."""
        if row["encrypted"]:
            from util.rpgmaker_images import encrypt_image_bytes

            if key is None:
                raise ValueError("The encryption key is required for this image.")
            return encrypt_image_bytes(png, key)
        from util.image_formats import from_png

        return from_png(png, project_path(root, row["runtime"]).read_bytes())

    def restore(self, root, rows, originals=None):
        """Restore the reviewed exact batch, with rollback and baseline
        refresh: `originals` holds each image's original bytes by runtime
        path, and an image prepared before restores read Git has its own
        copy."""
        from util.image_manager import record_asset_baselines

        before, original_bytes = {}, {}
        auxiliary = project_path(
            root, ".dazedtl/image_manager/manifest.json", exists=False
        )
        old_manifest = auxiliary.read_bytes() if auxiliary.exists() else None
        for row in rows:
            target = project_path(root, row["runtime"])
            raw = (
                project_path(root, row["runtimeBackup"]).read_bytes()
                if row.get("runtimeBackup")
                else (originals or {})[row["runtime"]]
            )
            if hashlib.sha256(raw).hexdigest() != row["runtimeBackupHash"]:
                raise ValueError(
                    "An original image backup changed. Nothing was restored."
                )
            current = target.read_bytes()
            if hashlib.sha256(current).hexdigest() != row["sourceHash"]:
                raise ValueError(
                    "A runtime image changed after restore review. Nothing was restored."
                )
            before[target], original_bytes[target] = current, raw
        published = []
        try:
            for row in rows:
                target = project_path(root, row["runtime"])
                write_bytes(target, original_bytes[target])
                published.append(target)
            record_asset_baselines(root, [self._asset(root, row) for row in rows])
        except Exception as exc:  # noqa: BLE001
            errors = ["Restore failed; runtime rollback was attempted: " + str(exc)]
            for path in reversed(published):
                try:
                    write_bytes(path, before[path])
                except OSError:
                    errors.append(
                        "Runtime rollback failed: " + path.relative_to(root).as_posix()
                    )
            self._restore_auxiliary({auxiliary: old_manifest}, errors)
            return {"completed": 0, "errors": errors}
        return {"completed": len(rows), "errors": []}
