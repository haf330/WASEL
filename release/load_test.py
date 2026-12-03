"""A light load test for a release candidate, against the container `release/start.sh` started.

    BASE_URL=http://127.0.0.1:18790 CHANNEL_SECRET=... STAFF_PASSWORD=... \\
        uv run python release/load_test.py [--rounds 40] [--concurrency 10] [--p95 2.0]

Sends a modest mix at a fixed concurrency: health, the sign-in page, the operations page and the
playground as a signed-in staff member, and incoming messages on the channel webhook (from a
sender the service does not know, so no model is ever asked). Passes when every request gets its
expected answer and the 95th percentile of each kind stays under `--p95` seconds.
"""

import argparse
import asyncio
import os
import statistics
import sys
import time
import uuid

import httpx

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:18790").rstrip("/")


def p95(values: list[float]) -> float:
    if len(values) < 2:
        return values[0] if values else 0.0
    return statistics.quantiles(values, n=20, method="inclusive")[18]


async def main_async(args) -> int:
    secret = os.environ.get("CHANNEL_SECRET", "")
    password = os.environ.get("STAFF_PASSWORD", "")
    if len(secret) < 16 or not password:
        raise SystemExit("Set CHANNEL_SECRET and STAFF_PASSWORD (as given to release/start.sh).")
    async with httpx.AsyncClient(base_url=BASE, timeout=30, follow_redirects=False) as client:
        signed = await client.post(
            "/sign-in",
            data={"name": "release-staff", "password": password, "next": "/operations"},
        )
        if signed.status_code != 303 or not client.cookies:
            raise SystemExit(f"Could not sign in for the load test ({signed.status_code}).")
        page = {"Accept": "text/html"}

        def message():
            return client.post(
                "/channel/events",
                headers={"X-Wasel-Secret": secret},
                json={
                    "sender": "load-test-unknown",
                    "message_id": f"load-{uuid.uuid4()}",
                    "kind": "text",
                    "text": "hello",
                },
            )

        kinds = {
            "health": (lambda: client.get("/health"), {200}),
            "sign-in page": (lambda: client.get("/sign-in", headers=page), {200}),
            "operations": (lambda: client.get("/operations", headers=page), {200}),
            "playground": (lambda: client.get("/operations/playground", headers=page), {200}),
            "webhook message": (message, {200}),
        }
        times: dict[str, list[float]] = {k: [] for k in kinds}
        errors: list[str] = []
        gate = asyncio.Semaphore(args.concurrency)

        async def one(kind: str) -> None:
            send, expected = kinds[kind]
            async with gate:
                started = time.perf_counter()
                try:
                    response = await send()
                    status = response.status_code
                except httpx.HTTPError as error:
                    status = f"{type(error).__name__}"
                times[kind].append(time.perf_counter() - started)
                if status not in expected:
                    errors.append(f"{kind}: {status}")

        started = time.perf_counter()
        await asyncio.gather(*(one(k) for _ in range(args.rounds) for k in kinds))
        took = time.perf_counter() - started
    total = sum(len(v) for v in times.values())
    print(f"{total} requests in {took:.1f} s at concurrency {args.concurrency}:")
    slow = []
    for kind, values in times.items():
        high = p95(values)
        print(
            f"  {kind:16} p95 {high * 1000:6.0f} ms  "
            f"median {statistics.median(values) * 1000:5.0f} ms"
        )
        if high > args.p95:
            slow.append(f"{kind} p95 {high:.2f} s")
    if errors:
        print(f"{len(errors)} unexpected answers, e.g. {', '.join(errors[:5])}")
    if slow:
        print(f"Slower than {args.p95} s at the 95th percentile: {', '.join(slow)}")
    if errors or slow:
        return 1
    print("Load test passed.")
    return 0


def main() -> int:
    cli = argparse.ArgumentParser()
    cli.add_argument("--rounds", type=int, default=40, help="requests of each kind")
    cli.add_argument("--concurrency", type=int, default=10)
    cli.add_argument("--p95", type=float, default=2.0, help="seconds")
    return asyncio.run(main_async(cli.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
