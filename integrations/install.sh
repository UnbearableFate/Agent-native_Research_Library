#!/usr/bin/env bash
# Register the research-library MCP server for Claude Code and/or Codex.
#   integrations/install.sh [--claude] [--codex] [--dry-run]
# The library config (RESEARCH_LIBRARY_CONFIG, default /etc/anrl/config.yaml) is pinned into each registration.
# Idempotent. Never edits CLAUDE.md / AGENTS.md / settings.json / hooks (prints what to merge).
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
bin="$repo/.venv/bin/research-library-mcp"
cfg="${RESEARCH_LIBRARY_CONFIG:-/etc/anrl/config.yaml}"
do_claude=0; do_codex=0; dry=0
for a in "$@"; do case "$a" in
  --claude) do_claude=1;; --codex) do_codex=1;; --dry-run) dry=1;;
  *) echo "usage: $0 [--claude] [--codex] [--dry-run]" >&2; exit 2;; esac; done
[ $((do_claude + do_codex)) -gt 0 ] || { do_claude=1; do_codex=1; }
[ -x "$bin" ] || { echo "missing $bin (run: uv sync)" >&2; exit 2; }
case "$cfg" in /*) [ -f "$cfg" ] ;; *) false ;; esac || {
  echo "missing library config $cfg (install a release or set RESEARCH_LIBRARY_CONFIG to an absolute path)" >&2; exit 2; }
run() { if [ "$dry" = 1 ]; then echo "DRY: $*"; else "$@"; fi; }
link_skill() {
  local dir="$1" skill="$2"
  if [ -e "$dir/$skill" ] || [ -L "$dir/$skill" ]; then
    if [ "$(realpath -m "$dir/$skill")" != "$repo/skills/$skill" ]; then
      echo "Keeping existing $dir/$skill; this checkout's skill is $repo/skills/$skill" >&2
    fi
    return
  fi
  run mkdir -p "$dir"
  run ln -s "$repo/skills/$skill" "$dir/$skill"
}
link_skills() {
  local skill
  for skill in ordinary-research-survey deep-research novelty-check research-prefill; do
    link_skill "$1" "$skill"
  done
}
echo 'Existing registrations are not rewritten. Verify executable/config, restart clients and check protocol 4 with get_research_policy(main_model, workflow) before enabling managed work.'
if [ "$do_claude" = 1 ]; then
  if claude mcp get research-library >/dev/null 2>&1; then echo "claude: existing registration; compare full profile to $bin"
  else run claude mcp add --scope user --env "RESEARCH_LIBRARY_CONFIG=$cfg" research-library -- "$bin"; fi
  link_skills "$HOME/.claude/skills"
  echo "claude: optional global discovery policy: integrations/install-policy.sh --claude"
fi
if [ "$do_codex" = 1 ]; then
  if codex mcp get research-library >/dev/null 2>&1; then echo "codex: existing registration; compare full profile to $bin"
  else run codex mcp add --env "RESEARCH_LIBRARY_CONFIG=$cfg" research-library -- "$bin"; fi
  link_skills "$HOME/.agents/skills"
  echo "codex: optional global discovery policy: integrations/install-policy.sh --codex"
fi
