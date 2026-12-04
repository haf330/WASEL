# Release tests

Browser and load tests run against the built runtime image. GitHub runs them for relevant
pull requests targeting main (not on pushes, owner 2026-12-04). Start **Browser and load checks** from the
Actions tab for a manual run. Release calls the same workflow and requires it to pass
before deployment. The container receives only synthetic keys, and
`simulated_serve.py` keeps every model call inside the process.

```sh
docker build -t wasel:runtime .
export STAFF_PASSWORD=$(openssl rand -hex 16) CHANNEL_SECRET=$(openssl rand -hex 16)
release/start.sh wasel:runtime 18790          # prints http://127.0.0.1:18790
uv run --no-project --with playwright==1.65.3 playwright install --only-shell chromium
BASE_URL=http://127.0.0.1:18790 uv run --no-project --with playwright==1.65.3 python release/browser_test.py --screenshots shots
BASE_URL=http://127.0.0.1:18790 uv run --no-project --with httpx python release/load_test.py
WASEL_RELEASE_REJECT_DEMO_KEY=1 release/start.sh wasel:runtime 18790
BASE_URL=http://127.0.0.1:18790 uv run --no-project --with playwright==1.65.3 python release/browser_test.py --grader-key-fallback --screenshots shots
docker rm -f wasel-release-test
```

- `simulated_serve.py`: starts the service with the hosted settings (`deploy/playground.toml`);
  the order model and readiness use synthetic keys. The case agent and reply router run on their
  real code with an HTTP transport that answers "provider unavailable" inside the container.
- `start.sh`: runs the image with a throwaway staff account and channel secret.
- `browser_test.py`: sign-in, operations, a playground story opening a case, the case page, the
  staff test chat and phone width. In fallback mode, a grader completes an order-chat turn with a
  pasted fixture key while health reports the demo key rejected. A separate browser session hits
  the simulated model failure with its own default key. The test fails on any page script error.
- `load_test.py`: pages and the incoming-message webhook at modest concurrency; fails on an
  unexpected answer or a p95 above 2 seconds.
