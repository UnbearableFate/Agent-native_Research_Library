#!/usr/bin/env bash
# Only replace regular files installed by this launcher.
set -euo pipefail
src="$(dirname "$0")/site_launcher.py"
bin="${ANRL_BIN:-$HOME/.local/bin}"
mkdir -p "$bin"
names=(research-library-mcp anrl)
for name in "${names[@]}"; do
    dst="$bin/$name"
    if [[ ! -L $dst ]] && { [[ ! -e $dst ]] || { [[ -f $dst ]] && grep -q '^"""ANRL site launcher\.' "$dst"; }; }; then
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
