"""Only chosen runs go to Langfuse (owner, 2026-11-29: stay on the free plan)."""

import tomllib
from pathlib import Path

from wasel_runtime.evaluation import play
from wasel_runtime.settings import ServiceSettings

APP = Path(__file__).resolve().parents[2]
KEYS = {"LANGFUSE_PUBLIC_KEY": "pk-lf-test", "LANGFUSE_SECRET_KEY": "sk-lf-test"}


def test_a_play_sends_to_langfuse_only_when_the_run_asks(tmp_path, monkeypatch):
    for name, value in KEYS.items():
        monkeypatch.setenv(name, value)
    quiet = play.tracer(tmp_path / "a", "story")
    try:
        assert quiet.sender is None
    finally:
        quiet.stop()
    chosen = play.tracer(tmp_path / "b", "story", langfuse=True)
    try:
        assert chosen.sender is not None
    finally:
        chosen.stop()


def test_a_run_carries_the_switch_to_each_try():
    from wasel_runtime.evaluation.__main__ import parser

    args = parser().parse_args(["run", "--live", "--langfuse"])
    assert args.langfuse is True
    assert parser().parse_args(["run", "--live"]).langfuse is False


def test_the_service_sends_only_where_its_settings_say_so():
    assert ServiceSettings.model_fields["tracing_langfuse"].default is False
    for name in ("service.toml", "playground.toml"):
        hosted = tomllib.loads((APP / "deploy" / name).read_text(encoding="utf-8"))
        assert hosted["service"]["tracing_langfuse"] is True, name
