# Windows Codex with a WSL library

Windows Codex starts a Linux MCP process through `wsl.exe` over stdio. No TCP listener, SSH login or cloud connector is required. Keep the registry and archive on the WSL filesystem. This single-user installation trusts the Windows account, its helper and the WSL account with document contents. The checkout and both virtual environments must remain in place.

## Install

Use WSL2 with systemd, Windows interoperability, a working DirectX driver for an AMD or NVIDIA GPU, and uv on both sides. Put Windows `uv.exe` on PATH or in `%USERPROFILE%\AppData\Local\anrl`. In the WSL checkout run

```sh
uv sync --frozen
.venv/bin/python integrations/install-wsl.py
```

The installer creates a separate Windows Python 3.12 environment, probes the selected GPU, starts the user service `anrl-wsl-worker` and registers `research-library` in the Windows user's `.codex/config.toml`. Restart Windows Codex after registration. The worker runs while WSL is running. Use `loginctl enable-linger "$USER"` to start the user manager on distro startup. Neither the installer nor the MCP registration launches a research task or grants managed acquisition. See [operator setup](acquisition.md) for that separate service.

The installer accepts `--config`, `--home`, `--windows-dir` (WSL paths) and `--codex-config` (a Windows file reached via its WSL path). Existing YAML is preserved. For a new library the default home is `~/.local/share/anrl/library`. To restore an existing snapshot, restore it into an empty home **before** starting the worker. Verify the registry, archive digests and account ownership. Review withdrawn publications before backfilling. A full archive snapshot excludes the semantic service and may exclude native text. Run `research-library native backfill` to rebuild the latter.

For shell commands use

```sh
export RESEARCH_LIBRARY_CONFIG="$HOME/.config/research-library/config.yaml"
.venv/bin/research-library doctor
.venv/bin/research-library search transformer
systemctl --user status anrl-wsl-worker
```

Put files for explicit submission under `%USERPROFILE%\ANRL-Inbox`. Give the MCP tool their WSL paths (use `wslpath -u` on the Windows path). Copying a file there does not submit it. Other approved directories can be listed in `library.import_dirs`. Restart the worker and clients after changing the host configuration.

## GPU and text quality

With `ragflow.enabled: false`, local PDF search uses FTS5. Keep the default enabled setting for the separate [MinerU and semantic stack](../README.md). For local OCR set both `native.directml_python` (absolute WSL path to Windows python.exe) and `native.directml_script` (absolute Windows path to ocr.py). The installer sets these paths for new configurations. Omit both to use PDFium alone. These are executable paths and must remain under trusted control.

On each OCR process start, `native.directml_device: auto` chooses the AMD or NVIDIA DXGI hardware adapter with the largest dedicated video memory. Set an integer DXGI index to pin one. The helper refuses CPU-only inference. Some ONNX operations can still use the CPU. The installer's probe prints the detected devices. Rerun it after driver or hardware changes.

PDFium extracts embedded text on CPU. Pages with images and fewer than 15 word characters are rendered and sent by pipe to the Windows helper. RapidOCR uses DirectML for inference. A longer transcription replaces sparse text. Search hits mark OCR and reads list `ocr_pages`. Verify those pages visually before quoting. OCR is excluded from automatic verbatim verification. This path does not reconstruct tables, formulas or semantic embeddings. For OCR failures check the Windows helper and run `research-library native backfill --retry-failed` after repair. The PDFium subprocess limits do not constrain Windows GPU memory.

To disconnect, remove the Windows MCP entry and run `systemctl --user disable --now anrl-wsl-worker`. Preserve library data and backups separately.

## Full semantic stack on WSL

Use this profile in addition to the local worker. It runs RAGFlow and its storage services on the CPU. The embedding and MinerU services share a GPU. The native page cache and its DirectML helper remain independent.

The stack reads `LIB_ACCELERATOR` from the shell or `compose/ragflow.env`. The default `auto` selects the ROCm WSL overlay on DXG systems without NVIDIA CUDA devices or WSL CUDA libraries. Set `rocm-wsl` or `nvidia` explicitly on mixed machines. Use the [standard stack procedure](../README.md#installing-the-stack-blank-host) on NVIDIA. The AMD procedure was exercised with a Radeon RX 9070 XT, WSL2 Ubuntu 26.04, Python 3.13, Docker Engine and Compose v2. The AMD installer checks the actual GPU architecture, device wheel, BF16 multiplication and batch normalization inside a container. A different architecture still needs matching published wheels. Do not change the GPU runtime under an existing dataset without checking the golden vectors.

Use Linux Docker inside WSL with permission to access the daemon. Keep `RAGFLOW_STACK_DIR` (default `~/research-library-stack`) on a local Linux filesystem. Install uv, curl, dpkg, Git and the host libnuma runtime. On a new deployment, run the following from the checkout as the operator. Keep the same config and UID throughout.

```bash
export RESEARCH_LIBRARY_CONFIG="$HOME/.config/research-library/config.yaml"
scripts/stack.sh init
services/rocm/install.sh
scripts/download_models.sh
scripts/stack.sh freeze-embedding
```

Before first startup set independent random values for MYSQL_PASSWORD, ELASTIC_PASSWORD, REDIS_PASSWORD and MINIO_PASSWORD in the vendor checkout's `docker/.env` and protect it with mode 0600. Preserve these settings across updates. Never reset passwords against existing data volumes. Set `MEM_LIMIT=3221225472` in `compose/ragflow.env` for Elasticsearch on a 15 GiB WSL system. If selecting another adapter, export `LIB_GPU_ID` during installation and keep its value in the Compose environment. The default AMD profile uses 16-page MinerU windows and embedding batches of eight. Adjust `LIB_MINERU_WINDOW` and `LIB_EMBED_BATCH_SIZE` for available memory.

```bash
LIB_EMBED_GOLDEN_WRITE=1 scripts/stack.sh up
# Wait for the model to finish loading and verify the GPU and golden status.
curl -fsS http://127.0.0.1:8610/healthz
.venv/bin/python scripts/bootstrap_ragflow.py
sed -i 's/^LIB_ENABLE_REGISTER=.*/LIB_ENABLE_REGISTER=0/' compose/ragflow.env
scripts/stack.sh up
# After services restart, verify both providers and read-only golden comparison.
.venv/bin/python scripts/bootstrap_ragflow.py --check
curl -fsS 'http://127.0.0.1:8610/healthz?deep=1'
```

For a restored archive without a semantic service, edit the existing host YAML. Keep `library` and `native` intact. Choose a fresh primary dataset name for this independent copy.

```yaml
ragflow:
  enabled: true
  primary_dataset: papers-wsl-specter3-v1
  max_in_flight: 3
```

Restart long-running MCP clients and run the following in WSL.

```bash
systemctl --user restart anrl-wsl-worker
.venv/bin/research-library doctor
.venv/bin/research-library reindex
.venv/bin/research-library index-progress
```

The progress command counts the primary dataset only. The global doctor queue retains historical failures from restored datasets. A job in `retry_wait` can be an ordinary poll while MinerU works. The window limits outstanding index jobs across workers without limiting the number of PDFs queued. New PDFs still get local extraction first. Keep WSL running during the rebuild. After shutdown the worker resumes when the distro starts. Docker services use the existing restart policy. Stop the worker before deliberately taking the stack offline for maintenance.

ROCm uses PyTorch's `cuda` interface on AMD. The health response should name the actual GPU and show a ROCm torch build. The 7.14 runtime can keep CPU threads busy even with idle GPU contexts. Check `docker stats` when budgeting host resources. The ROCm overlay pins the DXG bridge separately for dual-GPU WSL machines and supplies the missing integer types to the MIOpen runtime compiler. The bridge and the container smoke test are installed by `services/rocm/install.sh`. Run it during a maintenance window with model services stopped.
