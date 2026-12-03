"""Setup commands make no network calls and never print secrets."""

import json
from decimal import Decimal

import pytest

from wasel_core.geography.execution import LimitReached
from wasel_runtime.geography.cli import main
from wasel_runtime.geography.usage import UsageLedger


def test_setup_commands_create_and_report_the_ledger(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "secret-value")
    settings = tmp_path / "geography.toml"
    settings.write_text("""
usage_ledger = "usage.sqlite3"
diagnostics_file = "diagnostics.jsonl"
total_usage_usd = "2"
google_request_upper_usd = "0.017"
[[candidates]]
model = "test-model"
provider = "test-provider"
input_usd_per_million = "0.01"
output_usd_per_million = "0.01"
""")

    def run(command):
        assert main(["--settings", str(settings), command]) == 0
        return json.loads(capsys.readouterr().out)

    assert run("config-check")["network_calls"] == 0
    doctor = run("doctor")
    assert doctor["credentials_present"] == {
        "OPENROUTER_API_KEY": False,
        "GOOGLE_MAPS_API_KEY": True,
    }
    assert not doctor["usage_ledger_exists"]
    assert run("budget-init")["limit_usd"] == "2"
    assert run("budget-status") == {"reserved_upper_usd": "0", "limit_usd": "2"}
    assert Decimal(run("budget-status")["limit_usd"]) == 2
    settings.write_text(settings.read_text().replace('total_usage_usd = "2"\n', ""))
    assert run("budget-set-limit") == {"limit_usd": "none"}
    assert run("budget-status")["limit_usd"] == "none"


def test_ledger_without_limit_records_but_never_refuses(tmp_path):
    path = tmp_path / "usage.sqlite3"
    UsageLedger.initialize(path, None)
    ledger = UsageLedger(path, None)
    for _ in range(3):
        ledger.reserve(Decimal("100"))
    assert ledger.reserved_usd == Decimal("300")
    UsageLedger.set_limit(path, Decimal("301"))
    limited = UsageLedger(path, Decimal("301"))
    with pytest.raises(LimitReached):
        limited.reserve(Decimal("2"))
    assert limited.reserved_usd == Decimal("300")


def test_settlement_is_atomic_across_handles_and_preserves_legacy_usage(tmp_path):
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor

    path = tmp_path / "usage.sqlite3"
    UsageLedger.initialize(path, Decimal("0.20"))
    with sqlite3.connect(path) as db:
        db.execute("UPDATE budget SET reserved='0.03'")
    ledger = UsageLedger(path, Decimal("0.20"))
    reported = ledger.reserve(Decimal("0.08"))
    ledger.reserve(Decimal("0.08"))  # The other call is still unresolved.
    with pytest.raises(LimitReached):
        ledger.reserve(Decimal("0.06"))

    another_handle = UsageLedger(path, Decimal("0.20"))
    with ThreadPoolExecutor() as pool:
        first = pool.submit(ledger.settle, reported, Decimal("0.01"))
        second = pool.submit(another_handle.settle, reported, Decimal("0.01"))
        first.result()
        second.result()
    assert ledger.reserved_usd == Decimal("0.12")

    above_bound = ledger.reserve(Decimal("0.08"))
    another_handle.settle(above_bound, Decimal("0.09"))
    assert ledger.reserved_usd == Decimal("0.21")


def test_invalid_settings_fail_without_echoing_values(tmp_path, capsys):
    settings = tmp_path / "geography.toml"
    settings.write_text('dataset = "secret-customer-data"\n')
    assert main(["--settings", str(settings), "config-check"]) == 1
    assert "secret-customer-data" not in capsys.readouterr().err
