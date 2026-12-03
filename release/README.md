# Release tests

Browser and load tests for a release candidate, run by `.github/workflows/release.yml` against
the built runtime image (docs/release.md). Nothing here can make a paid call: the container gets
no model key, and `simulated_serve.py` keeps every model call inside the process.

```sh
docker build -t wasel:runtime .
export STAFF_PASSWORD=$(openssl rand -hex 16) CHANNEL_SECRET=$(openssl rand -hex 16)
release/start.sh wasel:runtime 18790          # prints http://127.0.0.1:18790
uv run --no-project --with playwright==1.65.3 playwright install --only-shell chromium
BASE_URL=http://127.0.0.1:18790 uv run --no-project --with playwright==1.65.3 python release/browser_test.py --screenshots shots
BASE_URL=http://127.0.0.1:18790 uv run --no-project --with httpx python release/load_test.py
docker rm -f wasel-release-test
```

- `simulated_serve.py`: starts the service with the hosted settings (`deploy/playground.toml`);
  the order model is a stand-in, and the case agent and reply router run on their real code with
  an HTTP transport that answers "provider unavailable" without leaving the container.
- `start.sh`: runs the image with a throwaway staff account and channel secret.
- `browser_test.py`: sign-in, operations, a playground story opening a case, the case page, the
  staff test chat, phone width; fails on any script error.
- `load_test.py`: pages and the incoming-message webhook at modest concurrency; fails on an
  unexpected answer or a p95 above 2 seconds.
