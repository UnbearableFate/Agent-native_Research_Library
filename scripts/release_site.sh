#!/usr/bin/env bash
# Publish the committed HEAD on the configured host, then switch current to it, install the shared
# launchers with their default client.toml and restart the user units. Installs the site configuration from config.example.yaml when that file is
# absent (an existing one is never touched); a newly installed example must be edited first, so the
# release is then left unswitched. Rerun after editing to switch.
#   scripts/release_site.sh [--no-switch|--check]
set -euo pipefail

die() { echo "release: $*" >&2; exit 1; }
switch=1
case "${1-}" in
  "") ;;
  --no-switch) switch=0 ;;
  --check) switch=check ;;
  *) echo "usage: $0 [--no-switch|--check]" >&2; exit 2 ;;
esac

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
root=${ANRL_ROOT:?}
config=${ANRL_CONFIG:?}
host=${ANRL_HOST:?}
backups=${ANRL_BACKUPS_ENV:-$(dirname "$config")/backups.env}
[[ $host =~ ^[a-zA-Z0-9][a-zA-Z0-9_-]*$ ]] || die "expected a short hostname"
for path in "$root" "$config" "$backups"; do
  [[ $path =~ ^/[a-zA-Z0-9._/-]+$ ]] || die "expected absolute paths without special characters"
done
group=${ANRL_GROUP:-$(id -gn)}
bin=${ANRL_BIN:-/usr/local/bin}  # shared launchers, written into SETUP.md
client=/etc/anrl/client.toml  # read by site_launcher.py for users without their own
[[ $bin =~ ^/[a-zA-Z0-9._/-]+$ && $group =~ ^[a-zA-Z0-9._-]+$ ]] || die "unexpected bin or group"
[ "$(hostname -s)" = "$host" ] || die "run on $host"
[ "$(id -u)" != 0 ] || die "run as the operator, not root (sudo is used where needed)"
guide() {  # SETUP.md with this site's values
  git show HEAD:docs/anrl-setup.md |
    sed -e "s|@HOST@|$host|g" -e "s|@ROOT@|$root|g" -e "s|@CONFIG@|$config|g" \
        -e "s|@GROUP@|$group|g" -e "s|@BIN@|$bin|g"
}
cd "$repo"
[ -z "$(git status --porcelain --untracked-files=no)" ] || die "commit or stash tracked changes first"
full=$(git rev-parse HEAD)
rev=$(git rev-parse --short=7 HEAD)
dest=$root/$rev
build_setup() {
  /usr/bin/python3 -I "$1/scripts/build_setup.py" "$2" "$host" "$root" "$config" "$full" "$bin"
  /usr/bin/python3 -I "$2" --help >/dev/null
}
if [ "$switch" = check ]; then
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  git archive HEAD scripts/build_setup.py integrations skills | tar -x -C "$work"
  build_setup "$work" "$work/SETUP.pyz"
  guide >"$work/SETUP.md"
  echo "release: checked host, checkout and installer for $dest; no switch or service checks"
  exit 0
fi

if [ -e "$dest" ]; then
  [ "$(cat "$dest/REVISION" 2>/dev/null)" = "$full" ] && [ ! -e "$dest/.partial" ] ||
    die "$dest exists but is not a complete build of $full"
  guide | cmp -s - "$dest/SETUP.md" || die "$dest was built with other site settings; remove it"
  /usr/bin/python3 -I "$dest/SETUP.pyz" --help >/dev/null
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
  # then hand the tree to root. Compiled here: nobody else can write a bytecode cache into it.
  sudo install -d -o "$(id -u)" -g "$(id -g)" -m 755 "$dest"
  touch "$dest/.partial"
  cp -R "$pyroot" "$dest/python"  # no ACLs: the uv home may be on NFS
  uv venv --quiet --python "$dest/python/bin/python3" "$dest/venv"
  UV_LINK_MODE=copy uv pip install --quiet --compile-bytecode --python "$dest/venv/bin/python" \
    -r "$work/requirements.txt"
  UV_LINK_MODE=copy uv pip install --quiet --compile-bytecode --python "$dest/venv/bin/python" --no-deps \
    "$work"/dist/*.whl
  # From the archive: the checkout may hold untracked files.
  install -D -m 644 "$work/src/scripts/site_guard.py" "$dest/ops/site_guard.py"
  install -m 644 "$work/src/scripts/ragflow_backup.py" "$dest/ops/ragflow_backup.py"
  install -D -m 755 "$work/src/integrations/install-policy.sh" "$dest/integrations/install-policy.sh"
  install -m 644 "$work/src/integrations/research-library.md" "$dest/integrations/research-library.md"
  cp -r "$work/src/skills" "$dest/skills"
  build_setup "$work/src" "$dest/SETUP.pyz"
  guide >"$dest/SETUP.md"
  chmod 644 "$dest/SETUP.md" "$dest/SETUP.pyz"
  echo "$full" >"$dest/REVISION"
  "$dest/venv/bin/research-library" --help >/dev/null
  sudo chown -R root:root "$dest"
  sudo chmod -R u=rwX,go=rX "$dest"
  sudo rm "$dest/.partial"
  rm -rf "$work"
  trap - EXIT
  echo "release: built $dest"
fi

if ! sudo test -e "$config"; then
  sudo install -D -o root -g "$group" -m 640 config.example.yaml "$config"
  die "installed $config from config.example.yaml; not switched. Set its paths, then rerun"
fi
sudo test -f "$config" -a ! -L "$config" || die "$config must be a regular file"

[ "$switch" = 1 ] || { echo "release: not switched (current: $(readlink "$root/current"))"; exit 0; }
sudo test -f "$(dirname "$config")/storage.json" || die "publish storage.json beside $config first"
for name in anrl research-library-mcp; do
  if [ -e "$bin/$name" ] || [ -L "$bin/$name" ]; then
    [ ! -L "$bin/$name" ] && sudo grep -q '^"""ANRL site launcher\.' "$bin/$name" ||
      die "$bin/$name is not a site launcher"
  fi
done
ANRL_HOST="$host" RESEARCH_LIBRARY_CONFIG="$config" "$dest/venv/bin/python" -I "$dest/ops/site_guard.py" release ||
  die "not switched. To upgrade a registry or ledger of an older release, stop the services and run $dest/venv/bin/research-library upgrade-registry or $dest/venv/bin/research-library-host upgrade-ledger as docs/deployment.md says, then rerun"
# Before the switch, so that a failure leaves the running release in place. The launchers also
# work with the previous release.
if [ ! -e "$client" ]; then
  printf 'host = "%s"\nroot = "%s"\nconfig = "%s"\n' "$host" "$root" "$config" |
    sudo install -D -o root -g root -m 644 /dev/stdin "$client.new"
  sudo mv -T "$client.new" "$client"
fi
for name in anrl research-library-mcp; do
  sudo install -D -o root -g "$group" -m 750 integrations/site_launcher.py "$bin/.$name.new"
done
for name in anrl research-library-mcp; do sudo mv -T "$bin/.$name.new" "$bin/$name"; done
sudo ln -sfn "$rev" "$root/.current.new"
sudo mv -T "$root/.current.new" "$root/current"
units="${ANRL_UNITS:-$HOME/.config/systemd/user}"
mkdir -p "$units"
for template in $(git ls-files ops/site); do
  sed -e "s|@HOST@|$host|g" -e "s|@ROOT@|$root|g" -e "s|@CONFIG@|$config|g" \
      -e "s|@BACKUPS@|$backups|g" "$template" > "$units/${template##*/}.new"
  chmod 600 "$units/${template##*/}.new"
  mv "$units/${template##*/}.new" "$units/${template##*/}"
done
systemctl --user daemon-reload
systemctl --user restart anrl-worker.service anrl-host.service
for unit in anrl-worker.service anrl-host.service; do
  systemctl --user is-active --quiet "$unit" || die "switched to $rev but $unit is not active"
done
# A host that keeps its stack data in directories (stack.env) gets the weekly stack backup. It reads
# container-owned files, so these are system units run by root.
if sudo test -f "$(dirname "$config")/stack.env"; then
  for template in $(git ls-files ops/system); do
    sed -e "s|@ROOT@|$root|g" -e "s|@CONFIG@|$config|g" -e "s|@BACKUPS@|$backups|g" -e "s|@OPERATOR@|$(id -un)|g" \
      "$template" | sudo install -o root -g root -m 644 /dev/stdin "/etc/systemd/system/${template##*/}"
  done
  sudo systemctl daemon-reload
  sudo systemctl enable --quiet anrl-ragflow-recover.service
  sudo systemctl enable --quiet --now anrl-ragflow-backup.timer
fi
echo "release: $root/current -> $rev; worker and host restarted. Run $root/current/SETUP.pyz on each client as documented in SETUP.md."
