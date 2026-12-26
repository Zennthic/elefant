#!/usr/bin/env bash
#
# Search the wiki and the memories of a stack running the PUBLISHED images.
#
# The unit suites mock Qdrant, the Stage's own search check is skipped while no
# token is configured, and a health check does not search. So a dependency bump
# that removed the client method every search calls passed the whole pipeline
# (#89). This starts a throwaway stack from the release's images, seeds it, and
# asks what an agent asks, through nginx and /mcp. Then it recreates every
# container, as an update does, and asks again.
#
# By hand, against any published release (needs docker with Compose v2, openssl):
#
#   bash .github/scripts/test-published-search.sh main-1234567
#
# Embeddings come from a stub in the client container, so the run needs no
# model and no key. The embedder is the slim image, which has no model of its
# own to hide behind when its settings do not arrive.
#
# macOS ships bash 3.2; keep this compatible with it.
set -euo pipefail

TAG="${1:?usage: test-published-search.sh <image tag, e.g. main-1234567>}"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PROJECT="${SEARCH_TEST_PROJECT:-elefant-searchtest-$$}"
CLIENT="$PROJECT-client"
CLIENT_IMAGE="${CI_IMAGE:-python:3.11.16-slim-trixie}"
IMAGES="ghcr.io/zennthic/elefant"
# `never` runs images that were built on this machine, to rehearse a change.
PULL="${SEARCH_TEST_PULL:-always}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/elefant-searchtest.XXXXXX")"

say() { printf '\n── %s\n' "$*"; }

compose() {
  docker compose --progress quiet -p "$PROJECT" --env-file "$WORK/.env" -f "$SRC/docker-compose.yml" "$@"
}

teardown() {
  local status=$?
  trap - EXIT
  if [ "$status" -ne 0 ]; then
    say "it failed: state and logs"
    compose ps --all || true
    compose logs --no-color --tail 60 embedder mcp editor nginx || true
  fi
  say "tearing down"
  docker rm -f "$CLIENT" >/dev/null 2>&1 || true
  compose down -v --remove-orphans --timeout 20 || true
  # The runner is never wiped, and every release has its own tags.
  if [ "$PULL" = "always" ]; then
    docker image ls --format '{{.Repository}}:{{.Tag}}' \
      | grep -E "^$IMAGES/[a-z-]+:$TAG(-slim)?\$" \
      | xargs docker image rm >/dev/null 2>&1 || true
  fi
  rm -rf "$WORK"
  exit "$status"
}
trap teardown EXIT

secret() { openssl rand -hex 24; }

# Ports on loopback only, clear of the Stage (8321) and docs-install.yml (18321).
cat > "$WORK/.env" <<ENV
ELEFANT_TAG=$TAG
EMBEDDER_IMAGE=$IMAGES/embedder:$TAG-slim
ELEFANT_MODE=multi-org
ELEFANT_PUBLIC_DOMAIN=elefant.example.com
PORT=127.0.0.1:18341
MCP_PORT=127.0.0.1:18342
ELEFANT_SESSION_SECRET=$(secret)
ELEFANT_INTERNAL_SERVICE_TOKEN=$(secret)
POSTGRES_PASSWORD=$(secret)
ELEFANT_S3_ACCESS_KEY=$(secret)
ELEFANT_S3_SECRET_KEY=$(secret)
ENV

client() { docker exec -e PYTHONUNBUFFERED=1 "$CLIENT" python /client.py "$1"; }

say "starting $TAG"
compose up -d --no-build --pull "$PULL"
docker run -d --name "$CLIENT" --network "${PROJECT}_internal" \
  --network-alias ci-embeddings \
  -v "$SRC/.github/scripts/published_search_client.py:/client.py:ro" \
  "$CLIENT_IMAGE" python /client.py embed >/dev/null

say "images under test"
for img in $(compose config --images | grep "^$IMAGES/" | sort -u); do
  echo "   $img  $(docker image inspect --format '{{join .RepoDigests " "}}' "$img")"
done

say "seeding a wiki and a memory"
client seed
say "searching"
client check

# An update recreates the editor and the embedder together. The embedder reads
# its settings from the editor, so it has to outlast the editor's start.
say "recreating every container, then searching again"
compose up -d --no-build --pull never --force-recreate
client check

say "search on $TAG: OK"
