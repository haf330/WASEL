#!/usr/bin/env bash
# Start the built runtime image with simulated models for the release's browser and load tests
# (release/README.md). No model key reaches the container, so nothing here can make a paid call.
#
#   STAFF_PASSWORD=<random> CHANNEL_SECRET=<random> release/start.sh [image] [port]
#
# Uses the hosted settings (deploy/playground.toml: sign-in on, test chat, background company).
# Prints the address; stop with: docker rm -f wasel-release-test
set -euo pipefail

image="${1:-wasel:runtime}"
port="${2:-18790}"
name="wasel-release-test"
here="$(cd "$(dirname "$0")" && pwd)"
: "${STAFF_PASSWORD:?Set STAFF_PASSWORD (a throwaway password for the test staff account)}"
: "${CHANNEL_SECRET:?Set CHANNEL_SECRET (16+ characters; the load test posts messages with it)}"
expected_health=200
if [[ "${WASEL_RELEASE_REJECT_DEMO_KEY:-0}" == "1" ]]; then
  expected_health=503
fi

hash="$(docker run --rm -e PW="$STAFF_PASSWORD" "$image" \
  python -c 'import os; from wasel_runtime.access import hash_password; print(hash_password(os.environ["PW"]))')"
docker rm -f "$name" >/dev/null 2>&1 || true
docker run -d --name "$name" \
  -p "127.0.0.1:${port}:8780" \
  -v "$here:/release:ro" \
  -e WASEL_CHANNEL_SECRET="$CHANNEL_SECRET" \
  -e WASEL_SESSION_SECRET="$(openssl rand -hex 32)" \
  -e WASEL_STAFF_ACCOUNTS="release-staff=$hash" \
  -e WASEL_PUBLIC_HOSTS=localhost \
  -e WASEL_COMMIT="${WASEL_COMMIT:-release-test}" \
  -e WASEL_RELEASE_REJECT_DEMO_KEY \
  "$image" \
  python /release/simulated_serve.py --settings /app/deploy/playground.toml \
  serve --auto-init --host 0.0.0.0 --port 8780 >/dev/null

for _ in $(seq 1 60); do
  health="$(curl -s -w '%{http_code}' "http://127.0.0.1:${port}/health" || true)"
  if [[ "$health" == *"$expected_health" ]] &&
     { [[ "$expected_health" == 200 ]] || [[ "$health" == *'"openrouter":"key_rejected"'* ]]; }; then
    echo "http://127.0.0.1:${port}"
    exit 0
  fi
  sleep 1
done
echo "The test container did not answer within 60 seconds:" >&2
docker logs --tail 40 "$name" >&2
exit 1
