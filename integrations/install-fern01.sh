#!/usr/bin/env bash
# Replace only the previous release link or our own launchers, never the release.
set -euo pipefail
src="$(dirname "$0")/fern01_launcher.py"
bin="$HOME/.local/bin"
mkdir -p "$bin"
names=(research-library-mcp anrl)
for name in "${names[@]}"; do
    dst="$bin/$name"
    if [[ -L $dst ]]; then
        [[ $name == research-library-mcp && $(readlink "$dst") == "$HOME/.local/share/anrl/current/venv/bin/$name" ]] && continue
    elif [[ ! -e $dst ]] || { [[ -f $dst ]] && grep -q '^"""ANRL fern01 launcher\.' "$dst"; }; then
        continue
    fi
    echo "Refusing to replace $dst" >&2
    exit 1
done
stage=$(mktemp -d "$bin/.anrl.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
for name in "${names[@]}"; do
    install -m 700 "$src" "$stage/$name"
    mv -Tf "$stage/$name" "$bin/$name"
done
