#!/usr/bin/env bash
# Thin wrapper around the official RAGFlow Compose release + our overlay.
#   scripts/stack.sh up|down|ps|logs [service]|config
# Env: RAGFLOW_STACK_DIR (default ~/research-library-stack; holds the pinned vendor checkout ragflow/)
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
stack="${RAGFLOW_STACK_DIR:-$HOME/research-library-stack}"  # must be traversable by the docker daemon (root-squashed NFS homes: not under a 0700 dir)
rf="$stack/ragflow/docker"
envfile="$here/compose/ragflow.env"
secrets="${RESEARCH_LIBRARY_SECRETS:-$HOME/.config/research-library/secrets.env}"
export LIB_REPO_DIR="$here" LIB_STACK_DIR="$stack" LIB_UID="$(id -u)" LIB_GID="$(id -g)"
[ -f "$envfile" ] || { echo "missing $envfile (copy compose/ragflow.env.example)" >&2; exit 2; }
[ -d "$rf" ] || { echo "missing RAGFlow checkout at $rf" >&2; exit 2; }
dc=(docker compose -p research-library-ragflow --project-directory "$rf"
    --env-file "$rf/.env" --env-file "$envfile" --env-file "$secrets"
    -f "$rf/docker-compose.yml" -f "$here/compose/docker-compose.override.yml")
cmd="${1:-ps}"; shift || true
case "$cmd" in
  up)     "${dc[@]}" up -d "$@" ;;
  down)   "${dc[@]}" down "$@" ;;
  ps)     "${dc[@]}" ps "$@" ;;
  logs)   "${dc[@]}" logs --tail=200 "$@" ;;
  config) "${dc[@]}" config "$@" ;;
  *) echo "usage: $0 up|down|ps|logs|config" >&2; exit 2 ;;
esac
