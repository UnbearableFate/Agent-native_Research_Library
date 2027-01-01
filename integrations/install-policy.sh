#!/usr/bin/env bash
# Explicitly opt in to a global discovery policy, independent of MCP registration.
set -euo pipefail
policy="$(dirname "${BASH_SOURCE[0]}")/research-library.md"
dry=0
files=()
for arg in "$@"; do
  case "$arg" in
    --pi)
      dir="${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}"
      if [[ -f "$dir/AGENTS.override.md" || ( -f "$dir/CLAUDE.md" && ! -f "$dir/AGENTS.md" ) ]]; then
        echo "Pi context override or fallback detected in $dir; merge $policy manually." >&2
        exit 1
      fi
      # Some Pi users already keep the policy in the system prompt instead.
      if [[ -f "$dir/APPEND_SYSTEM.md" ]] && grep -Eiq 'research-library:(begin|end)|^#+ Research Library( policy)?[[:space:]]*$' "$dir/APPEND_SYSTEM.md"; then
        if [[ -f "$dir/AGENTS.md" ]] && grep -Eiq 'research-library:(begin|end)|^#+ Research Library( policy)?[[:space:]]*$' "$dir/AGENTS.md"; then
          echo "Duplicate Pi policies in $dir; merge manually." >&2; exit 1
        fi
        files+=("$dir/APPEND_SYSTEM.md")
      else
        files+=("$dir/AGENTS.md")
      fi;;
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
  if [[ -L "$file" || ( -e "$file" && ( ! -f "$file" || ! -O "$file" || $(stat -c %h "$file") != 1 ) ) ]]; then
    echo "Unsafe policy target: $file; merge manually." >&2; exit 1
  fi
  if [[ -f "$file" ]]; then
    block=$(awk '/<!-- research-library:begin -->/{show=1} show; /<!-- research-library:end -->/{show=0}' "$file")
    if [[ "$block" == "$(<"$policy")" ]] && [[ $(grep -Eic 'research-library:(begin|end)|^#+ Research Library( policy)?[[:space:]]*$' "$file") == 3 ]]; then
      echo "Policy already installed: $file"
      continue
    fi
    if [[ -n "$block" ]] || grep -Eiq '^#+ Research Library( policy)?[[:space:]]*$|research-library:(begin|end)' "$file"; then
      echo "Existing or outdated policy in $file; manually merge $policy instead of appending." >&2
      exit 1
    fi
  fi
  if ((dry)); then echo "DRY: append $policy to $file"; continue; fi
  mkdir -p "$(dirname "$file")"
  { printf '\n\n'; cat "$policy"; } >> "$file"
  echo "Added discovery policy: $file"
done
