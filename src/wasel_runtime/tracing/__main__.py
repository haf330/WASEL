"""Read the local span store.

python -m wasel_runtime.tracing recent --store PATH [--failed] [--limit N]
python -m wasel_runtime.tracing show TRACE_ID --store PATH
"""

import argparse
from datetime import UTC, datetime
from pathlib import Path

from wasel_runtime.tracing.store import SpanStore, tree_text


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m wasel_runtime.tracing")
    commands = parser.add_subparsers(dest="command", required=True)
    recent = commands.add_parser("recent", help="The latest traces, newest first")
    recent.add_argument("--store", type=Path, required=True)
    recent.add_argument("--failed", action="store_true", help="Only traces with a failed step")
    recent.add_argument("--limit", type=int, default=20)
    show = commands.add_parser("show", help="One trace as a timed tree, first cause on top")
    show.add_argument("trace_id")
    show.add_argument("--store", type=Path, required=True)
    args = parser.parse_args(argv)
    if not args.store.is_file():
        print(f"No span store at {args.store}.")
        return 1
    store = SpanStore(args.store)
    if args.command == "show":
        print(tree_text(store.trace(args.trace_id)))
        return 0
    for span in store.recent(args.limit, failed_only=args.failed):
        at = datetime.fromtimestamp(span["start_ns"] / 1e9, UTC).strftime("%Y-%m-%d %H:%M:%S")
        took = (span["end_ns"] - span["start_ns"]) / 1e6
        print(f"{span['trace_id']}  {at}  {span['name']}  {took:.0f} ms  {span['result']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
