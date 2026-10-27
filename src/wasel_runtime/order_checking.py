"""Runnable invented-data composition; no geographic inference or live services."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from wasel_core.checking import OrderChecker
from wasel_core.domain.geo import GeoResolution
from wasel_core.domain.order_checking import OrderCheckRequest
from wasel_runtime.settings import RuntimeSettings, load_settings
from wasel_runtime.simulator.client import SimulatorHTTPClient
from wasel_runtime.simulator.http import make_server
from wasel_runtime.simulator.state import SimulatorState


class SuppliedSyntheticGeography:
    """Replay one supplied report; deliberately performs no address reasoning."""

    def __init__(self, report: GeoResolution):
        self.report = report

    async def resolve_geography(self, request):
        return self.report


def demonstrate(request, report, settings, *, scenario=None):
    """Use fresh temporary simulator state and real loopback company transport."""
    settings.require_simulator()
    with TemporaryDirectory(prefix="wasel-order-checking-") as temporary:
        isolated = RuntimeSettings.model_validate(
            settings.model_dump()
            | {
                "simulator_database": Path(temporary) / "company.sqlite3",
                "application_database": Path(temporary) / "unused.sqlite3",
                "port": 0,
            }
        )
        SimulatorState.initialize(isolated.simulator_database)
        server = make_server(isolated)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            host = f"[{isolated.host}]" if ":" in isolated.host else isolated.host
            checker = OrderChecker(
                SuppliedSyntheticGeography(report),
                SimulatorHTTPClient(f"http://{host}:{server.server_port}", scenario=scenario),
            )
            result = asyncio.run(checker.check_order(request))
            return {
                "simulated": True,
                "geography_source": "supplied synthetic report; no reasoning performed",
                "company_checks_owner": result.request.company_checks_owner,
                "blocks_submission": result.blocks_submission,
                "needs_operations_review": result.needs_operations_review,
                "matches_request": result.matches_request(request),
                "result": result.model_dump(mode="json"),
            }
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--geography-report", type=Path, required=True)
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--scenario")
    args = parser.parse_args(argv)
    try:
        request = OrderCheckRequest.model_validate_json(args.request.read_text(encoding="utf-8"))
        report = GeoResolution.model_validate_json(
            args.geography_report.read_text(encoding="utf-8")
        )
        output = demonstrate(request, report, load_settings(args.settings), scenario=args.scenario)
    except (ValueError, OSError):
        print(json.dumps({"simulated": True, "error": "Invalid synthetic demonstration input"}))
        return 2
    print(json.dumps(output, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
