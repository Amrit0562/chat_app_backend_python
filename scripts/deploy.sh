#!/usr/bin/env bash
set -euo pipefail

if [ -z "${CHAT_IMAGE:-}" ]; then
  echo "CHAT_IMAGE is required."
  exit 1
fi
if [ ! -f .env ]; then
  echo "Missing $(pwd)/.env. Create it on the server. Deploys do not overwrite it."
  exit 1
fi

if command docker info >/dev/null 2>&1; then
  docker_cmd=(docker)
elif sudo -n docker info >/dev/null 2>&1; then
  docker_cmd=(sudo -n docker)
else
  echo "The deploy user cannot run docker. Add the user to the docker group, or allow passwordless sudo for docker."
  exit 1
fi

echo "$GHCR_TOKEN" | "${docker_cmd[@]}" login ghcr.io -u "$GHCR_USER" --password-stdin
export CHAT_IMAGE
"${docker_cmd[@]}" compose pull
echo "Applying the database schema from this release."
"${docker_cmd[@]}" compose run --rm --no-deps -T api python -m app.db.upgrade
"${docker_cmd[@]}" compose up -d --remove-orphans
"${docker_cmd[@]}" logout ghcr.io

host_port=$(grep -E '^HOST_PORT=' .env | tail -1 | cut -d= -f2- | tr -d '\r"' || true)
host_port=${host_port:-8000}

for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${host_port}/health" >/dev/null; then
    echo "Healthy on 127.0.0.1:${host_port}"
    exit 0
  fi
  sleep 2
done

echo "The new container did not become healthy."
"${docker_cmd[@]}" compose logs --tail=50
exit 1
