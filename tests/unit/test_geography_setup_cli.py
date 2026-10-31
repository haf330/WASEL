"""Setup commands make no network calls and never print secrets."""

import json
from decimal import Decimal

from wasel_runtime.geography.cli import main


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


def test_invalid_settings_fail_without_echoing_values(tmp_path, capsys):
    settings = tmp_path / "geography.toml"
    settings.write_text('dataset = "secret-customer-data"\n')
    assert main(["--settings", str(settings), "config-check"]) == 1
    assert "secret-customer-data" not in capsys.readouterr().err
