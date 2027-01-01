#!/usr/bin/env bash
# Download the pinned model weights into the stack dir (idempotent). Needs internet once.
#   scripts/download_models.sh            # SPECTER3-base (pinned revision) + MinerU basic tier
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$here/scripts/site.sh"
anrl_site_settings
stack="${RAGFLOW_STACK_DIR:-$HOME/research-library-stack}"
source "$here/scripts/accelerator.sh"
accelerator=$(anrl_accelerator "${LIB_COMPOSE_ENV:-$here/compose/ragflow.env}")
if [[ $accelerator == nvidia ]]; then
  for service in embedding mineru; do
    dest=${LIB_MODEL_ENV:+$LIB_MODEL_ENV/$service}
    dest=${dest:-$here/services/$service/.venv}
    UV_PROJECT_ENVIRONMENT="$dest" uv sync --project "$here/services/$service" --quiet --frozen
    if [[ $service == embedding ]]; then model_python=("$dest/bin/python")
    else mineru=("$dest/bin/mineru-kit"); fi
  done
else
  envdir=${LIB_MODEL_ENV:-$stack/${accelerator%-wsl}}
  model_python=("$envdir/bin/python")
  mineru=("$envdir/bin/mineru-kit")
  [[ -x ${mineru[0]} ]] || { echo "Prepare the model environment first" >&2; exit 2; }
fi
models=${LIB_MODELS_DIR:-$stack/models}
export MINERU_HOME="${LIB_MINERU_HOME:-$stack/mineru-home}"
rev="6bacee4d34e870d3ea41680d2e176f46d844e5d4"   # allenai/specter3-base, must match embedding/model.py
dest="$models/specter3-base"
mkdir -p "$dest" "$MINERU_HOME"
if [ "$(cat "$dest/REVISION" 2>/dev/null || true)" != "$rev" ]; then
  (cd "$here" && "${model_python[@]}" - "$dest" "$rev" <<'PY'
import sys
from huggingface_hub import snapshot_download
dest, rev = sys.argv[1:3]
snapshot_download("allenai/specter3-base", revision=rev, local_dir=dest)
open(f"{dest}/REVISION", "w").write(rev + "\n")
PY
  )
fi

"${mineru[@]}" models download --tier basic --small-backend torch --source huggingface
"${mineru[@]}" models verify --tier basic --small-backend torch

echo "models ready under $stack"
