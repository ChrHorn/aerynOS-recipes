# -- build boulder/moss ---
FROM rust:1-slim-trixie AS builder

# Build dependencies
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/casey/just:latest /just /usr/local/bin/just

# Build boulder/moss
RUN git clone https://github.com/aerynOS/os-tools.git /os-tools

WORKDIR /os-tools

ENV HOME=/root
RUN MODE=release just get-started


# -- create final image ---
FROM debian:trixie-slim AS final

# Runtime dependencies
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
        iproute2 \
        jq \
    && rm -rf /var/lib/apt/lists/*

# Install yq
ADD --chmod=755 \
    https://github.com/mikefarah/yq/releases/latest/download/yq_linux_amd64 \
    /usr/local/bin/yq

# Copy binaries
COPY --from=builder /root/.local/bin/boulder /usr/local/bin/boulder
COPY --from=builder /root/.local/bin/moss /usr/local/bin/moss

# Copy Boulder data and configuration
COPY --from=builder /root/.local/share/boulder /root/.local/share/boulder
COPY --from=builder /root/.config/boulder /root/.config/boulder

# Configure subordinate UIDs/GIDs for rootless builds
RUN touch /etc/subuid /etc/subgid \
    && usermod --add-subuids 1000000-1065535 \
               --add-subgids 1000000-1065535 root

# Configure Boulder directories
ENV HOME=/root
ENV BOULDER_ARGS="--data-dir=/root/.local/share/boulder --config-dir=/root/.config/boulder --moss-root=/root/.cache/boulder"

WORKDIR /recipes
