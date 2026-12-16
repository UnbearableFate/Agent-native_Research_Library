#!/usr/bin/env bash
# Explicitly opt in to a global discovery policy, independent of MCP registration.
set -euo pipefail
policy="$(dirname "${BASH_SOURCE[0]}")/research-library.md"
dry=0
files=()
for arg in "$@"; do
  case "$arg" in
    --pi) files+=("$HOME/.pi/agent/AGENTS.md");;
    --codex) files+=("${CODEX_HOME:-$HOME/.codex}/AGENTS.md");;
    --claude) files+=("${CLAUDE_CONFIG_DIR:-$HOME/.claude}/CLAUDE.md");;
    --dry-run) dry=1;;
    *) echo "Unknown argument: $arg" >&2; exit 2;;
  esac
done
if ((${#files[@]} == 0)); then
  echo "usage: $0 [--pi] [--codex] [--claude] [--dry-run]" >&2
  exit 2
fi
for file in "${files[@]}"; do
  if [[ -f "$file" ]] && grep -Fq '<!-- research-library:begin -->' "$file"; then
    echo "Keeping existing policy: $file"
    continue
  fi
  if ((dry)); then echo "DRY: append $policy to $file"; continue; fi
  mkdir -p "$(dirname "$file")"
  { printf '\n\n'; cat "$policy"; } >> "$file"
  echo "Added discovery policy: $file"
done
