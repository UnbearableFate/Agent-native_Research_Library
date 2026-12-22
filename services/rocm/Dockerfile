FROM python:3.13-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends \
    libnuma1 libdrm-amdgpu1 libelf1t64 libgomp1 libglib2.0-0t64 libgl1 \
    && rm -rf /var/lib/apt/lists/*
COPY hiprtc.hpp /opt/hiprtc.hpp
