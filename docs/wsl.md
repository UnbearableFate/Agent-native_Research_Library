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
