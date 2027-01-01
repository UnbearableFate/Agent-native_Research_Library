# Site settings of one stack host, shared by stack.sh and download_models.sh. Source it.
# /etc/anrl/stack.env holds KEY=VALUE lines; a variable already set in the environment wins.
anrl_site_settings() {
  local file=${ANRL_STACK_ENV:-/etc/anrl/stack.env} key value
  [[ -f $file ]] || return 0
  while IFS='=' read -r key value || [[ -n $key ]]; do
    case $key in
      RAGFLOW_STACK_DIR | LIB_MODEL_ENV | LIB_DATA_DIR | LIB_COMPOSE_ENV)
        [[ -v $key ]] || export "$key=$value" ;;
      '' | '#'*) ;;
      *) echo "Unknown setting '$key' in $file" >&2; return 2 ;;
    esac
  done < "$file"
}
