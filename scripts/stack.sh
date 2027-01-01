#!/usr/bin/env bash
# Thin wrapper around the official RAGFlow Compose release + our overlay.
#   scripts/stack.sh init|freeze-embedding|up|down|ps|logs [service]|config
# Env: RAGFLOW_STACK_DIR (default ~/research-library-stack; holds the pinned vendor checkout ragflow/)
#      LIB_DATA_DIR (unset: Docker volumes; set: data in its es/ mysql/ minio/ kvrocks/ nats/)
#      The data directory must already hold the data of a stack (moved or restored).
# A host keeps these in /etc/anrl/stack.env (see scripts/site.sh).
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$here/scripts/site.sh"
anrl_site_settings
stack="${RAGFLOW_STACK_DIR:-$HOME/research-library-stack}"  # must be traversable by the docker daemon (root-squashed NFS homes: not under a 0700 dir)
rf="$stack/ragflow/docker"
envfile="${LIB_COMPOSE_ENV:-$here/compose/ragflow.env}"
export LIB_MODELS_DIR="${LIB_MODELS_DIR:-$stack/models}"
export LIB_MINERU_HOME="${LIB_MINERU_HOME:-$stack/mineru-home}"
secrets="${RESEARCH_LIBRARY_SECRETS:-$HOME/.config/research-library/secrets.env}"
RAGFLOW_TAG="v1.1.0"
RAGFLOW_COMMIT="43ee1ef65c11b15f6979c7a487fed7cc47a3da98"   # the tested release; verified after clone

init() {
  # Idempotent: pinned vendor checkout, data dirs, random service secrets (never overwritten).
  mkdir -p "$LIB_MODELS_DIR" "$LIB_MINERU_HOME" "$stack/mineru-work/"{uploads,home} \
    "$(dirname "$secrets")" "$(dirname "$envfile")"
  chmod 700 "$stack/mineru-work"  # the papers sent to the parser
  if [ ! -d "$stack/ragflow/.git" ]; then
    git clone --quiet --depth 1 --branch "$RAGFLOW_TAG" https://github.com/infiniflow/ragflow.git "$stack/ragflow"
    # Rotate vendor sample credentials only on a brand new checkout.
    python3 - "$rf/.env" <<'PYTHON'
from pathlib import Path
import secrets, sys
env = Path(sys.argv[1])
keys = {"MYSQL_PASSWORD", "ELASTIC_PASSWORD", "REDIS_PASSWORD", "MINIO_PASSWORD"}
rows = env.read_text().splitlines()
for i, line in enumerate(rows):
    key = line.partition("=")[0]
    if key in keys:
        rows[i] = key + "=" + secrets.token_hex(24)
        keys.remove(key)
if keys:
    sys.exit("Missing vendor credentials")
env.chmod(0o600)
env.write_text("\n".join(rows) + "\n")
PYTHON
  fi
  got="$(git -C "$stack/ragflow" rev-parse HEAD)"
  [ "$got" = "$RAGFLOW_COMMIT" ] || { echo "RAGFlow checkout is $got, tested commit is $RAGFLOW_COMMIT" >&2; exit 3; }
  mkdir -p "$stack/ragflow/docker/ragflow-logs"
  umask 077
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
dc=("$here/scripts/docker.sh" compose -p "${LIB_COMPOSE_PROJECT:-research-library-ragflow}" --project-directory "$rf"
    --env-file "$rf/.env" --env-file "$envfile" --env-file "$secrets"
    -f "$rf/docker-compose.yml" -f "$here/compose/docker-compose.override.yml")
if [[ -n ${LIB_DATA_DIR:-} ]]; then dc+=(-f "$here/compose/docker-compose.data-dir.yml"); fi
# The portable WSL stack shares the same service names, internal ports and API keys.
source "$here/scripts/accelerator.sh"
accelerator=$(anrl_accelerator "$envfile")
# Inspect the actual environment instead of guessing a Python minor version.
site_dir() {
  local matches=("$1"/lib/python*/site-packages)
  [[ ${#matches[@]} == 1 && -d ${matches[0]} ]] || {
    echo "Expected one installed Python environment under $1" >&2; return 2;
  }
  printf '%s' "${matches[0]}"
}
if [[ $accelerator == nvidia ]]; then
  embed=${LIB_MODEL_ENV:+$LIB_MODEL_ENV/embedding}
  mineru=${LIB_MODEL_ENV:+$LIB_MODEL_ENV/mineru}
  embed=${embed:-$here/services/embedding/.venv}
  mineru=${mineru:-$here/services/mineru/.venv}
else
  embed=${LIB_MODEL_ENV:-$stack/${accelerator%-wsl}}
  mineru=$embed
  dc+=(-f "$here/compose/docker-compose.$accelerator.yml")
fi
LIB_EMBED_SITE=$(site_dir "$embed")
LIB_MINERU_SITE=$(site_dir "$mineru")
export LIB_EMBED_SITE LIB_MINERU_SITE
# Never start on a database that would be created empty: a data directory must already hold each
# service's data and receive every volume the services use, and a project whose data lives in
# directories must not fall back to plain Docker volumes.
guard_data() {
  local project=${LIB_COMPOSE_PROJECT:-research-library-ragflow} found mark volume
  if [[ -z ${LIB_DATA_DIR:-} ]]; then
    found=$("$here/scripts/docker.sh" volume ls -q) || return 2
    if grep -qxE "${project}_(es|mysql|minio|kvrocks|nats)_dir" <<<"$found"; then
      echo "$project keeps its data in directories: set LIB_DATA_DIR" >&2; return 2
    fi
    return 0
  fi
  found=$("${dc[@]}" config --volumes) || return 2
  for volume in $found; do
    [[ " esdata01 mysql_data minio_data kvrocks_data nats_data " == *" $volume "* ]] || {
      echo "Volume $volume has no place below LIB_DATA_DIR (check DOC_ENGINE, COMPOSE_PROFILES)" >&2
      return 2; }
  done
  for mark in es/_state mysql/ibdata1 minio/.minio.sys/format.json kvrocks/db/CURRENT nats/jetstream; do
    [[ -e $LIB_DATA_DIR/$mark ]] || { echo "No $mark below $LIB_DATA_DIR" >&2; return 2; }
  done
}
cmd="${1:-ps}"; shift || true
case "$cmd" in
  up)     guard_data; "${dc[@]}" up -d "$@" ;;
  down)   "${dc[@]}" down "$@" ;;
  ps)     "${dc[@]}" ps "$@" ;;
  logs)   "${dc[@]}" logs --tail=200 "$@" ;;
  config) "${dc[@]}" config "$@" ;;
  *) echo "usage: $0 init|freeze-embedding|up|down|ps|logs|config" >&2; exit 2 ;;
esac
