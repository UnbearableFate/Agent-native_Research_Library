#!/usr/bin/env bash
# Prepare the CPU or AMD model environment outside the development venv.
set -euo pipefail
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
stack=${RAGFLOW_STACK_DIR:-$HOME/research-library-stack}
backend=${LIB_ACCELERATOR:-rocm-wsl}
envdir=${LIB_MODEL_ENV:-$stack/${backend%-wsl}}
wsl_lib=${LIB_WSL_LIB:-/usr/lib/wsl/lib}
case "$backend" in
  rocm-wsl) [[ -c /dev/dxg && -f $wsl_lib/libdxcore.so ]] || {
    echo "This profile needs WSL2 with DXCore GPU access" >&2; exit 1;
  } ;;
  rocm) [[ -c /dev/kfd && -d /dev/dri ]] || exit 1 ;;
  cpu) ;;
  *) exit 2 ;;
esac
py=$envdir/bin/python
index=https://download.pytorch.org/whl/rocm7.14
version=7.14.1
bridge=1.2.2
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
[[ -x $py ]] || uv venv --python 3.13 "$envdir"
site=$("$py" -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
# Keep application pins from both services. MinerU's Gradio needs tomlkit <0.15.
for service in embedding mineru; do
  uv export --project "$repo/services/$service" --frozen --no-hashes --no-header --no-annotate
done | grep -vE '^(cuda-|nvidia-|torch==|torchvision==|triton==|tomlkit==0.15.3)' \
  | sort -u > "$work/packages"
uv pip install --python "$py" --no-deps -r "$work/packages" pip==26.3.1
if [[ $backend == cpu ]]; then
  uv pip install --python "$py" --index https://download.pytorch.org/whl/cpu --no-deps \
    torch==2.15.0+cpu torchvision==0.29.1+cpu
  uv pip check --python "$py"
  "$repo/scripts/docker.sh" build -t anrl-cpu:local "$repo/services/rocm"
  exit 0
fi
uv pip install --python "$py" --index "$index" --no-deps \
  torch==2.15.0+rocm7.14 torchvision==0.29.1+rocm7.14 triton-rocm==3.9.0
# uv rejects amdclang++ as an entry point in the upstream SDK wheel.
"$py" -m pip install --no-deps --index-url "$index" "rocm-sdk-core==$version" "rocm-sdk-libraries==$version"
uv pip install --python "$py" --index "$index" --no-deps "rocm==$version"
lib=$site/_rocm_sdk_core/lib
export LD_LIBRARY_PATH=$lib:$site/_rocm_sdk_libraries/lib
runtime_lib=/opt/site/_rocm_sdk_core/lib:/opt/site/_rocm_sdk_libraries/lib
devices=(--device=/dev/kfd --device=/dev/dri)
if [[ $backend == rocm-wsl ]]; then
  # Mixed iGPU/dGPU WSL machines can hang on their first GPU operation with the bundled bridge.
  curl -fsSL "https://github.com/ROCm/librocdxg/releases/download/v$bridge/rocdxg-roct_${bridge}_amd64.deb" -o "$work/dxg.deb"
  dpkg-deb -x "$work/dxg.deb" "$work/dxg"
  install -m 644 "$work/dxg/opt/rocm/lib/librocdxg.so.$bridge" "$lib/"
  ln -sfn "librocdxg.so.$bridge" "$lib/librocdxg.so"
  ln -sfn libhsa-runtime64.so.1 "$lib/libhsa-runtime64.so"
  devices=(--device=/dev/dxg -v "$wsl_lib:/usr/lib/wsl/lib:ro")
  LD_LIBRARY_PATH+=:$wsl_lib
  runtime_lib+=:/usr/lib/wsl/lib
fi
export HIP_VISIBLE_DEVICES=${LIB_GPU_ID:-0}
arch=$("$py" -c 'import torch; print(torch.cuda.get_device_properties(0).gcnArchName.split(":")[0])')
[[ $arch =~ ^gfx[0-9a-f]+$ ]] || exit 2
uv pip install --python "$py" --index "$index" --no-deps "rocm-sdk-device-$arch==$version"
uv pip check --python "$py"
"$repo/scripts/docker.sh" build -t anrl-rocm:local "$repo/services/rocm"
"$repo/scripts/docker.sh" run --rm -i "${devices[@]}" \
  -v "$site:/opt/site:ro" -e PYTHONPATH=/opt/site -e HIP_VISIBLE_DEVICES="$HIP_VISIBLE_DEVICES" \
  -e LD_LIBRARY_PATH="$runtime_lib" \
  -e HIPRTC_COMPILE_OPTIONS_APPEND=-include/opt/hiprtc.hpp anrl-rocm:local timeout 90 python - <<'PY'
import torch
print(torch.__version__, torch.cuda.get_device_name())
x = torch.ones((256,256), device="cuda", dtype=torch.bfloat16)
assert (x @ x).sum().item() == 256**3
with torch.no_grad():
    y = torch.nn.BatchNorm2d(64).eval().cuda()(torch.ones(1,64,128,128,device="cuda"))
    assert abs(y.mean().item()-1) < 0.001
PY
