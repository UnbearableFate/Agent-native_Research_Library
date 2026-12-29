# Windows Codex with a WSL library

Windows Codex starts a Linux MCP process through `wsl.exe` over stdio. No TCP listener, SSH login or cloud connector is required. Keep the registry and archive on the WSL filesystem. This single-user installation trusts the Windows account, its helper and the WSL account with document contents. The checkout and both virtual environments must remain in place.

## Install

Use WSL2 with systemd, Windows interoperability and [the deployment prerequisites](deployment.md). Install Windows `uv.exe` on PATH or under `%USERPROFILE%\AppData\Local\anrl` for DirectML. Use an AMD or NVIDIA Windows driver with working GPU access inside WSL. For a Linux Docker Engine accessible only to root in this distro, add the following override to `config/deployment.local.yaml`.

```yaml
deployment: {docker: wsl-root}
clients: {codex: true, claude: false}
```

```sh
uv run research-library deploy --dry-run
uv run research-library deploy
research-library doctor
research-library index-progress
```

The installer detects the Windows profile, probes the GPU helper and writes a WSL stdio registration for Windows Codex when selected. Override `paths.windows_home`, `windows_helper`, `windows_uv`, `windows_inbox`, `wsl_lib` or `codex_config` with absolute paths in WSL notation. Set `windows_inbox: null` to omit that import directory. Use `gpu.directml: false` to omit the Windows OCR dependency. The legacy `integrations/install-wsl.py` entry point is for native-only setups.

Restart Windows Codex after changing its registration. The default user service is `anrl-wsl-worker`. Use `loginctl enable-linger "$USER"` to start the user manager on distro startup. WSL must be running for background processing. Managed acquisition requires [separate setup](acquisition.md).

Put files for explicit submission under `%USERPROFILE%\ANRL-Inbox`. Give the MCP tool their WSL paths (use `wslpath -u` on the Windows path). Copying a file there does not submit it. List other approved directories in `paths.imports` of the deployment file: a deployment that would drop one from `library.import_dirs` is refused. Restart the worker and clients after changing the host configuration.

## GPU and text quality

With `ragflow.enabled: false`, local PDF search uses FTS5. Keep the default enabled setting for the separate [MinerU and semantic stack](../README.md). For local OCR set both `native.directml_python` (absolute WSL path to Windows python.exe) and `native.directml_script` (absolute Windows path to ocr.py). The installer sets these paths for new configurations. Omit both to use PDFium alone. These are executable paths and must remain under trusted control.

On each OCR process start, `native.directml_device: auto` chooses the AMD or NVIDIA DXGI hardware adapter with the largest dedicated video memory. Set an integer DXGI index to pin one. The helper refuses CPU-only inference. Some ONNX operations can still use the CPU. The installer's probe prints the detected devices. Rerun it after driver or hardware changes.

PDFium extracts embedded text on CPU. Pages with images and fewer than 15 word characters are rendered and sent by pipe to the Windows helper. RapidOCR uses DirectML for inference. A longer transcription replaces sparse text. Search hits mark OCR and reads list `ocr_pages`. Verify those pages visually before quoting. OCR is excluded from automatic verbatim verification. This path does not reconstruct tables, formulas or semantic embeddings. For OCR failures check the Windows helper and run `research-library native backfill --retry-failed` after repair. The PDFium subprocess limits do not constrain Windows GPU memory.

To disconnect, remove the Windows MCP entry and run `systemctl --user disable --now anrl-wsl-worker`. Preserve library data and backups separately.

## Full semantic stack on WSL

Use this profile in addition to the local worker. It runs RAGFlow and its storage services on the CPU. The embedding and MinerU services share a GPU. The native page cache and its DirectML helper remain independent.

The AMD WSL profile uses DXG and the configured host WSL library directory. It checks the GPU architecture, device wheel, BF16 multiplication and batch normalization inside a container. This path has been exercised with a Radeon RX 9070 XT. For mixed-vendor hosts, set `gpu.vendor` to `amd` or `nvidia` to override detection. Use a local Linux filesystem for the library and stack. See [deployment settings](deployment.md) for first startup and maintenance.

For a restored archive with a new independent semantic service, set `services.ragflow.dataset` to a new name before enabling semantic search. Check the restored database and archive, then launch the worker and run `research-library reindex` once. Track the rebuild with `research-library index-progress`.

The progress command counts the primary dataset only. The global doctor queue retains historical failures from restored datasets. A job in `retry_wait` can be an ordinary poll while MinerU works. The window limits outstanding index jobs across workers without limiting the number of PDFs queued. New PDFs still get local extraction first. Keep WSL running during the rebuild. After shutdown the worker resumes when the distro starts. Docker services use the existing restart policy. Stop the worker before deliberately taking the stack offline for maintenance.

ROCm uses PyTorch's `cuda` interface on AMD. The health response should name the actual GPU and show a ROCm torch build. The 7.14 runtime can keep CPU threads busy even with idle GPU contexts. Check `docker stats` when budgeting host resources. The ROCm overlay pins the DXG bridge separately for dual-GPU WSL machines and supplies the missing integer types to the MIOpen runtime compiler. The bridge and the container smoke test are installed by `services/rocm/install.sh`. Run it during a maintenance window with model services stopped.
