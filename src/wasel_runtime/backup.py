"""Online SQLite backups for running WASEL deployments using `sqlite3.Connection.backup()`."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from wasel_core.memory.database import MemoryFailure
from wasel_runtime.geography.settings import load_geo_settings
from wasel_runtime.intake_geography import IntakeGeographySettings
from wasel_runtime.settings import RuntimeSettings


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


def _default_backup_dir(settings: RuntimeSettings) -> Path:
    root = settings.application_database.resolve().parent / "backups"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    candidate = root / stamp
    suffix = 1
    while candidate.exists():
        suffix += 1
        candidate = root / f"{stamp}-{suffix}"
    return candidate


def backup_service_databases(
    settings: RuntimeSettings, *, output_dir: Path | None = None
) -> dict[str, object]:
    """Back up all existing configured SQLite files for `settings` into one directory."""
    app_db = settings.application_database.resolve()
    if not app_db.is_file():
        raise MemoryFailure(f"application database does not exist: {app_db}")

    destination = (
        output_dir if output_dir is not None else _default_backup_dir(settings)
    ).resolve()
    backed_up: list[dict[str, object]] = []
    skipped_missing: list[str] = []
    planned_targets: set[Path] = set()

    for role, source, in_usage in _configured_databases(settings):
        if not source.is_file():
            skipped_missing.append(str(source))
            continue
        rel = Path("usage") / source.name if in_usage else Path(source.name)
        target = destination / rel
        if target in planned_targets:
            name = f"{role}-{source.name}"
            rel = Path("usage") / name if in_usage else Path(name)
            target = destination / rel
        planned_targets.add(target)
        size = sqlite_backup(source, target)
        backed_up.append(
            {
                "role": role,
                "source": str(source),
                "backup": str(target),
                "bytes": size,
            }
        )

    return {
        "output_dir": str(destination),
        "backed_up": backed_up,
        "skipped_missing": skipped_missing,
    }
