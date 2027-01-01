# Where one stack host keeps its stack, shared by stack.sh and download_models.sh. Source it.
# /etc/anrl/stack.env describes one Compose project and every path of it, as KEY=VALUE lines.
# While it applies the environment may not say otherwise: another project, or other paths, take
# ANRL_STACK_ENV=/dev/null and their own values for all of these.
ANRL_SITE_KEYS="LIB_COMPOSE_PROJECT RAGFLOW_STACK_DIR LIB_MODEL_ENV LIB_DATA_DIR LIB_COMPOSE_ENV"
anrl_site_settings() {
  local file=${ANRL_STACK_ENV:-/etc/anrl/stack.env} key value seen=" "
  [[ -f $file ]] || return 0
  while IFS='=' read -r key value || [[ -n $key ]]; do
    [[ -z $key || $key == '#'* ]] && continue
    [[ " $ANRL_SITE_KEYS " == *" $key "* && -n $value ]] || {
      echo "Unknown or empty setting '$key' in $file" >&2; return 2; }
    if [[ -v $key && ${!key} != "$value" ]]; then
      echo "$key in the environment differs from $file (see scripts/site.sh)" >&2; return 2
    fi
    export "$key=$value"
    seen+="$key "
  done < "$file"
  for key in $ANRL_SITE_KEYS; do
    [[ $seen == *" $key "* ]] || { echo "$file lacks $key" >&2; return 2; }
  done
  unset LIB_MODELS_DIR LIB_MINERU_HOME  # both follow the site's stack directory
}
