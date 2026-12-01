"""S2 deployment increment: bind host, auto-init, startup ledgers, logging, and container config."""

import hashlib
import json
import logging
import os
import shutil
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_service import Model

from wasel_core.memory.database import SCHEMA_VERSION, SQLiteDatabase
from wasel_runtime.__main__ import main
from wasel_runtime.geography.settings import load_geo_settings
from wasel_runtime.geography.usage import UsageLedger
from wasel_runtime.intake_turn import IntakeUsage
from wasel_runtime.serve import ensure_service_storage
from wasel_runtime.service import Service
from wasel_runtime.settings import ServiceSettings, load_settings
from wasel_runtime.simulator.state import SCHEMA_VERSION as SIMULATOR_SCHEMA


def _copy_settings(tmp_path: Path, *, with_models: bool = False) -> Path:
    for name in ("accounts", "scenarios", "geography"):
        (tmp_path / f"{name}.json").write_text(
            Path(f"examples/{name}.json").read_text(encoding="utf-8"), encoding="utf-8"
        )
    text = Path("examples/simulator.toml").read_text(encoding="utf-8")
    text = text.replace("../data/wasel.sqlite3", "wasel.sqlite3").replace(
        "../data/simulator.sqlite3", "simulator.sqlite3"
    )
    if with_models:
        pickup = Path("examples/pickup-luna.toml").read_text(encoding="utf-8")
        pickup = pickup.replace("../data/", "").replace("../logs/", "logs/")
        (tmp_path / "pickup.toml").write_text(pickup, encoding="utf-8")

        coord = Path("examples/coordination-decision.toml").read_text(encoding="utf-8")
        coord = coord.replace("../data/", "").replace("../logs/", "logs/")
        (tmp_path / "coordination.toml").write_text(coord, encoding="utf-8")

        geo = Path("examples/geography-luna.toml").read_text(encoding="utf-8")
        geo = geo.replace("../data/", "").replace("../logs/", "logs/")
        (tmp_path / "geo.toml").write_text(geo, encoding="utf-8")

        reference = {
            "version": "test-v1",
            "status": "owner_curated_test_reference",
            "source_sha256": "a" * 64,
            "source_sheet": "Test source",
            "coverage_complete": False,
            "policy": {},
            "counts": {"retained_areas": 1, "retained_assignments": 1},
            "assignments": [
                {
                    "reference": "test:row:2",
                    "area": "Fixture Area Alpha",
                    "area_context": "Test group",
                    "service": "normal",
                    "branch_id": "fixture-branch",
                    "branch_name": "Test branch",
                    "route_id": "R-test",
                    "route_name": "Test route",
                    "source_row": 2,
                }
            ],
        }
        (tmp_path / "reference.json").write_text(json.dumps(reference), encoding="utf-8")
        (tmp_path / "routing.toml").write_text(
            'routing_data = "reference.json"\n'
            'geography_settings = "geo.toml"\n'
            "geographic_candidate = 0\n"
            "company_reference_processing_approved = true\n"
            'approval_source = "test"\n'
            "[policy]\n"
            'dual_service_group = "Beirut"\n',
            encoding="utf-8",
        )
        text += (
            "\n[service]\n"
            'host = "0.0.0.0"\n'
            "port = 8780\n"
            'usage_directory = "usage"\n'
            'pickup_model_settings = "pickup.toml"\n'
            'coordination_model_settings = "coordination.toml"\n'
            'coordination_actor = "fixture-coordination-sender"\n'
            'coordination_merchants = ["fixture-merchant"]\n'
            'geography_settings = "routing.toml"\n'
            'operations_client_cidrs = ["172.16.0.0/12"]\n'
        )
    path = tmp_path / "settings.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_deploy_service_toml_loads_and_validates():
    settings = load_settings(Path("deploy/service.toml"))
    assert settings.mode == "simulator"
    assert settings.real_data_enabled is False
    assert settings.service.host == "0.0.0.0"
    assert settings.service.port == 8780
    assert settings.service.log_level == "info"
    assert settings.service.operations_client_cidrs == (
        "172.16.0.0/12",
        "192.168.0.0/16",
        "10.0.0.0/8",
    )
    assert settings.service.pickup_model_settings == Path("deploy/pickup-luna.toml").resolve()
    assert (
        settings.service.coordination_model_settings
        == Path("deploy/coordination-decision.toml").resolve()
    )
    assert settings.service.coordination_actor == "fixture-coordination-sender"
    assert settings.service.coordination_merchants == ("fixture-merchant",)

    for name, ledger_name, log_name in (
        ("pickup-luna.toml", "pickup-usage.sqlite3", "pickup-diagnostics.jsonl"),
        (
            "coordination-decision.toml",
            "coordination-usage.sqlite3",
            "coordination-diagnostics.jsonl",
        ),
        ("geography-luna.toml", "geographic-usage.sqlite3", "geographic-diagnostics.jsonl"),
    ):
        model_settings = load_geo_settings(Path("deploy") / name)
        assert model_settings.usage_ledger.parts[-3:] == ("data", "usage", ledger_name)
        assert model_settings.diagnostics_file.parts[-3:] == ("data", "logs", log_name)


@pytest.mark.parametrize(
    "cidr",
    ["0.0.0.0/0", "::/0", "8.8.8.8/32", "not-a-cidr"],
)
def test_operations_client_cidrs_reject_public_or_invalid_ranges(cidr):
    with pytest.raises(ValidationError):
        ServiceSettings(operations_client_cidrs=(cidr,))


def test_ensure_service_storage_initializes_once_and_preserves_existing(tmp_path):
    settings = load_settings(_copy_settings(tmp_path, with_models=True))

    # Without initialize_databases, DB files are not created automatically.
    ensure_service_storage(settings, initialize_databases=False, initialize_ledgers=True)
    assert not settings.application_database.exists()
    assert not settings.simulator_database.exists()
    assert (tmp_path / "usage" / "reservations.sqlite3").is_file()
    assert (tmp_path / "pickup-usage.sqlite3").is_file()
    assert (tmp_path / "coordination-usage.sqlite3").is_file()
    assert (tmp_path / "geographic-usage.sqlite3").is_file()

    # With initialize_databases, missing DBs are created and existing data/reservations stay intact.
    ensure_service_storage(settings, initialize_databases=True, initialize_ledgers=True)
    assert settings.application_database.is_file()
    assert settings.simulator_database.is_file()
    SQLiteDatabase(settings.application_database, dataset="synthetic")
    pickup_ledger = UsageLedger(tmp_path / "pickup-usage.sqlite3", None)
    pickup_ledger.reserve(Decimal("0.25"))

    ensure_service_storage(settings, initialize_databases=True, initialize_ledgers=True)
    assert UsageLedger(tmp_path / "pickup-usage.sqlite3", None).reserved_usd == Decimal("0.25")

    # Limit mismatches on existing ledgers still fail loudly (top-level TOML key).
    (tmp_path / "pickup.toml").write_text(
        'total_usage_usd = "5"\n' + (tmp_path / "pickup.toml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="usage_ledger_limit_mismatch"):
        ensure_service_storage(settings, initialize_databases=True, initialize_ledgers=True)


def test_serve_cli_auto_inits_and_passes_host_port_log_level(tmp_path, monkeypatch):
    settings_path = _copy_settings(tmp_path, with_models=True)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-openrouter-key")
    monkeypatch.setenv("WASEL_CHANNEL_SECRET", "test-channel-secret-0001")
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-google-key")

    from wasel_runtime.intake_turn import Endpoint

    monkeypatch.setattr(Endpoint, "verify_any", lambda self: ("openai/gpt-6-luna", "openai"))

    recorded = {}

    def fake_run(app, *, host, port, log_level, access_log, **_kwargs):
        recorded["app"] = app
        recorded["host"] = host
        recorded["port"] = port
        recorded["log_level"] = log_level
        recorded["access_log"] = access_log

    import uvicorn

    monkeypatch.setattr(uvicorn, "run", fake_run)

    rc = main(
        [
            "--settings",
            str(settings_path),
            "serve",
            "--auto-init",
            "--host",
            "0.0.0.0",
            "--port",
            "8791",
            "--log-level",
            "info",
        ]
    )
    assert rc == 0
    assert recorded["host"] == "0.0.0.0"
    assert recorded["port"] == 8791
    assert recorded["log_level"] == "info"
    assert recorded["access_log"] is False
    assert (tmp_path / "wasel.sqlite3").is_file()
    assert (tmp_path / "pickup-usage.sqlite3").is_file()
    routes = {route.path for route in recorded["app"].routes}
    assert "/channel/events" in routes and "/operations" in routes
    assert "/test-chat" not in routes


def test_serve_reads_channel_secret_from_credentials_file(tmp_path, monkeypatch):
    settings_path = _copy_settings(tmp_path, with_models=True)
    monkeypatch.delenv("WASEL_CHANNEL_SECRET", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-openrouter-key")
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-google-key")
    from wasel_runtime.intake_turn import Endpoint

    monkeypatch.setattr(Endpoint, "verify_any", lambda self: ("openai/gpt-6-luna", "openai"))
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda app, **_kwargs: None)
    credentials = tmp_path / ".env"
    credentials.write_text('WASEL_CHANNEL_SECRET="file-channel-secret-01"\n', encoding="utf-8")
    args = ["--settings", str(settings_path), "serve", "--auto-init"]
    assert main([*args, "--credentials-file", str(credentials)]) == 0
    assert os.environ["WASEL_CHANNEL_SECRET"] == "file-channel-secret-01"
    monkeypatch.setenv("WASEL_CHANNEL_SECRET", "environment-secret-0001")
    assert main([*args, "--credentials-file", str(credentials)]) == 0
    assert os.environ["WASEL_CHANNEL_SECRET"] == "environment-secret-0001"


def test_service_logs_worker_failure_without_hiding_error(simulator_settings, company, caplog):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    service = Service(simulator_settings, endpoint=Model(), company=company)
    service.work_once = lambda: (_ for _ in ()).throw(RuntimeError("synthetic db failure"))
    service._stop.wait = lambda _timeout: False
    with caplog.at_level(logging.ERROR, logger="wasel.service"):
        service._work()
    assert isinstance(service.worker_error, RuntimeError)
    assert any("order worker stopped" in r.message for r in caplog.records)


def test_container_files_keep_test_chat_disabled_on_default_service():
    for rel in (
        "Dockerfile",
        ".dockerignore",
        "docker-compose.yml",
        "deploy/service.toml",
        "deploy/pickup-luna.toml",
        "deploy/coordination-decision.toml",
        "deploy/geography-luna.toml",
        "deploy/Caddyfile.example",
    ):
        assert Path(rel).is_file(), f"missing {rel}"
    compose = Path("docker-compose.yml").read_text(encoding="utf-8")
    app_section, sim_section = compose.split("sim-chat:", 1)
    assert "--test-chat" not in app_section
    assert 'profiles: ["sim"]' in sim_section and "--test-chat" in sim_section


def test_db_backup_copies_live_wal_and_usage_databases_via_cli(tmp_path, company, capsys):
    settings_path = _copy_settings(tmp_path, with_models=True)
    settings = load_settings(settings_path)
    ensure_service_storage(settings, initialize_databases=True, initialize_ledgers=True)
    Service(settings, endpoint=Model(), company=company)
    IntakeUsage(tmp_path / "usage" / "calls.sqlite3", None)
    UsageLedger(tmp_path / "pickup-usage.sqlite3", None).reserve(Decimal("0.42"))

    # Put application_database into WAL mode and keep an active read snapshot open during backup.
    writer = sqlite3.connect(settings.application_database)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute(
        "INSERT INTO seen_messages (identity, recorded_at) VALUES (?, ?)",
        ("wal-backup-probe", "2026-11-18T00:00:00Z"),
    )
    writer.commit()
    reader = sqlite3.connect(f"{settings.application_database.as_uri()}?mode=ro", uri=True)
    reader.execute("BEGIN")
    try:
        backup_dir = tmp_path / "manual-backup"
        rc = main(
            [
                "--settings",
                str(settings_path),
                "db-backup",
                "--output-dir",
                str(backup_dir),
            ]
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["skipped_missing"] == []
        roles = {item["role"] for item in payload["backed_up"]}
        assert roles == {
            "application",
            "simulator",
            "usage_reservations",
            "usage_calls",
            "usage_turns",
            "pickup_usage",
            "coordination_usage",
            "geography_usage",
        }

        # Existing target refuses overwrite.
        rc_dup = main(
            [
                "--settings",
                str(settings_path),
                "db-backup",
                "--output-dir",
                str(backup_dir),
            ]
        )
        assert rc_dup == 1
        err_payload = json.loads(capsys.readouterr().err)
        assert err_payload["error"]["code"] == "invalid_input"
    finally:
        reader.close()
        writer.close()

    # Verify backed-up files are consistent, complete, and preserve WAL-committed rows.
    SQLiteDatabase(backup_dir / "wasel.sqlite3", dataset="synthetic")
    verify_con = sqlite3.connect(backup_dir / "wasel.sqlite3")
    try:
        row = verify_con.execute(
            "SELECT recorded_at FROM seen_messages WHERE identity=?", ("wal-backup-probe",)
        ).fetchone()
        assert row == ("2026-11-18T00:00:00Z",)
    finally:
        verify_con.close()
    assert (backup_dir / "simulator.sqlite3").is_file()
    assert (backup_dir / "usage" / "calls.sqlite3").is_file()
    assert (backup_dir / "usage" / "turns.sqlite3").is_file()
    assert (backup_dir / "usage" / "reservations.sqlite3").is_file()
    assert UsageLedger(backup_dir / "pickup-usage.sqlite3", None).reserved_usd == Decimal("0.42")

    # Default --output-dir creates distinct timestamped folders under <data>/backups/.
    assert main(["--settings", str(settings_path), "db-backup"]) == 0
    first_out = Path(json.loads(capsys.readouterr().out)["output_dir"])
    assert main(["--settings", str(settings_path), "db-backup"]) == 0
    second_out = Path(json.loads(capsys.readouterr().out)["output_dir"])
    assert first_out.parent == tmp_path / "backups"
    assert first_out != second_out
    assert (first_out / "wasel.sqlite3").is_file()
    assert (second_out / "wasel.sqlite3").is_file()


def test_db_backup_skips_missing_optional_files_and_fails_without_app_db(tmp_path, capsys):
    settings_path = _copy_settings(tmp_path, with_models=False)
    assert main(["--settings", str(settings_path), "db-backup"]) == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "memory_failure"

    SQLiteDatabase.initialize(tmp_path / "wasel.sqlite3", dataset="synthetic")
    backup_dir = tmp_path / "minimal-backup"
    assert (
        main(["--settings", str(settings_path), "db-backup", "--output-dir", str(backup_dir)]) == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert [item["role"] for item in payload["backed_up"]] == ["application"]
    assert len(payload["skipped_missing"]) == 4
    assert (backup_dir / "wasel.sqlite3").is_file()


def test_serve_fails_fast_before_endpoint_when_schema_needs_upgrade(
    tmp_path, monkeypatch, capsys, caplog
):
    settings_path = _copy_settings(tmp_path, with_models=False)
    settings = load_settings(settings_path)
    SQLiteDatabase.initialize(
        settings.application_database, dataset="synthetic", version=SCHEMA_VERSION - 1
    )
    monkeypatch.setenv("WASEL_CHANNEL_SECRET", "test-channel-secret-0001")

    import wasel_runtime.serve as serve_module

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("live_endpoint must not be called when schema needs upgrade")

    monkeypatch.setattr(serve_module, "live_endpoint", fail_if_called)

    with caplog.at_level(logging.ERROR, logger="wasel.serve"):
        rc = main(["--settings", str(settings_path), "serve", "--auto-init"])
    assert rc == 1
    err_payload = json.loads(capsys.readouterr().err)
    assert err_payload["error"]["code"] == "invalid_stored_data"
    assert any("db-backup" in r.message and "db-upgrade" in r.message for r in caplog.records)

    # Backup before upgrade, then explicit upgrade succeeds and unlocks opening.
    backup_dir = tmp_path / "pre-upgrade"
    assert (
        main(["--settings", str(settings_path), "db-backup", "--output-dir", str(backup_dir)]) == 0
    )
    capsys.readouterr()
    assert main(["--settings", str(settings_path), "db-upgrade"]) == 0
    assert json.loads(capsys.readouterr().out)["upgraded"] is True
    SQLiteDatabase(settings.application_database, dataset="synthetic")


def test_db_backup_writes_manifest_and_verify_detects_tampering(tmp_path, company, capsys):
    settings_path = _copy_settings(tmp_path, with_models=True)
    settings = load_settings(settings_path)
    ensure_service_storage(settings, initialize_databases=True, initialize_ledgers=True)
    Service(settings, endpoint=Model(), company=company)
    IntakeUsage(tmp_path / "usage" / "calls.sqlite3", None)

    backup_dir = tmp_path / "verified-backup"
    assert (
        main(["--settings", str(settings_path), "db-backup", "--output-dir", str(backup_dir)]) == 0
    )
    out = json.loads(capsys.readouterr().out)
    manifest_path = Path(out["manifest"])
    assert manifest_path == backup_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 1
    assert manifest["application_schema_version"] == SCHEMA_VERSION
    assert manifest["simulator_schema_version"] == SIMULATOR_SCHEMA
    assert manifest["app_package_version"]
    assert "online_snapshot_note" in manifest

    # Offline verify passes cleanly.
    assert (
        main(
            [
                "--settings",
                str(settings_path),
                "db-backup-verify",
                "--backup-dir",
                str(backup_dir),
            ]
        )
        == 0
    )
    verified = json.loads(capsys.readouterr().out)
    assert verified["compatible_with_current_schema"] is True
    assert len(verified["verified"]) == len(manifest["databases"])

    # Corrupt a backed-up SQLite file (same length or altered bytes) -> verify fails.
    target_copy = backup_dir / "usage" / "calls.sqlite3"
    original_bytes = target_copy.read_bytes()
    target_copy.write_bytes(b"corrupted" + original_bytes[9:])
    assert (
        main(
            [
                "--settings",
                str(settings_path),
                "db-backup-verify",
                "--backup-dir",
                str(backup_dir),
            ]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_stored_data"

    # Restore original file, then add an unexpected stray file -> verify fails.
    target_copy.write_bytes(original_bytes)
    stray = backup_dir / "extra.sqlite3"
    stray.write_bytes(b"stray")
    assert (
        main(
            [
                "--settings",
                str(settings_path),
                "db-backup-verify",
                "--backup-dir",
                str(backup_dir),
            ]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_stored_data"
    stray.unlink()

    # Missing file or unsafe relative path in manifest -> verify fails.
    bad_manifest = dict(manifest)
    bad_manifest["databases"] = [
        {**manifest["databases"][0], "relative_path": "../escape.sqlite3"},
        *manifest["databases"][1:],
    ]
    manifest_path.write_text(json.dumps(bad_manifest), encoding="utf-8")
    assert (
        main(
            [
                "--settings",
                str(settings_path),
                "db-backup-verify",
                "--backup-dir",
                str(backup_dir),
            ]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_input"


def test_db_backup_partial_failure_does_not_write_manifest(tmp_path, monkeypatch, capsys):
    settings_path = _copy_settings(tmp_path, with_models=False)
    settings = load_settings(settings_path)
    ensure_service_storage(settings, initialize_databases=True, initialize_ledgers=True)
    # Create simulator and one usage file so multiple files are backed up.
    (tmp_path / "usage").mkdir(exist_ok=True)
    UsageLedger(tmp_path / "usage" / "reservations.sqlite3", None)

    import wasel_runtime.backup as backup_module

    real_sqlite_backup = backup_module.sqlite_backup
    calls = 0

    def fail_second(source: Path, target: Path, *, pages: int = 128) -> int:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated disk full during second backup")
        return real_sqlite_backup(source, target, pages=pages)

    monkeypatch.setattr(backup_module, "sqlite_backup", fail_second)
    backup_dir = tmp_path / "partial-backup"
    assert (
        main(["--settings", str(settings_path), "db-backup", "--output-dir", str(backup_dir)]) == 1
    )
    capsys.readouterr()
    assert not (backup_dir / "manifest.json").exists()
    assert (
        main(
            [
                "--settings",
                str(settings_path),
                "db-backup-verify",
                "--backup-dir",
                str(backup_dir),
            ]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_stored_data"


def test_upgrade_and_restore_drill_with_safety_guards_and_wal_cleanup(tmp_path, capsys):
    settings_path = _copy_settings(tmp_path, with_models=True)
    settings = load_settings(settings_path)

    # Start at previous schema version with synthetic data + simulator + usage ledger.
    SQLiteDatabase.initialize(
        settings.application_database, dataset="synthetic", version=SCHEMA_VERSION - 1
    )
    with closing(sqlite3.connect(settings.application_database)) as con:
        con.execute(
            "INSERT INTO seen_messages (identity, recorded_at) VALUES (?, ?)",
            ("pre-upgrade-msg", "2026-11-18T01:00:00Z"),
        )
        con.commit()
    from wasel_runtime.simulator.state import SimulatorState

    SimulatorState.initialize(settings.simulator_database)
    UsageLedger.initialize(tmp_path / "pickup-usage.sqlite3", None)
    UsageLedger(tmp_path / "pickup-usage.sqlite3", None).reserve(Decimal("0.33"))

    old_backup = tmp_path / "backup-old-schema"
    assert (
        main(["--settings", str(settings_path), "db-backup", "--output-dir", str(old_backup)]) == 0
    )
    capsys.readouterr()

    # Verification passes on the older-schema backup and flags compatible_with_current_schema=False.
    assert (
        main(
            [
                "--settings",
                str(settings_path),
                "db-backup-verify",
                "--backup-dir",
                str(old_backup),
            ]
        )
        == 0
    )
    verify_old = json.loads(capsys.readouterr().out)
    assert verify_old["application_schema_version"] == SCHEMA_VERSION - 1
    assert verify_old["compatible_with_current_schema"] is False

    # Upgrade to current schema, add post-upgrade row in WAL mode + an extra post-backup DB file.
    assert main(["--settings", str(settings_path), "db-upgrade"]) == 0
    capsys.readouterr()
    Service(settings, endpoint=Model())
    UsageLedger(tmp_path / "pickup-usage.sqlite3", None).reserve(Decimal("0.67"))
    assert (tmp_path / "usage" / "turns.sqlite3").is_file()

    wal_writer = sqlite3.connect(settings.application_database)
    wal_writer.execute("PRAGMA journal_mode=WAL")
    wal_writer.execute(
        "INSERT INTO seen_messages (identity, recorded_at) VALUES (?, ?)",
        ("post-upgrade-msg", "2026-11-18T02:00:00Z"),
    )
    wal_writer.commit()
    wal_writer.close()

    # Leave an uncheckpointed WAL file scenario by writing a stray -wal later.
    with closing(sqlite3.connect(settings.application_database)) as con:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    # Take a current-schema backup too for later same-version restore drill.
    new_backup = tmp_path / "backup-new-schema"
    assert (
        main(["--settings", str(settings_path), "db-backup", "--output-dir", str(new_backup)]) == 0
    )
    capsys.readouterr()

    # 1) Refused without --confirm-stopped (data intact).
    assert (
        main(["--settings", str(settings_path), "db-restore", "--backup-dir", str(new_backup)]) == 1
    )
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_input"

    # 2) Refused while serve lock is active (even if SQLite itself is idle).
    from wasel_runtime.backup import acquire_serve_lock

    with acquire_serve_lock(settings.application_database):
        assert (
            main(
                [
                    "--settings",
                    str(settings_path),
                    "db-restore",
                    "--backup-dir",
                    str(new_backup),
                    "--confirm-stopped",
                ]
            )
            == 1
        )
        assert json.loads(capsys.readouterr().err)["error"]["code"] == "temporarily_unavailable"

    # 3) Refused while an external SQLite writer holds an exclusive lock.
    locker = sqlite3.connect(settings.application_database)
    locker.execute("BEGIN EXCLUSIVE")
    try:
        assert (
            main(
                [
                    "--settings",
                    str(settings_path),
                    "db-restore",
                    "--backup-dir",
                    str(new_backup),
                    "--confirm-stopped",
                ]
            )
            == 1
        )
        assert json.loads(capsys.readouterr().err)["error"]["code"] == "temporarily_unavailable"
    finally:
        locker.rollback()
        locker.close()

    # 4) Refused when restoring older-schema backup without --allow-older-schema.
    assert (
        main(
            [
                "--settings",
                str(settings_path),
                "db-restore",
                "--backup-dir",
                str(old_backup),
                "--confirm-stopped",
            ]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_stored_data"

    # 5) Refused when backup schema is newer than running image (incompatible).
    future_backup = tmp_path / "backup-future-schema"
    shutil.copytree(new_backup, future_backup)
    future_con = sqlite3.connect(future_backup / "wasel.sqlite3")
    future_con.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    future_con.commit()
    future_con.close()
    f_bytes = (future_backup / "wasel.sqlite3").stat().st_size
    f_sha = hashlib.sha256((future_backup / "wasel.sqlite3").read_bytes()).hexdigest()
    f_manifest = json.loads((future_backup / "manifest.json").read_text(encoding="utf-8"))
    f_manifest["application_schema_version"] = SCHEMA_VERSION + 1
    for item in f_manifest["databases"]:
        if item["role"] == "application":
            item["user_version"] = SCHEMA_VERSION + 1
            item["bytes"] = f_bytes
            item["sha256"] = f_sha
    (future_backup / "manifest.json").write_text(json.dumps(f_manifest), encoding="utf-8")
    assert (
        main(
            [
                "--settings",
                str(settings_path),
                "db-restore",
                "--backup-dir",
                str(future_backup),
                "--confirm-stopped",
            ]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_stored_data"

    # 6) Refused when backup contains a role missing from target settings (incompatible set).
    slim_settings_path = tmp_path / "slim.toml"
    slim_settings_path.write_text(
        Path("examples/simulator.toml")
        .read_text(encoding="utf-8")
        .replace("../data/wasel.sqlite3", "wasel.sqlite3")
        .replace("../data/simulator.sqlite3", "simulator.sqlite3"),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "--settings",
                str(slim_settings_path),
                "db-restore",
                "--backup-dir",
                str(new_backup),
                "--confirm-stopped",
            ]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_input"

    # Confirm refused restores left post-upgrade data completely intact!
    with closing(sqlite3.connect(settings.application_database)) as check_con:
        assert check_con.execute(
            "SELECT identity FROM seen_messages ORDER BY identity"
        ).fetchall() == [
            ("post-upgrade-msg",),
            ("pre-upgrade-msg",),
        ]

    # Create stray -wal / -shm sidecars beside a live DB and verify db-restore removes them
    # (never replaying stale WAL) and preserves sidecars from a corrupt DB into recovery_dir.
    wal_active = sqlite3.connect(settings.application_database)
    wal_active.execute("PRAGMA journal_mode=DELETE")
    wal_active.close()
    stale_wal = settings.application_database.with_name(f"{settings.application_database.name}-wal")
    stale_shm = settings.application_database.with_name(f"{settings.application_database.name}-shm")
    stale_wal.write_bytes(b"corrupt-or-stale-wal-frames")
    stale_shm.write_bytes(b"stale-shm")

    # 7) Successful rollback restore to old schema (--allow-older-schema + --confirm-stopped).
    assert (
        main(
            [
                "--settings",
                str(settings_path),
                "db-restore",
                "--backup-dir",
                str(old_backup),
                "--confirm-stopped",
                "--allow-older-schema",
            ]
        )
        == 0
    )
    restore_old_out = json.loads(capsys.readouterr().out)
    assert restore_old_out["restored"] is True
    assert restore_old_out["upgrade_required"] is True
    recovery_dir = Path(restore_old_out["recovery_dir"])
    assert (recovery_dir / "restore-plan.json").is_file()
    assert (recovery_dir / "application-wasel.sqlite3").is_file()
    # Unbacked-up usage/turns.sqlite3 was moved to recovery dir, not left mixed on active disk.
    assert not (tmp_path / "usage" / "turns.sqlite3").exists()
    assert (recovery_dir / "unbacked-usage_turns-turns.sqlite3").is_file()
    assert not stale_wal.exists()
    assert not stale_shm.exists()

    # Verify restored old-schema records and then re-run db-upgrade cleanly!
    with closing(sqlite3.connect(settings.application_database)) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION - 1
        assert con.execute("SELECT identity FROM seen_messages").fetchall() == [
            ("pre-upgrade-msg",)
        ]
    assert UsageLedger(tmp_path / "pickup-usage.sqlite3", None).reserved_usd == Decimal("0.33")
    assert main(["--settings", str(settings_path), "db-upgrade"]) == 0
    capsys.readouterr()
    SQLiteDatabase(settings.application_database, dataset="synthetic")

    # 8) Corrupt live DB + sidecars still restore cleanly and preserve both in recovery_dir.
    settings.application_database.write_bytes(b"corrupted-main-db-bytes")
    stale_wal.write_bytes(b"preserved-wal-sidecar")
    stale_shm.write_bytes(b"preserved-shm-sidecar")
    assert (
        main(
            [
                "--settings",
                str(settings_path),
                "db-restore",
                "--backup-dir",
                str(new_backup),
                "--confirm-stopped",
            ]
        )
        == 0
    )
    restore_new_out = json.loads(capsys.readouterr().out)
    assert restore_new_out["upgrade_required"] is False
    rec_new = Path(restore_new_out["recovery_dir"])
    assert (rec_new / "application-wasel.sqlite3").read_bytes() == b"corrupted-main-db-bytes"
    assert (rec_new / "application-wasel.sqlite3-wal").read_bytes() == b"preserved-wal-sidecar"
    assert (rec_new / "application-wasel.sqlite3-shm").read_bytes() == b"preserved-shm-sidecar"
    assert not stale_wal.exists()
    assert not stale_shm.exists()
    with closing(sqlite3.connect(settings.application_database)) as con:
        assert con.execute("SELECT identity FROM seen_messages ORDER BY identity").fetchall() == [
            ("post-upgrade-msg",),
            ("pre-upgrade-msg",),
        ]
    assert UsageLedger(tmp_path / "pickup-usage.sqlite3", None).reserved_usd == Decimal("1.00")


def test_db_restore_rolls_back_on_interrupted_replacement_and_reports_double_failure(
    tmp_path, monkeypatch, capsys
):
    settings_path = _copy_settings(tmp_path, with_models=False)
    settings = load_settings(settings_path)
    SQLiteDatabase.initialize(settings.application_database, dataset="synthetic")
    from wasel_runtime.simulator.state import SimulatorState

    SimulatorState.initialize(settings.simulator_database)
    with closing(sqlite3.connect(settings.application_database)) as con:
        con.execute(
            "INSERT INTO seen_messages (identity, recorded_at) VALUES (?, ?)",
            ("backup-row", "2026-11-18T00:00:00Z"),
        )
        con.commit()

    backup_dir = tmp_path / "backup-set"
    assert (
        main(["--settings", str(settings_path), "db-backup", "--output-dir", str(backup_dir)]) == 0
    )
    capsys.readouterr()

    # Mutate live database so we can prove rollback keeps post-backup live state intact.
    with closing(sqlite3.connect(settings.application_database)) as con:
        con.execute(
            "INSERT INTO seen_messages (identity, recorded_at) VALUES (?, ?)",
            ("live-only-row", "2026-11-18T01:00:00Z"),
        )
        con.commit()

    import wasel_runtime.backup as backup_module

    real_inspect = backup_module._inspect_sqlite_file
    inspect_calls = 0

    def fail_during_swap_verify(
        path: Path, role: str, *, check_mode: str = "quick_check", immutable: bool = False
    ):
        nonlocal inspect_calls
        if ".restore." not in path.name and path.parent == tmp_path:
            inspect_calls += 1
            if inspect_calls == 2:
                raise OSError("simulated I/O interruption on second restored target")
        return real_inspect(path, role, check_mode=check_mode, immutable=immutable)

    monkeypatch.setattr(backup_module, "_inspect_sqlite_file", fail_during_swap_verify)
    rec_one = tmp_path / "recovery-one"
    assert (
        main(
            [
                "--settings",
                str(settings_path),
                "db-restore",
                "--backup-dir",
                str(backup_dir),
                "--confirm-stopped",
                "--recovery-dir",
                str(rec_one),
            ]
        )
        == 1
    )
    err_one = json.loads(capsys.readouterr().err)["error"]
    assert err_one["code"] == "memory_failure"
    assert "rolled back cleanly" in err_one["message"]
    with closing(sqlite3.connect(settings.application_database)) as con:
        assert con.execute("SELECT identity FROM seen_messages ORDER BY identity").fetchall() == [
            ("backup-row",),
            ("live-only-row",),
        ]

    # Now simulate rollback itself failing on move back -> error reports exact recovery directory.
    real_move = backup_module._move_file

    def fail_on_rollback_move(source: Path, destination: Path) -> None:
        if source.parent == tmp_path / "recovery-two":
            raise OSError("simulated rollback failure")
        real_move(source, destination)

    monkeypatch.setattr(backup_module, "_move_file", fail_on_rollback_move)
    inspect_calls = 0
    rec_two = tmp_path / "recovery-two"
    assert (
        main(
            [
                "--settings",
                str(settings_path),
                "db-restore",
                "--backup-dir",
                str(backup_dir),
                "--confirm-stopped",
                "--recovery-dir",
                str(rec_two),
            ]
        )
        == 1
    )
    err_two = json.loads(capsys.readouterr().err)["error"]
    assert err_two["code"] == "memory_failure"
    assert "recover manually" in err_two["message"]
    assert str(rec_two.resolve()) in err_two["message"]


def test_compose_forwards_optional_company_token_and_deploy_service_keeps_simulator_default(
    tmp_path,
):
    compose = Path("docker-compose.yml").read_text(encoding="utf-8")
    app_section, sim_section = compose.split("sim-chat:", 1)
    assert "WASEL_COMPANY_TOKEN: ${WASEL_COMPANY_TOKEN:-}" in app_section
    assert "WASEL_COMPANY_TOKEN: ${WASEL_COMPANY_TOKEN:-}" in sim_section
    assert "WASEL_COMPANY_TOKEN: ${WASEL_COMPANY_TOKEN:?" not in compose

    default_settings = load_settings(Path("deploy/service.toml"))
    assert default_settings.service.company_connection is None

    # Uncommenting each example block in deploy/service.toml validates cleanly.
    deploy_text = Path("deploy/service.toml").read_text(encoding="utf-8")

    def uncomment(header):
        lines, inside = [], False
        for line in deploy_text.splitlines():
            if line == f"# [{header}]":
                inside = True
            elif inside and not line.startswith("# "):
                inside = False
            lines.append(line[2:] if inside else line)
        text = "\n".join(lines)
        # Point relative paths to real repo paths so load_settings validates from tmp_path.
        for rel in ("../examples", "pickup-luna.toml", "coordination-decision.toml"):
            text = text.replace(f'"{rel}', f'"{(Path("deploy") / rel).resolve().as_posix()}')
        candidate = tmp_path / f"{header}.toml"
        candidate.write_text(text + "\n", encoding="utf-8")
        return load_settings(candidate)

    loaded = uncomment("service.company_connection")
    assert loaded.service.company_connection is not None
    assert loaded.service.company_connection.base_url == "https://company.example.invalid"
    assert loaded.service.company_connection.token_variable == "WASEL_COMPANY_TOKEN"
    assert loaded.service.company_connection.events_seconds == 60
    assert loaded.service.company_connection.catch_up_hours == 24
    assert loaded.service.company_connection.alert_after_minutes == 5
    frinzo = uncomment("service.frinzo").service.frinzo  # FZ1
    assert frinzo.base_url == "https://frinzo.example.invalid" and frinzo.answer_hours == 24
    assert "WASEL_FRINZO_TOKEN: ${WASEL_FRINZO_TOKEN:-}" in app_section


def test_serve_holds_lock_and_rejects_second_serve(tmp_path, monkeypatch, capsys):
    settings_path = _copy_settings(tmp_path, with_models=False)
    settings = load_settings(settings_path)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-openrouter-key")
    monkeypatch.setenv("WASEL_CHANNEL_SECRET", "test-channel-secret-0001")

    from wasel_runtime.backup import acquire_serve_lock, serve_lock_path
    from wasel_runtime.intake_turn import Endpoint

    monkeypatch.setattr(Endpoint, "verify_any", lambda self: ("openai/gpt-6-luna", "openai"))

    import uvicorn

    inside_lock_check: dict[str, bool] = {}

    def fake_run(_app, **_kwargs):
        inside_lock_check["exists"] = serve_lock_path(settings.application_database).is_file()
        # A concurrent serve attempt while running must fail cleanly with temporarily_unavailable.
        assert main(["--settings", str(settings_path), "serve", "--auto-init"]) == 1
        err = json.loads(capsys.readouterr().err)["error"]
        inside_lock_check["blocked"] = err["code"] == "temporarily_unavailable"

    monkeypatch.setattr(uvicorn, "run", fake_run)
    assert main(["--settings", str(settings_path), "serve", "--auto-init"]) == 0
    assert inside_lock_check == {"exists": True, "blocked": True}

    # Once serve returns, the OS lock is released and db-restore / serve can acquire it again.
    with acquire_serve_lock(settings.application_database):
        pass
