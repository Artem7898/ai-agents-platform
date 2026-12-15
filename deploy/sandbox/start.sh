#!/bin/sh
# Launch a fresh, ephemeral lab. Never load the application's .env file.
set -eu
cd "$(dirname "$0")/../.."
compose() {
    docker compose --project-name agentops-browser-sandbox --env-file /dev/null -f deploy/sandbox/compose.yaml "$@"
}
if [ -n "$(compose ps -q sandbox-db)" ]; then
    echo "A sandbox is already running. Stop it before starting a new exercise." >&2
    exit 1
fi
SANDBOX_DB_PASSWORD=$(openssl rand -hex 32)
APP_RELEASE_SHA=$(git rev-parse --verify HEAD)
export SANDBOX_DB_PASSWORD APP_RELEASE_SHA
set -- docker build --tag agentops-browser-sandbox-web:latest
if [ -n "${SANDBOX_BUILD_CA:-}" ]; then
    set -- "$@" --secret "id=proxy_ca,src=$SANDBOX_BUILD_CA"
fi
# Build exactly the revision displayed by the lab, without local files.
git archive "$APP_RELEASE_SHA" | "$@" -
SANDBOX_UID=$(id -u)
SANDBOX_GID=$(id -g)
export SANDBOX_UID SANDBOX_GID
export SANDBOX_SCHEME=http
if [ "${SANDBOX_HTTPS:-0}" = 1 ]; then
    export SANDBOX_SCHEME=https
fi
APP_DEPLOYED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
export APP_DEPLOYED_AT
compose up --wait --no-build
address="http://127.0.0.1:${SANDBOX_PORT:-18086}/sandbox/"
curl --noproxy '*' --fail --silent --show-error --output /dev/null --max-time 5 \
    --retry 5 --retry-connrefused --retry-delay 1 "$address"
printf 'Browser sandbox listening at %s\n' "$address"
