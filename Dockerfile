# syntax=docker/dockerfile:1

ARG PYTHON_IMAGE=python:3.11-slim-bookworm
ARG GO_IMAGE=golang:1.26.12-bookworm

FROM ${PYTHON_IMAGE} AS python-build
WORKDIR /src
COPY pyproject.toml hatch_build.py README.md README_EN.md LICENSE CHANGELOG.md ./
COPY scripts/sync_canonical_package.py scripts/
COPY package_templates/ package_templates/
COPY src/_core/ src/_core/
COPY src/_features/ src/_features/
COPY src/_messaging/ src/_messaging/
RUN python -m venv /opt/fbchat \
    && /opt/fbchat/bin/python -m pip install --no-cache-dir ".[encrypted-storage,socks]" \
    && /opt/fbchat/bin/python -c 'from importlib.metadata import version; print(version("fbchat-v2"))' >/fbchat-version

FROM --platform=$BUILDPLATFORM ${GO_IMAGE} AS bridge-build
ARG TARGETOS
ARG TARGETARCH
WORKDIR /src
COPY bridge-e2ee/go.mod bridge-e2ee/go.sum ./
COPY bridge-e2ee/meta/go.mod bridge-e2ee/meta/go.sum meta/
RUN go mod download
COPY bridge-e2ee/ ./
COPY --from=python-build /fbchat-version /fbchat-version
RUN mkdir -p /out \
    && version="$(cat /fbchat-version)" \
    && CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" \
    go build -trimpath -ldflags="-s -w -X main.bridgeVersion=$version" \
      -o /out/fbchat-bridge-e2ee . \
    && checksum="$(sha256sum /out/fbchat-bridge-e2ee)" \
    && printf '%s\n' "${checksum%% *}" >/out/bridge.sha256

FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.source="https://github.com/m008v/fbchat-v2"
ENV PATH="/opt/fbchat/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    XDG_CONFIG_HOME=/app/.config \
    FBCHAT_E2EE_BIN=/usr/local/bin/fbchat-bridge-e2ee
RUN useradd --uid 10001 --create-home --user-group fbchat \
    && install -d -m 0755 /usr/local/share/fbchat \
    && install -d -m 0700 -o fbchat -g fbchat /app/.state /app/.config
COPY --from=python-build /opt/fbchat /opt/fbchat
COPY --from=bridge-build --chmod=0555 /out/fbchat-bridge-e2ee /usr/local/bin/fbchat-bridge-e2ee
COPY --from=bridge-build --chmod=0444 /out/bridge.sha256 /usr/local/share/fbchat/bridge.sha256
WORKDIR /app
USER fbchat
ENTRYPOINT ["/bin/sh", "-ec", "read -r FBCHAT_E2EE_SHA256 < /usr/local/share/fbchat/bridge.sha256; export FBCHAT_E2EE_SHA256; exec \"$@\"", "fbchat-entrypoint"]
CMD ["python", "-m", "fbchat_v2._starter"]
