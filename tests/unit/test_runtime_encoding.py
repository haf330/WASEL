"""Preserve synthetic Arabic settings and admin results on legacy Windows systems."""

import io
import json
from pathlib import Path

import pytest

from wasel_runtime.__main__ import main
from wasel_runtime.settings import FilePolicy, load_settings
from wasel_runtime.simulator.fixtures import load_catalogs

ARABIC = "بيروت"


@pytest.fixture
def legacy_file_encoding(monkeypatch):
    original_open = Path.open

    def legacy_open(self, mode="r", buffering=-1, encoding=None, errors=None, newline=None):
        if "b" not in mode and encoding in (None, "locale"):
            encoding = "cp1252"
        return original_open(self, mode, buffering, encoding, errors, newline)

    monkeypatch.setattr(Path, "open", legacy_open)


def write_settings(tmp_path, boundary, *, ascii_json=False):
    source = Path("examples/simulator.toml").read_text(encoding="utf-8")
    if boundary == "settings":
        source = source.replace(
            'company_reference = "fixture-company"', f'company_reference = "{ARABIC}"'
        )
    config = tmp_path / "settings.toml"
    config.write_text(source, encoding="utf-8")
    for name in ("accounts", "scenarios", "geography"):
        data = json.loads(Path(f"examples/{name}.json").read_text(encoding="utf-8"))
        if boundary == name:
            if name == "accounts":
                data["merchants"][0]["display_name"] = ARABIC
            elif name == "scenarios":
                data["scenarios"][0]["description"] = ARABIC
            else:
                data["areas"][0]["name"] = ARABIC
        (tmp_path / f"{name}.json").write_text(
            json.dumps(data, ensure_ascii=ascii_json), encoding="utf-8"
        )
    return config


@pytest.mark.parametrize("boundary", ["settings", "geography", "accounts", "scenarios"])
def test_runtime_files_preserve_arabic(tmp_path, boundary, legacy_file_encoding):
    config = write_settings(tmp_path, boundary)
    settings = load_settings(config)
    if boundary == "settings":
        value = settings.company_reference
    elif boundary == "geography":
        value = FilePolicy(settings).get_policy().geography.areas[0].name
    elif boundary == "accounts":
        value = load_catalogs(settings)[0].merchants[0].display_name
    else:
        value = load_catalogs(settings)[1].scenarios[0].description
    assert value == ARABIC


def test_admin_console_preserves_arabic_without_reporting_failure(tmp_path, monkeypatch, capsys):
    # Escape fixture JSON to isolate console output from file-decoding behavior.
    config = write_settings(tmp_path, "scenarios", ascii_json=True)
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="cp1252")
    with monkeypatch.context() as console:
        console.setattr("sys.stdout", stream)
        code = main(["--settings", str(config), "sim-scenarios"])
        stream.flush()
    assert code == 0
    assert json.loads(buffer.getvalue())["scenarios"][0]["description"] == ARABIC
    assert capsys.readouterr().err == ""
