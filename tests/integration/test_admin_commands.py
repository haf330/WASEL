from pathlib import Path

from wasel_runtime.__main__ import main


def test_setup_commands_and_duplicate_setup_failure(tmp_path, capsys):
    source = Path("examples/simulator.toml").read_text()
    for name in ("accounts", "scenarios", "geography"):
        (tmp_path / f"{name}.json").write_text(Path(f"examples/{name}.json").read_text())
    source = source.replace("../data/wasel.sqlite3", "wasel.sqlite3")
    source = source.replace("../data/simulator.sqlite3", "simulator.sqlite3")
    config = tmp_path / "settings.toml"
    config.write_text(source)
    args = ["--settings", str(config)]
    assert main(args + ["config-check"]) == 0
    assert not (tmp_path / "wasel.sqlite3").exists()
    assert main(args + ["db-init"]) == 0
    assert main(args + ["db-upgrade"]) == 0
    assert main(args + ["db-init"]) == 1
    assert "error" in capsys.readouterr().err


def test_simulator_admin_commands_are_separate_from_application(tmp_path, capsys):
    from wasel_core.memory.database import SQLiteDatabase

    source = Path("examples/simulator.toml").read_text()
    for name in ("accounts", "scenarios", "geography"):
        (tmp_path / f"{name}.json").write_text(Path(f"examples/{name}.json").read_text())
    source = source.replace("../data/wasel.sqlite3", "wasel.sqlite3").replace(
        "../data/simulator.sqlite3", "company.sqlite3"
    )
    config = tmp_path / "settings.toml"
    config.write_text(source)
    args = ["--settings", str(config)]
    assert main(args + ["db-init"]) == 0
    assert main(args + ["sim-scenarios"]) == 0
    assert main(args + ["sim-init"]) == 0
    assert main(args + ["sim-advance", "--seconds", "60"]) == 0
    assert (
        main(
            args
            + [
                "sim-permissions",
                "--actor",
                "fixture-merchant-actor",
                "--merchants",
                "--no-enabled",
            ]
        )
        == 0
    )
    assert main(args + ["sim-reset"]) == 0
    SQLiteDatabase(tmp_path / "wasel.sqlite3", dataset="synthetic")
    assert "simulator" in capsys.readouterr().out
