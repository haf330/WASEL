"""S2 deployment increment: bind host, auto-init, startup ledgers, logging, and container config."""

import json
import logging
import sqlite3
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
