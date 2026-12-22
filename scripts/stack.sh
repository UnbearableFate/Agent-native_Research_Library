#!/usr/bin/env bash
# Thin wrapper around the official RAGFlow Compose release + our overlay.
#   scripts/stack.sh init|freeze-embedding|up|down|ps|logs [service]|config
# Env: RAGFLOW_STACK_DIR (default ~/research-library-stack; holds the pinned vendor checkout ragflow/)
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
stack="${RAGFLOW_STACK_DIR:-$HOME/research-library-stack}"  # must be traversable by the docker daemon (root-squashed NFS homes: not under a 0700 dir)
rf="$stack/ragflow/docker"
envfile="$here/compose/ragflow.env"
secrets="${RESEARCH_LIBRARY_SECRETS:-$HOME/.config/research-library/secrets.env}"
RAGFLOW_TAG="v1.1.0"
RAGFLOW_COMMIT="43ee1ef65c11b15f6979c7a487fed7cc47a3da98"   # the tested release; verified after clone

init() {
  # Idempotent: pinned vendor checkout, data dirs, random service secrets (never overwritten).
  mkdir -p "$stack"/{models,mineru-home,mineru-work/uploads,mineru-work/home} "$(dirname "$secrets")"
  chmod a+rwx "$stack/mineru-work" "$stack/mineru-work/uploads" "$stack/mineru-work/home"
  chmod a+rx "$stack" "$stack/models" "$stack/mineru-home"
  if [ ! -d "$stack/ragflow/.git" ]; then
    git clone --quiet --depth 1 --branch "$RAGFLOW_TAG" https://github.com/infiniflow/ragflow.git "$stack/ragflow"
  fi
  got="$(git -C "$stack/ragflow" rev-parse HEAD)"
  [ "$got" = "$RAGFLOW_COMMIT" ] || { echo "RAGFlow checkout is $got, tested commit is $RAGFLOW_COMMIT" >&2; exit 3; }
  mkdir -p "$stack/ragflow/docker/ragflow-logs"; chmod a+rwx "$stack/ragflow/docker/ragflow-logs"
  touch "$secrets"; chmod 600 "$secrets"
  for k in EMBED_API_KEY MINERU_API_KEY; do
    grep -q "^$k=" "$secrets" || echo "$k=$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')" >> "$secrets"
  done
  if [ ! -f "$envfile" ]; then
    sed "s/^LIB_ADMIN_PASSWORD=.*/LIB_ADMIN_PASSWORD=$(python3 -c 'import secrets;print(secrets.token_urlsafe(18))')/" \
      "$here/compose/ragflow.env.example" > "$envfile"; chmod 600 "$envfile"
  fi
  echo "init ok: $stack (secrets: $secrets)"
}

freeze_embedding() {
  # Copy the adapter source out of the development tree, so later edits cannot change what the
  # running embedding container serves. Re-run deliberately after reviewing an adapter change;
  # then restart the embedding service and check `research-library doctor` (golden vectors).
  local dst="$stack/embedding-src/agent_native_research_library"
  mkdir -p "$dst/embedding" "$stack/embedding-golden"
  : > "$dst/__init__.py"
  cp "$here"/src/agent_native_research_library/embedding/*.py "$dst/embedding/"
  chmod -R a+rX "$stack/embedding-src"; chmod 755 "$stack/embedding-golden"
  echo "frozen adapter source in $stack/embedding-src (running code identifies itself in"
  echo "/healthz runtime.source_digest; 'research-library doctor' shows it next to the golden check)"
}

# The golden directory is writable by the container only on the one deliberate first start.
if [ "${LIB_EMBED_GOLDEN_WRITE:-0}" = "1" ]; then export LIB_EMBED_GOLDEN_MODE=rw; fi
export LIB_REPO_DIR="$here" LIB_STACK_DIR="$stack" LIB_UID="$(id -u)" LIB_GID="$(id -g)"
if [ "${1:-}" = "init" ]; then init; exit 0; fi
if [ "${1:-}" = "freeze-embedding" ]; then freeze_embedding; exit 0; fi
[ -f "$envfile" ] || { echo "missing $envfile (copy compose/ragflow.env.example)" >&2; exit 2; }
[ -d "$rf" ] || { echo "missing RAGFlow checkout at $rf" >&2; exit 2; }
dc=(docker compose -p research-library-ragflow --project-directory "$rf"
    --env-file "$rf/.env" --env-file "$envfile" --env-file "$secrets"
    -f "$rf/docker-compose.yml" -f "$here/compose/docker-compose.override.yml")
# The portable WSL stack shares the same service names, internal ports and API keys.
source "$here/scripts/accelerator.sh"
accelerator=$(anrl_accelerator "$envfile")
if [[ $accelerator == rocm-wsl ]]; then
  dc+=(-f "$here/compose/docker-compose.rocm-wsl.yml")
fi
cmd="${1:-ps}"; shift || true
case "$cmd" in
  up)     "${dc[@]}" up -d "$@" ;;
  down)   "${dc[@]}" down "$@" ;;
  ps)     "${dc[@]}" ps "$@" ;;
  logs)   "${dc[@]}" logs --tail=200 "$@" ;;
  config) "${dc[@]}" config "$@" ;;
  *) echo "usage: $0 init|freeze-embedding|up|down|ps|logs|config" >&2; exit 2 ;;
esac
