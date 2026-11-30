"""Course baselines played on the same stories as the case agent (owner, 2026-11-30).

- `manager-first` (baseline A): today's practice in plain code; see `manager_first.py`.
- `simple` (baseline B): the case agent's loop, tools and code limits with one short page of
  instructions (`simple.md`) instead of the charter and its guides, and no second reader.
"""

from pathlib import Path

from wasel_core.coordination.baselines.manager_first import ManagerFirstWake

SIMPLE = (Path(__file__).parent / "simple.md").read_text(encoding="utf-8").strip()
BASELINES = ("manager-first", "simple")

__all__ = ["BASELINES", "SIMPLE", "ManagerFirstWake"]
