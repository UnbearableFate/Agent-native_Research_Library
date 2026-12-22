#!/usr/bin/env bash
# Download the pinned model weights into the stack dir (idempotent). Needs internet once.
#   scripts/download_models.sh            # SPECTER3-base (pinned revision) + MinerU basic tier
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
stack="${RAGFLOW_STACK_DIR:-$HOME/research-library-stack}"
source "$here/scripts/accelerator.sh"
accelerator=$(anrl_accelerator "$here/compose/ragflow.env")
if [[ $accelerator == rocm-wsl ]]; then
  model_python=("$stack/rocm/bin/python")
  mineru=("$stack/rocm/bin/mineru-kit")
  [[ -x ${mineru[0]} ]] || { echo "Run services/rocm/install.sh first" >&2; exit 2; }
else
  model_python=(uv run --extra embedding python)
  (cd "$here/services/mineru" && uv sync --quiet --frozen)
  mineru=("$here/services/mineru/.venv/bin/mineru-kit")
fi
rev="6bacee4d34e870d3ea41680d2e176f46d844e5d4"   # allenai/specter3-base, must match embedding/model.py
dest="$stack/models/specter3-base"
mkdir -p "$dest" "$stack/mineru-home"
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
chmod -R a+rX "$stack/models"
export MINERU_HOME="$stack/mineru-home"
"${mineru[@]}" models download --tier basic --small-backend torch --source huggingface
"${mineru[@]}" models verify --tier basic --small-backend torch
chmod -R a+rX "$stack/mineru-home"
echo "models ready under $stack"
