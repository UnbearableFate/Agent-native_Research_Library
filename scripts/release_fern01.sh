#!/usr/bin/env bash
# Publish the committed HEAD on fern01 as /opt/anrl/<rev>, then switch /opt/anrl/current to it and
# restart the user units. Installs /etc/anrl/config.yaml from config.example.yaml when that file is
# absent (an existing one is never touched); a newly installed example must be edited first, so the
# release is then left unswitched. Rerun after editing to switch.
#   scripts/release_fern01.sh [--no-switch]
set -euo pipefail

die() { echo "release: $*" >&2; exit 1; }
switch=1
case "${1-}" in
  "") ;;
  --no-switch) switch=0 ;;
  *) echo "usage: $0 [--no-switch]" >&2; exit 2 ;;
esac

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
root=${ANRL_ROOT:-/opt/anrl}
config=${ANRL_CONFIG:-/etc/anrl/config.yaml}
host=${ANRL_HOST:-fern01}
backups=${ANRL_BACKUPS_ENV:-$(dirname "$config")/backups.env}
[[ $host =~ ^[a-zA-Z0-9][a-zA-Z0-9_-]*$ ]] || die "expected a short hostname"
for path in "$root" "$config" "$backups"; do
  [[ $path =~ ^/[a-zA-Z0-9._/-]+$ ]] || die "expected absolute paths without special characters"
done
group=${ANRL_GROUP:-$(id -gn)}
[ "$(hostname -s)" = "$host" ] || die "run on $host"
[ "$(id -u)" != 0 ] || die "run as the operator, not root (sudo is used where needed)"
cd "$repo"
[ -z "$(git status --porcelain --untracked-files=no)" ] || die "commit or stash tracked changes first"
full=$(git rev-parse HEAD)
rev=$(git rev-parse --short=7 HEAD)
dest=$root/$rev

if [ -e "$dest" ]; then
  [ "$(cat "$dest/REVISION" 2>/dev/null)" = "$full" ] || die "$dest exists but is not $full"
  echo "release: $dest already built"
else
  work=$(mktemp -d)
  trap 'rm -rf "$work"; [ -f "$dest/.partial" ] && sudo rm -rf --one-file-system "$dest"' EXIT
  mkdir "$work/src"
  git archive HEAD | tar -x -C "$work/src"
  uv build --quiet --wheel --out-dir "$work/dist" "$work/src"
  uv export --quiet --frozen --no-dev --no-emit-project --format requirements-txt \
    --project "$work/src" --output-file "$work/requirements.txt"
  py=$(cd "$work/src" && uv python find --managed-python "$(cat .python-version)")
  pyroot=$("$py" -c 'import sys; print(sys.base_prefix)')

  # Build in place as the operator (the venv records absolute paths), copying out of the uv cache,
  # then hand the tree to root.
  sudo install -d -o "$(id -u)" -g "$(id -g)" -m 755 "$dest"
  touch "$dest/.partial"
  cp -R "$pyroot" "$dest/python"  # no ACLs: the uv home may be on NFS
  uv venv --quiet --python "$dest/python/bin/python3" "$dest/venv"
  UV_LINK_MODE=copy uv pip install --quiet --python "$dest/venv/bin/python" \
    -r "$work/requirements.txt"
  UV_LINK_MODE=copy uv pip install --quiet --python "$dest/venv/bin/python" --no-deps \
    "$work"/dist/*.whl
  install -D -m 644 ops/fern01.json "$dest/ops/fern01.json"
  install -D -m 644 scripts/fern01.py "$dest/ops/fern01.py"
  install -D -m 755 integrations/install-policy.sh "$dest/integrations/install-policy.sh"
  install -m 644 integrations/research-library.md "$dest/integrations/research-library.md"
  cp -r skills "$dest/skills"
  install -m 644 docs/anrl-setup.md "$dest/SETUP.md"
  echo "$full" >"$dest/REVISION"
  "$dest/venv/bin/research-library" --help >/dev/null
  rm "$dest/.partial"
  sudo chown -R root:root "$dest"
  sudo chmod -R u=rwX,go=rX "$dest"
  rm -rf "$work"
  trap - EXIT
  echo "release: built $dest"
fi

if ! sudo test -e "$config"; then
  sudo install -D -o root -g "$group" -m 640 config.example.yaml "$config"
  echo "release: installed $config from config.example.yaml; set its paths, then rerun to switch" >&2
  exit 0
fi
sudo test -f "$config" -a ! -L "$config" || die "$config must be a regular file"

[ "$switch" = 1 ] || { echo "release: not switched (current: $(readlink "$root/current"))"; exit 0; }
if [[ $host != fern01 || $config != /etc/anrl/config.yaml ]]; then
  sudo test -f "$(dirname "$config")/storage.json" || die "publish storage.json beside $config first"
fi
sudo ln -sfn "$rev" "$root/.current.new"
sudo mv -T "$root/.current.new" "$root/current"
units="$HOME/.config/systemd/user"
mkdir -p "$units"
for template in ops/fern01/*; do
  sed -e "s|@HOST@|$host|g" -e "s|@ROOT@|$root|g" -e "s|@CONFIG@|$config|g" \
      -e "s|@BACKUPS@|$backups|g" "$template" > "$units/${template##*/}.new"
  chmod 600 "$units/${template##*/}.new"
  mv "$units/${template##*/}.new" "$units/${template##*/}"
done
systemctl --user daemon-reload
systemctl --user restart anrl-worker.service anrl-host.service
echo "release: $root/current -> $rev; worker and host restarted. Restart agent clients for new MCP code."
