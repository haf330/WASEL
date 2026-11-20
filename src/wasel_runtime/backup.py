"""Online SQLite backups, offline verification, and safe restore for WASEL deployments."""

from __future__ import annotations

import errno
import hashlib
import importlib.metadata
import json
import os
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from uuid import uuid4

from wasel_core.memory.database import APPLICATION_ID, SCHEMA_VERSION
from wasel_core.memory.errors import InvalidMemory, MemoryFailure, MemoryUnavailable
from wasel_runtime.geography.settings import load_geo_settings
from wasel_runtime.intake_geography import IntakeGeographySettings
from wasel_runtime.settings import RuntimeSettings
from wasel_runtime.simulator.state import SCHEMA_VERSION as SIMULATOR_SCHEMA_VERSION
from wasel_runtime.simulator.state import SIMULATOR_ID

MANIFEST_FILENAME = "manifest.json"
MANIFEST_VERSION = 1
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
_USAGE_TABLES = {
    "usage_reservations": "budget",
    "pickup_usage": "budget",
    "coordination_usage": "budget",
    "geography_usage": "budget",
    "usage_calls": "attempts",
    "usage_turns": "turns",
}

if os.name == "nt":
    import msvcrt

    def _try_lock_fd(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock_fd(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _try_lock_fd(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock_fd(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


def serve_lock_path(application_database: Path) -> Path:
    """Return the runtime lock-file path paired with `application_database`."""
    resolved = application_database.resolve()
    return resolved.parent / f".{resolved.name}.serve.lock"


@contextmanager
def acquire_serve_lock(application_database: Path) -> Iterator[Path]:
    """Hold a non-blocking exclusive OS lock beside `application_database` while running."""
    lock_path = serve_lock_path(application_database)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"1")
        try:
            _try_lock_fd(fd)
        except OSError as error:
            raise MemoryUnavailable(
                f"service appears to be running (active lock at {lock_path}); "
                "stop all writers before proceeding"
            ) from error
        try:
            yield lock_path
        finally:
            try:
                _unlock_fd(fd)
            except OSError:
                pass
    finally:
        os.close(fd)


def check_serve_stopped(settings: RuntimeSettings) -> None:
    """Verify read-only (without creating directories) that no `serve` lock is currently held."""
    lock_path = serve_lock_path(settings.application_database)
    if not lock_path.exists():
        return
    if lock_path.is_dir() or lock_path.is_symlink():
        raise ValueError(f"unsafe serve lock path: {lock_path}")
    fd = os.open(lock_path, os.O_RDWR)
    try:
        if os.fstat(fd).st_size == 0:
            return
        try:
            _try_lock_fd(fd)
        except OSError as error:
            raise MemoryUnavailable(
                f"service appears to be running (active lock at {lock_path}); "
                "stop all writers before restoring"
            ) from error
        try:
            _unlock_fd(fd)
        except OSError:
            pass
    finally:
        os.close(fd)


def _app_package_version() -> str:
    try:
        return importlib.metadata.version("wasel")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_json(target: Path, payload: dict[str, object]) -> None:
    resolved = target.resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    staging = resolved.with_name(f".{resolved.name}.{uuid4().hex}.tmp")
    text = json.dumps(payload, indent=2, sort_keys=False) + "\n"
    try:
        staging.write_text(text, encoding="utf-8")
        staging.replace(resolved)
    except BaseException:
        staging.unlink(missing_ok=True)
        raise


def _inspect_sqlite_file(
    path: Path, role: str, *, check_mode: str = "quick_check", immutable: bool = False
) -> tuple[int, int]:
    """Check SQLite integrity, verify role structure, and return `(app_id, user_version)`."""
    if check_mode not in {"quick_check", "integrity_check"}:
        raise ValueError(f"unsupported SQLite check mode: {check_mode}")
    uri = f"{path.resolve().as_uri()}?mode=ro"
    if immutable:
        uri += "&immutable=1"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=1.0)
    except sqlite3.Error as error:
        raise InvalidMemory(f"cannot open SQLite backup for role '{role}': {error}") from error
    try:
        rows = con.execute(f"PRAGMA {check_mode}").fetchall()
        if rows != [("ok",)]:
            raise InvalidMemory(f"SQLite {check_mode} failed for role '{role}': {rows!r}")
        app_id = int(con.execute("PRAGMA application_id").fetchone()[0])
        user_version = int(con.execute("PRAGMA user_version").fetchone()[0])
        if role == "application":
            if app_id != APPLICATION_ID or user_version < 1:
                raise InvalidMemory(
                    f"invalid application database header "
                    f"(application_id={app_id}, user_version={user_version})"
                )
        elif role == "simulator":
            if app_id != SIMULATOR_ID or user_version < 1:
                raise InvalidMemory(
                    f"invalid simulator database header "
                    f"(application_id={app_id}, user_version={user_version})"
                )
        elif role in _USAGE_TABLES:
            expected_table = _USAGE_TABLES[role]
            found = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (expected_table,)
            ).fetchone()
            if found is None:
                raise InvalidMemory(
                    f"backup for role '{role}' is missing expected table '{expected_table}'"
                )
        return app_id, user_version
    except sqlite3.Error as error:
        raise InvalidMemory(f"SQLite inspection failed for role '{role}': {error}") from error
    finally:
        con.close()


def sqlite_backup(source: Path, target: Path, *, pages: int = 128) -> int:
    """Copy one live SQLite database into `target` without blocking concurrent readers/writers.

    Uses SQLite's online backup API into a temporary staging file, checks integrity with
    `PRAGMA quick_check`, and refuses to overwrite an existing `target`.
    """
    resolved_source = source.resolve()
    if not resolved_source.is_file():
        raise MemoryFailure(f"source database missing: {source}")
    resolved_target = target.resolve()
    if resolved_target.exists():
        raise FileExistsError(f"backup target already exists: {target}")
    resolved_target.parent.mkdir(parents=True, exist_ok=True)
    staging = resolved_target.with_name(f".{resolved_target.name}.{uuid4().hex}.tmp")

    src_con = sqlite3.connect(f"{resolved_source.as_uri()}?mode=ro", uri=True, timeout=5.0)
    dst_con = sqlite3.connect(staging)
    try:
        src_con.backup(dst_con, pages=pages, sleep=0.01)
        row = dst_con.execute("PRAGMA quick_check").fetchone()
        if row is None or row[0] != "ok":
            raise MemoryFailure(f"backup integrity check failed for {source}")
    finally:
        dst_con.close()
        src_con.close()

    if resolved_target.exists():
        staging.unlink(missing_ok=True)
        raise FileExistsError(f"backup target already exists: {target}")
    try:
        staging.replace(resolved_target)
    except BaseException:
        staging.unlink(missing_ok=True)
        raise
    return resolved_target.stat().st_size


def _configured_databases(settings: RuntimeSettings) -> tuple[tuple[str, Path, bool], ...]:
    """Return `(role, source_path, in_usage_dir)` entries for all configured SQLite files."""
    usage_dir = (
        settings.service.usage_directory or (settings.application_database.parent / "usage")
    ).resolve()
    candidates: list[tuple[str, Path, bool]] = [
        ("application", settings.application_database, False),
        ("simulator", settings.simulator_database, False),
        ("usage_reservations", usage_dir / "reservations.sqlite3", True),
        ("usage_calls", usage_dir / "calls.sqlite3", True),
        ("usage_turns", usage_dir / "turns.sqlite3", True),
    ]
    for role, path in (
        ("pickup_usage", settings.service.pickup_model_settings),
        ("coordination_usage", settings.service.coordination_model_settings),
    ):
        if path is not None:
            ledger = load_geo_settings(path).usage_ledger
            candidates.append((role, ledger, ledger.resolve().parent == usage_dir))
    if settings.service.geography_settings is not None:
        intake_geo = IntakeGeographySettings.load(settings.service.geography_settings)
        ledger = load_geo_settings(intake_geo.geography_settings).usage_ledger
        candidates.append(("geography_usage", ledger, ledger.resolve().parent == usage_dir))

    seen_sources: set[Path] = set()
    unique: list[tuple[str, Path, bool]] = []
    for role, path, in_usage in candidates:
        resolved = path.resolve()
        if resolved in seen_sources:
            continue
        seen_sources.add(resolved)
        unique.append((role, resolved, in_usage))
    return tuple(unique)


def _timestamped_subdir(root: Path) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    candidate = root / stamp
    suffix = 1
    while candidate.exists():
        suffix += 1
        candidate = root / f"{stamp}-{suffix}"
    return candidate


def _default_backup_dir(settings: RuntimeSettings) -> Path:
    return _timestamped_subdir(settings.application_database.resolve().parent / "backups")


def _default_recovery_dir(settings: RuntimeSettings) -> Path:
    return _timestamped_subdir(settings.application_database.resolve().parent / "recovery")


def backup_service_databases(
    settings: RuntimeSettings, *, output_dir: Path | None = None
) -> dict[str, object]:
    """Back up all existing configured SQLite files for `settings` and write `manifest.json`."""
    app_db = settings.application_database.resolve()
    if not app_db.is_file():
        raise MemoryFailure(f"application database does not exist: {app_db}")

    destination = (
        output_dir if output_dir is not None else _default_backup_dir(settings)
    ).resolve()
    manifest_path = destination / MANIFEST_FILENAME
    if destination.exists():
        if not destination.is_dir():
            raise FileExistsError(f"backup target exists and is not a directory: {destination}")
        if any(destination.iterdir()):
            raise FileExistsError(
                f"backup target directory already exists and is not empty: {destination}"
            )

    backed_up: list[dict[str, object]] = []
    manifest_entries: list[dict[str, object]] = []
    skipped_missing: list[str] = []
    skipped_missing_roles: list[str] = []
    planned_targets: set[Path] = set()
    app_schema: int | None = None
    app_id_value: int | None = None
    sim_schema: int | None = None
    sim_id_value: int | None = None

    for role, source, in_usage in _configured_databases(settings):
        if not source.is_file():
            skipped_missing.append(str(source))
            skipped_missing_roles.append(role)
            continue
        rel = Path("usage") / source.name if in_usage else Path(source.name)
        target = destination / rel
        if target in planned_targets:
            name = f"{role}-{source.name}"
            rel = Path("usage") / name if in_usage else Path(name)
            target = destination / rel
        planned_targets.add(target)
        size = sqlite_backup(source, target)
        sha256 = _file_sha256(target)
        app_id, user_version = _inspect_sqlite_file(
            target, role, check_mode="quick_check", immutable=True
        )
        if role == "application":
            app_schema = user_version
            app_id_value = app_id
        elif role == "simulator":
            sim_schema = user_version
            sim_id_value = app_id

        rel_posix = rel.as_posix()
        backed_up.append(
            {
                "role": role,
                "source": str(source),
                "backup": str(target),
                "relative_path": rel_posix,
                "bytes": size,
                "sha256": sha256,
            }
        )
        manifest_entries.append(
            {
                "role": role,
                "relative_path": rel_posix,
                "bytes": size,
                "sha256": sha256,
                "application_id": app_id,
                "user_version": user_version,
            }
        )

    if app_schema is None or app_id_value is None:
        raise MemoryFailure("application database missing from completed backup set")

    manifest: dict[str, object] = {
        "manifest_version": MANIFEST_VERSION,
        "created_at": datetime.now(UTC).isoformat(),
        "app_package_version": _app_package_version(),
        "application_schema_version": app_schema,
        "application_id": app_id_value,
        "simulator_schema_version": sim_schema,
        "simulator_id": sim_id_value,
        "online_snapshot_note": (
            "Each SQLite database is internally consistent via sqlite3.Connection.backup(); "
            "across files, online backups may reflect slightly different moments."
        ),
        "databases": manifest_entries,
        "skipped_missing_roles": skipped_missing_roles,
    }
    _atomic_write_json(manifest_path, manifest)

    return {
        "output_dir": str(destination),
        "manifest": str(manifest_path),
        "application_schema_version": app_schema,
        "simulator_schema_version": sim_schema,
        "backed_up": backed_up,
        "skipped_missing": skipped_missing,
    }


def _validate_safe_relative_path(raw_rel: object, backup_root: Path) -> tuple[str, Path]:
    if not isinstance(raw_rel, str) or not raw_rel or "\x00" in raw_rel or "\\" in raw_rel:
        raise ValueError(f"unsafe relative_path in backup manifest: {raw_rel!r}")
    if len(raw_rel) >= 2 and raw_rel[1] == ":":
        raise ValueError(f"unsafe drive path in backup manifest: {raw_rel!r}")
    pure = PurePosixPath(raw_rel)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise ValueError(f"unsafe relative_path in backup manifest: {raw_rel!r}")
    candidate = backup_root
    for part in pure.parts:
        candidate = candidate / part
        if candidate.is_symlink():
            raise ValueError(f"symlinks are not allowed in backup sets: {candidate}")
    resolved = candidate.resolve()
    if not resolved.is_relative_to(backup_root):
        raise ValueError(f"backup path escapes backup directory: {raw_rel!r}")
    return pure.as_posix(), resolved


def _check_no_symlinks_under(directory: Path, root: Path) -> list[str]:
    files: list[str] = []
    for entry in sorted(directory.iterdir()):
        if entry.is_symlink():
            raise ValueError(f"symlinks are not allowed in backup sets: {entry}")
        if entry.is_dir():
            files.extend(_check_no_symlinks_under(entry, root))
        elif entry.is_file():
            files.append(entry.relative_to(root).as_posix())
        else:
            raise ValueError(f"unexpected filesystem entry in backup directory: {entry}")
    return files


def _require_nonneg_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InvalidMemory(f"invalid '{field}' in backup manifest: {value!r}")
    return value


def verify_backup_directory(backup_dir: Path) -> dict[str, object]:
    """Verify a backup directory offline against `manifest.json` and SQLite integrity checks."""
    if not backup_dir.exists() or not backup_dir.is_dir() or backup_dir.is_symlink():
        raise ValueError(f"backup directory does not exist: {backup_dir}")
    backup_root = backup_dir.resolve()
    manifest_path = backup_root / MANIFEST_FILENAME
    if not manifest_path.exists() or not manifest_path.is_file() or manifest_path.is_symlink():
        raise InvalidMemory(f"backup manifest missing: {manifest_path}")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise InvalidMemory(f"unreadable backup manifest: {error}") from error
    if not isinstance(manifest, dict):
        raise InvalidMemory("backup manifest must be a JSON object")

    if manifest.get("manifest_version") != MANIFEST_VERSION:
        raise InvalidMemory(
            f"unsupported backup manifest version: {manifest.get('manifest_version')!r}"
        )
    created_at = manifest.get("created_at")
    app_pkg_version = manifest.get("app_package_version")
    if not isinstance(created_at, str) or not created_at:
        raise InvalidMemory("backup manifest missing created_at")
    if not isinstance(app_pkg_version, str) or not app_pkg_version:
        raise InvalidMemory("backup manifest missing app_package_version")
    app_schema = _require_nonneg_int(
        manifest.get("application_schema_version"), "application_schema_version"
    )
    app_id = _require_nonneg_int(manifest.get("application_id"), "application_id")
    if app_schema < 1 or app_id != APPLICATION_ID:
        raise InvalidMemory("backup manifest has invalid application schema metadata")

    sim_schema = manifest.get("simulator_schema_version")
    sim_id = manifest.get("simulator_id")
    if sim_schema is not None:
        _require_nonneg_int(sim_schema, "simulator_schema_version")
        _require_nonneg_int(sim_id, "simulator_id")

    entries = manifest.get("databases")
    if not isinstance(entries, list) or not entries:
        raise InvalidMemory("backup manifest must contain a non-empty databases list")

    actual_files = set(_check_no_symlinks_under(backup_root, backup_root))
    expected_files = {MANIFEST_FILENAME}
    seen_roles: set[str] = set()
    verified_entries: list[dict[str, object]] = []
    observed_sim_schema: int | None = None

    for item in entries:
        if not isinstance(item, dict):
            raise InvalidMemory("backup database entry must be a JSON object")
        role = item.get("role")
        if not isinstance(role, str) or not role:
            raise InvalidMemory("backup database entry missing role")
        if role in seen_roles:
            raise InvalidMemory(f"duplicate role in backup manifest: {role}")
        seen_roles.add(role)

        rel_posix, file_path = _validate_safe_relative_path(item.get("relative_path"), backup_root)
        if rel_posix in expected_files:
            raise InvalidMemory(f"duplicate relative_path in backup manifest: {rel_posix}")
        expected_files.add(rel_posix)

        if not file_path.is_file():
            raise InvalidMemory(f"missing backup file for role '{role}': {rel_posix}")

        expected_bytes = _require_nonneg_int(item.get("bytes"), f"{role}.bytes")
        actual_bytes = file_path.stat().st_size
        if actual_bytes != expected_bytes:
            raise InvalidMemory(
                f"byte size mismatch for role '{role}': "
                f"expected {expected_bytes}, got {actual_bytes}"
            )

        expected_sha = item.get("sha256")
        if not isinstance(expected_sha, str) or len(expected_sha) != 64:
            raise InvalidMemory(f"invalid sha256 in manifest for role '{role}'")
        actual_sha = _file_sha256(file_path)
        if actual_sha != expected_sha.lower():
            raise InvalidMemory(f"checksum mismatch for role '{role}' ({rel_posix})")

        expected_entry_app_id = _require_nonneg_int(
            item.get("application_id"), f"{role}.application_id"
        )
        expected_entry_version = _require_nonneg_int(
            item.get("user_version"), f"{role}.user_version"
        )
        actual_app_id, actual_version = _inspect_sqlite_file(
            file_path, role, check_mode="integrity_check", immutable=True
        )
        if actual_app_id != expected_entry_app_id or actual_version != expected_entry_version:
            raise InvalidMemory(
                f"SQLite header mismatch for role '{role}': expected "
                f"({expected_entry_app_id}, {expected_entry_version}), "
                f"got ({actual_app_id}, {actual_version})"
            )
        if role == "application" and actual_version != app_schema:
            raise InvalidMemory(
                f"application schema mismatch between manifest ({app_schema}) "
                f"and file ({actual_version})"
            )
        if role == "simulator":
            observed_sim_schema = actual_version

        verified_entries.append(
            {
                "role": role,
                "relative_path": rel_posix,
                "backup": str(file_path),
                "bytes": actual_bytes,
                "sha256": actual_sha,
                "application_id": actual_app_id,
                "user_version": actual_version,
            }
        )

    if "application" not in seen_roles:
        raise InvalidMemory("backup set is missing required 'application' database")
    if sim_schema != observed_sim_schema:
        raise InvalidMemory(
            f"simulator schema mismatch between manifest ({sim_schema}) "
            f"and entries ({observed_sim_schema})"
        )
    stray_files = sorted(actual_files - expected_files)
    if stray_files:
        raise InvalidMemory(f"unexpected unmanifested files in backup directory: {stray_files}")

    return {
        "backup_dir": str(backup_root),
        "manifest": str(manifest_path),
        "manifest_version": MANIFEST_VERSION,
        "created_at": created_at,
        "app_package_version": app_pkg_version,
        "application_schema_version": app_schema,
        "simulator_schema_version": observed_sim_schema,
        "compatible_with_current_schema": app_schema == SCHEMA_VERSION,
        "verified": verified_entries,
    }


def _check_sqlite_target_unlocked(target: Path) -> None:
    """Confirm no external SQLite process holds an active lock on `target`."""
    if not target.exists():
        return
    if target.is_dir() or target.is_symlink():
        raise ValueError(f"unsafe restore target path: {target}")
    with target.open("rb") as handle:
        if handle.read(16) != b"SQLite format 3\x00":
            # Corrupt or non-SQLite targets have no active SQLite writer and can be recovered
            # without letting sqlite3.connect() delete their sidecar files first.
            return
    con = None
    try:
        con = sqlite3.connect(f"{target.resolve().as_uri()}?mode=rw", uri=True, timeout=0.05)
        con.execute("BEGIN EXCLUSIVE")
        con.rollback()
    except sqlite3.OperationalError as error:
        code = getattr(error, "sqlite_errorcode", 0) & 0xFF
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise MemoryUnavailable(
                f"database is locked by another process: {target}; stop writers before restoring"
            ) from error
        # Corrupt or non-SQLite targets can be recovered as long as no writer lock holds them.
    except sqlite3.DatabaseError:
        pass
    finally:
        if con is not None:
            con.close()


def _move_file(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        source.replace(destination)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        staging = destination.with_name(f".{destination.name}.{uuid4().hex}.tmp")
        try:
            shutil.copyfile(source, staging)
            staging.replace(destination)
        except BaseException:
            staging.unlink(missing_ok=True)
            raise
        source.unlink()


def _swap_prepared_restore(
    plan: list[tuple[str, Path, Path, Path]],
    extra_targets: list[tuple[str, Path, Path]],
    recovery_root: Path,
) -> tuple[list[dict[str, object]], list[str]]:
    """Move live files + sidecars into `recovery_root`, then move staged copies into targets."""
    moved_for_rollback: list[tuple[Path, Path]] = []
    placed_targets: list[Path] = []
    preserved_files: list[str] = []
    restored_summary: list[dict[str, object]] = []

    def preserve_live_path(live_path: Path, recovery_rel: Path) -> None:
        for suffix in SQLITE_SIDECARS:
            sidecar = live_path.with_name(f"{live_path.name}{suffix}")
            if sidecar.exists():
                sidecar_dest = recovery_root / recovery_rel.with_name(
                    f"{recovery_rel.name}{suffix}"
                )
                _move_file(sidecar, sidecar_dest)
                moved_for_rollback.append((sidecar_dest, sidecar))
                preserved_files.append(str(sidecar_dest))
        if live_path.exists():
            live_dest = recovery_root / recovery_rel
            _move_file(live_path, live_dest)
            moved_for_rollback.append((live_dest, live_path))
            preserved_files.append(str(live_dest))

    try:
        for role, _source, target, staged in plan:
            rel_recovery = Path(f"{role}-{target.name}")
            preserve_live_path(target, rel_recovery)
            staged.replace(target)
            placed_targets.append(target)
            _inspect_sqlite_file(target, role, check_mode="quick_check", immutable=True)
            restored_summary.append(
                {
                    "role": role,
                    "target": str(target),
                    "bytes": target.stat().st_size,
                }
            )
        for role, extra_target, _ in extra_targets:
            rel_recovery = Path(f"unbacked-{role}-{extra_target.name}")
            preserve_live_path(extra_target, rel_recovery)
    except BaseException as error:
        rollback_errors: list[str] = []
        for placed in reversed(placed_targets):
            try:
                placed.unlink(missing_ok=True)
            except BaseException as rb_err:
                rollback_errors.append(f"failed to remove partial target {placed}: {rb_err}")
        for saved_path, original_path in reversed(moved_for_rollback):
            try:
                _move_file(saved_path, original_path)
            except BaseException as rb_err:
                rollback_errors.append(
                    f"failed to restore {saved_path} -> {original_path}: {rb_err}"
                )
        if rollback_errors:
            raise MemoryFailure(
                "restore failed partway and automatic rollback was incomplete; "
                f"recover manually from '{recovery_root}' "
                f"(cause: {error}; rollback_errors: {rollback_errors})"
            ) from error
        raise MemoryFailure(
            f"restore failed partway and previous files were rolled back cleanly "
            f"(staging aborted; recovery folder: '{recovery_root}'; cause: {error})"
        ) from error

    return restored_summary, preserved_files


def restore_service_databases(
    settings: RuntimeSettings,
    *,
    backup_dir: Path,
    confirm_stopped: bool = False,
    allow_older_schema: bool = False,
    recovery_dir: Path | None = None,
) -> dict[str, object]:
    """Verify a backup set and restore configured SQLite databases atomically and safely."""
    if not confirm_stopped:
        raise ValueError(
            "restore refused without --confirm-stopped; stop all writers and pass --confirm-stopped"
        )
    check_serve_stopped(settings)

    verified = verify_backup_directory(backup_dir)
    app_schema = int(verified["application_schema_version"])
    if app_schema > SCHEMA_VERSION:
        raise InvalidMemory(
            f"backup schema version {app_schema} is newer than this application "
            f"({SCHEMA_VERSION}); restore using the matching image version"
        )
    if app_schema < SCHEMA_VERSION and not allow_older_schema:
        raise InvalidMemory(
            f"backup schema version {app_schema} does not match current schema ({SCHEMA_VERSION}); "
            "switch to the matching image for rollback or pass --allow-older-schema "
            "before db-upgrade"
        )
    sim_schema = verified["simulator_schema_version"]
    if sim_schema is not None and int(sim_schema) > SIMULATOR_SCHEMA_VERSION:
        raise InvalidMemory(
            f"simulator schema version {sim_schema} is newer than this application "
            f"({SIMULATOR_SCHEMA_VERSION})"
        )

    configured = {role: path for role, path, _ in _configured_databases(settings)}
    verified_entries: list[dict[str, object]] = list(verified["verified"])  # type: ignore[arg-type]
    missing_roles = [str(e["role"]) for e in verified_entries if e["role"] not in configured]
    if missing_roles:
        raise ValueError(
            f"backup contains roles not configured in current settings: {missing_roles}"
        )

    backup_root = Path(str(verified["backup_dir"])).resolve()
    planned_targets: list[tuple[str, Path, Path, str]] = []
    restored_roles: set[str] = set()
    for entry in verified_entries:
        role = str(entry["role"])
        restored_roles.add(role)
        source_file = Path(str(entry["backup"])).resolve()
        target_file = configured[role].resolve()
        if target_file == backup_root or backup_root in target_file.parents:
            raise ValueError(f"restore target overlaps backup directory: {target_file}")
        planned_targets.append((role, source_file, target_file, str(entry["sha256"])))

    extra_targets: list[tuple[str, Path, Path]] = []
    for role, target_file in configured.items():
        if role not in restored_roles and target_file.exists():
            extra_targets.append((role, target_file.resolve(), target_file))

    recovery_root = (
        recovery_dir if recovery_dir is not None else _default_recovery_dir(settings)
    ).resolve()
    if recovery_root.exists():
        raise FileExistsError(f"recovery directory already exists: {recovery_root}")

    with acquire_serve_lock(settings.application_database):
        for _, _, target_file, _ in planned_targets:
            _check_sqlite_target_unlocked(target_file)
        for _, extra_file, _ in extra_targets:
            _check_sqlite_target_unlocked(extra_file)

        staged_plan: list[tuple[str, Path, Path, Path]] = []
        try:
            for role, source_file, target_file, expected_sha in planned_targets:
                target_file.parent.mkdir(parents=True, exist_ok=True)
                staged = target_file.with_name(f".restore.{target_file.name}.{uuid4().hex}.tmp")
                shutil.copyfile(source_file, staged)
                if _file_sha256(staged) != expected_sha:
                    raise InvalidMemory(f"staged copy checksum mismatch for role '{role}'")
                _inspect_sqlite_file(staged, role, check_mode="integrity_check", immutable=True)
                staged_plan.append((role, source_file, target_file, staged))

            recovery_root.mkdir(parents=True, exist_ok=False)
            _atomic_write_json(
                recovery_root / "restore-plan.json",
                {
                    "created_at": datetime.now(UTC).isoformat(),
                    "backup_dir": str(backup_root),
                    "application_schema_version": app_schema,
                    "targets": [{"role": r, "target": str(t)} for r, _, t, _ in staged_plan],
                    "extra_preserved": [{"role": r, "target": str(t)} for r, t, _ in extra_targets],
                },
            )
            restored_summary, preserved_files = _swap_prepared_restore(
                staged_plan, extra_targets, recovery_root
            )
        finally:
            for _, _, _, staged in staged_plan:
                staged.unlink(missing_ok=True)

    return {
        "restored": True,
        "backup_dir": str(backup_root),
        "recovery_dir": str(recovery_root),
        "application_schema_version": app_schema,
        "upgrade_required": app_schema < SCHEMA_VERSION,
        "restored_databases": restored_summary,
        "preserved_files": preserved_files,
    }
