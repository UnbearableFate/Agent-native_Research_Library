#!/usr/bin/env bash
# Download the pinned model weights into the stack dir (idempotent). Needs internet once.
#   scripts/download_models.sh            # SPECTER3-base (pinned revision) + MinerU basic tier
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
stack="${RAGFLOW_STACK_DIR:-$HOME/research-library-stack}"
rev="6bacee4d34e870d3ea41680d2e176f46d844e5d4"   # allenai/specter3-base, must match embedding/model.py
dest="$stack/models/specter3-base"
mkdir -p "$dest" "$stack/mineru-home"
if [ "$(cat "$dest/REVISION" 2>/dev/null || true)" != "$rev" ]; then
  (cd "$here" && uv run --extra embedding python - "$dest" "$rev" <<'PY'
import sys
from huggingface_hub import snapshot_download
dest, rev = sys.argv[1:3]
snapshot_download("allenai/specter3-base", revision=rev, local_dir=dest)
open(f"{dest}/REVISION", "w").write(rev + "\n")
PY
  )
fi
chmod -R a+rX "$stack/models"
(cd "$here/services/mineru" && uv sync --quiet \
  && MINERU_HOME="$stack/mineru-home" uv run mineru-kit models download --tier basic --small-backend torch --source huggingface \
  && MINERU_HOME="$stack/mineru-home" uv run mineru-kit models verify --tier basic --small-backend torch)
chmod -R a+rX "$stack/mineru-home"
echo "models ready under $stack"
