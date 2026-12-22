# Shared by the deployment planner, model downloads and Compose.
anrl_accelerator() {
  local file=${1:-} selected=${LIB_ACCELERATOR:-} wsl_lib=${LIB_WSL_LIB:-/usr/lib/wsl/lib} ids=
  if [[ -z $selected && -f $file ]]; then
    selected=$(sed -n 's/^LIB_ACCELERATOR=//p' "$file" | tail -1)
  fi
  case "${selected:-auto}" in
    auto)
      if [[ -c /dev/nvidia0 || -e $wsl_lib/libcuda.so.1 ]]; then
        echo nvidia
      elif [[ -c /dev/kfd && -d /dev/dri ]]; then
        echo rocm
      elif [[ -c /dev/dxg && -e $wsl_lib/libdxcore.so ]]; then
        # DXG is also present on Intel-only machines.
        ids=$(powershell.exe -NoProfile -Command '(Get-CimInstance Win32_VideoController).PNPDeviceID' 2>/dev/null || true)
        if [[ $ids == *VEN_10DE* ]]; then echo nvidia
        elif [[ $ids == *VEN_1002* ]]; then echo rocm-wsl
        else echo cpu; fi
      else echo cpu; fi ;;
    cpu|nvidia|rocm|rocm-wsl) echo "$selected" ;;
    *) echo "Unknown LIB_ACCELERATOR" >&2; return 2 ;;
  esac
}
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then anrl_accelerator; fi
