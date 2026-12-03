"""The README demo settings stay usable and keep their own usage records."""

import tomllib
from pathlib import Path

import pytest

from wasel_runtime.geography.settings import load_geo_settings
from wasel_runtime.settings import load_settings

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
PATH_KEYS = ("usage_ledger", "diagnostics_file")


def test_demo_runs_pickup_and_coordination_in_its_own_folder():
    settings = load_settings(EXAMPLES / "demo.toml")
    demo = (EXAMPLES.parent / "data" / "demo").resolve()

    assert settings.mode == "simulator"
    assert settings.coordination_memory == "points"  # AV1
    assert settings.application_database.parent == demo
    assert settings.usage_directory == demo / "usage"
    assert settings.service.pickup_model_settings == (EXAMPLES / "demo-pickup.toml").resolve()
    assert (
        settings.service.coordination_model_settings
        == (EXAMPLES / "demo-coordination.toml").resolve()
    )
    for _role, path in settings.agent_model_files():
        model = load_geo_settings(path)
        assert model.usage_ledger.parent.resolve() == demo / "usage"
        assert model.diagnostics_file.parent.resolve() == demo / "logs"


@pytest.mark.parametrize(
    "name", ["examples/demo.toml", "examples/whatsapp-test.toml", "deploy/service.toml"]
)
def test_every_running_setup_plays_the_points_design(name):
    values = tomllib.loads((EXAMPLES.parent / name).read_text(encoding="utf-8"))
    assert values["coordination_memory"] == "points"


@pytest.mark.parametrize(
    ("name", "module", "factory"),
    [
        ("deploy/playground.toml", "case_agent_model", "live_case_coordinator"),
        ("deploy/service.toml", "coordination_agent", "live_coordinator"),
    ],
)
def test_service_builds_the_configured_coordinator(name, module, factory, monkeypatch):
    from unittest.mock import Mock

    from wasel_runtime.serve import coordinator_factory

    settings = load_settings(EXAMPLES.parent / name)
    build = Mock()
    monkeypatch.setattr(f"wasel_runtime.{module}.{factory}", build)
    store, messaging, company, policy, clock = (object() for _ in range(5))
    result = coordinator_factory(settings)(store, messaging, company, policy, clock)
    assert result is build.return_value
    build.assert_called_once_with(
        store,
        messaging,
        company,
        policy,
        settings.service.coordination_model_settings,
        actor_reference=settings.service.coordination_actor,
        clock=clock,
        allow_missing_key=settings.service.sign_in is not None,
    )


def test_the_scorecard_saves_and_plays_with_the_demo_settings_by_default():
    from wasel_runtime.evaluation.__main__ import parser

    args = parser().parse_args(["run", "--live"])
    assert args.settings == args.simulator_settings == Path("examples/demo.toml")


def test_the_local_demo_command_selects_the_case_agent(monkeypatch):
    from unittest.mock import Mock

    from wasel_runtime.__main__ import main

    serve = Mock(return_value=0)
    monkeypatch.setattr("wasel_runtime.serve.serve", serve)
    demo = EXAMPLES / "demo.toml"
    assert main(["--settings", str(demo), "serve", "--coordination-design", "case-agent"]) == 0
    settings = serve.call_args.args[0]
    assert settings.service.coordination_design == "case-agent"
    assert settings.service.coordination_model_settings == EXAMPLES / "demo-coordination.toml"
    assert main(["--settings", str(demo), "serve"]) == 0
    assert serve.call_args.args[0].service.coordination_design == "investigator"


@pytest.mark.parametrize(
    ("copy", "original"),
    [
        ("demo-coordination.toml", "coordination-decision.toml"),
        ("demo-pickup.toml", "pickup-luna.toml"),
    ],
)
def test_demo_model_settings_match_the_originals_except_their_paths(copy, original):
    def without_paths(name):
        values = tomllib.loads((EXAMPLES / name).read_text(encoding="utf-8"))
        return {key: value for key, value in values.items() if key not in PATH_KEYS}

    assert without_paths(copy) == without_paths(original), (
        f"examples/{original} changed: make the same change in examples/{copy}"
    )
