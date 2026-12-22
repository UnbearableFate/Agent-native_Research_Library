# Shared by model preparation and Compose. An explicit selection overrides detection.
anrl_accelerator() {
  local file=$1 selected=${LIB_ACCELERATOR:-}
  if [[ -z $selected && -f $file ]]; then
    selected=$(sed -n 's/^LIB_ACCELERATOR=//p' "$file" | tail -1)
  fi
  case "${selected:-auto}" in
    auto)
      if [[ -c /dev/dxg && ! -e /usr/lib/wsl/lib/libcuda.so.1 && ! -c /dev/nvidia0 ]]; then
        echo rocm-wsl
      else
        echo nvidia
      fi ;;
    nvidia|rocm-wsl) echo "$selected" ;;
    *) echo "LIB_ACCELERATOR must be auto, nvidia or rocm-wsl" >&2; return 2 ;;
  esac
}
