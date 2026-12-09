# ADR 0002: embedding + MinerU run inside the compose network

**Status:** accepted. The host firewall (ufw, INPUT DROP) blocks container→host traffic and we do not
change firewall rules. Host-side services were therefore unreachable from RAGFlow. The adapter and
MinerU run as compose services on stock `python:3.13-slim`, mounting the host uv venvs read-only
(avoids building ~10 GB torch images on a nearly full root disk). Home is root-squashed NFS, so
bind-mount directories live in `~/research-library-stack` (world-traversable) and the registry uses
SQLite's DELETE journal on NFS (WAL on local disks; detected from `/proc/self/mountinfo`).
Portable alternative: build ordinary images from the repo.
