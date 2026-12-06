#!/usr/bin/env bash
# One-command update of the hosted playground (docs/hosting.md). Run from the app repository:
#
#   scripts/deploy-azure.sh wasel@<name>.<region>.cloudapp.azure.com          # deploy HEAD
#   scripts/deploy-azure.sh wasel@<host> --ref <commit>                       # deploy or roll back to a commit
#   scripts/deploy-azure.sh wasel@<host> --first                              # first time: also write the VM's .env
#
# It sends the committed files of that commit (never uncommitted edits or local data), backs up
# the databases, rebuilds and restarts the service, and waits until the site answers. The data
# stays in a Docker volume on the VM, so an update keeps every shop, case and message.
set -euo pipefail

target="${1:?Usage: scripts/deploy-azure.sh <user@host> [--ref <commit>] [--first]}"
shift
ref="HEAD"
first=false
while [ $# -gt 0 ]; do
  case "$1" in
    --ref) ref="${2:?--ref needs a commit}"; shift 2 ;;
    --first) first=true; shift ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

commit="$(git rev-parse --verify "$ref^{commit}")"
short="${commit:0:7}"
domain="${target#*@}"
remote="~/wasel"

if [ "$first" = true ]; then
  # Copy only the model and tracing keys from the local .env; make fresh secrets for the rest.
  [ -f .env ] || { echo "No .env here; copy .env.example and set OPENROUTER_API_KEY first." >&2; exit 1; }
  key_lines="$(grep -E '^(OPENROUTER_API_KEY|LANGFUSE_PUBLIC_KEY|LANGFUSE_SECRET_KEY|LANGFUSE_HOST)=' .env || true)"
  echo "$key_lines" | grep -q '^OPENROUTER_API_KEY=.' || { echo "OPENROUTER_API_KEY is empty in .env" >&2; exit 1; }
  {
    echo "$key_lines"
    echo "WASEL_CHANNEL_SECRET=$(openssl rand -hex 24)"
    echo "WASEL_SESSION_SECRET=$(openssl rand -hex 32)"
    echo "WASEL_DOMAIN=$domain"
    echo "WASEL_STAFF_ACCOUNTS="
  } | ssh "$target" "umask 077 && mkdir -p $remote && test ! -e $remote/.env && cat > $remote/.env" \
    || { echo "The VM already has ~/wasel/.env; edit it there instead." >&2; exit 1; }
  echo "Wrote ~/wasel/.env on the VM (secrets not shown)."
fi

echo "Deploying $short to $domain"
git archive --format=tar "$commit" | ssh "$target" "
  set -euo pipefail
  cd $remote
  test -f .env || { echo 'No ~/wasel/.env on the VM; run with --first' >&2; exit 1; }
  rm -rf releases/$short && mkdir -p releases/$short && tar -x -C releases/$short
  if docker compose -p wasel ps --status running --services 2>/dev/null | grep -qx wasel; then
    stamp=\$(date -u +%Y%m%dT%H%M%SZ)
    docker compose -p wasel exec -T wasel python -m wasel_runtime --settings /app/deploy/playground.toml \
      db-backup --output-dir /data/backups/\$stamp-before-$short >/dev/null
    echo \"Backed up the databases to /data/backups/\$stamp-before-$short\"
  fi
  ln -sfn releases/$short app
  sed -i '/^WASEL_COMMIT=/d' .env && echo 'WASEL_COMMIT=$commit' >> .env
  docker compose -p wasel --env-file .env -f app/deploy/azure/compose.yml up -d --build --remove-orphans
  docker image prune -f >/dev/null
  ls -1t releases | tail -n +6 | xargs -r -I{} rm -rf releases/{}
"

# Up means the app's worker runs and sign-in answers. `/health` itself may answer 503 only because
# the server's own model key is off by design (graders bring theirs; owner, 2026-12-04).
for _ in $(seq 1 60); do
  if curl -sS "https://$domain/health" 2>/dev/null | grep -q '"worker_running": *true' \
    && test "$(curl -s -o /dev/null -w '%{http_code}' "https://$domain/sign-in")" = 200; then
    echo "Live: https://$domain (commit $short)"
    exit 0
  fi
  sleep 5
done
echo "The site did not answer within 5 minutes; check: ssh $target 'docker compose -p wasel logs --tail 50'" >&2
exit 1
