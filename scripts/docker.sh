#!/usr/bin/env bash
# Keep downloads, credentials and application files under the invoking UID.
# Elevated Docker access is opt-in. Transfer only Compose interpolation settings.
set -euo pipefail
case "${ANRL_DOCKER:-user}" in
  user) exec docker "$@" ;;
  sudo) prefix=(sudo --) ;;
  wsl-root) prefix=(wsl.exe --distribution "${ANRL_DISTRO:?}" --user root --exec) ;;
  *) echo "Unknown Docker access mode" >&2; exit 2 ;;
esac
settings=()
for key in MEM_LIMIT LIB_ACCELERATOR LIB_GPU_ID LIB_UID LIB_GID LIB_STACK_DIR LIB_WSL_LIB LIB_DATA_DIR \
           LIB_MODELS_DIR LIB_MINERU_HOME LIB_EMBED_SITE LIB_MINERU_SITE LIB_KFD_GID LIB_DRI_GID \
           LIB_RAGFLOW_API_PORT LIB_RAGFLOW_WEB_PORT LIB_RAGFLOW_ADMIN_PORT LIB_EMBED_PORT \
           LIB_EMBED_DTYPE LIB_EMBED_BATCH_SIZE LIB_MINERU_WINDOW LIB_ENABLE_REGISTER \
           LIB_EMBED_GOLDEN_WRITE LIB_EMBED_GOLDEN_MODE; do
  if [[ -v $key ]]; then settings+=("$key=${!key}"); fi
done
exec "${prefix[@]}" /usr/bin/env "${settings[@]}" docker "$@"
