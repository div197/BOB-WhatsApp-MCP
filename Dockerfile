# syntax=docker/dockerfile:1

FROM golang:1.26-bookworm AS bridge-builder
WORKDIR /src/bridge
COPY bridge/go.mod bridge/go.sum ./
RUN go mod download
COPY bridge/ ./
RUN CGO_ENABLED=0 go build -ldflags="-s -w" -o /out/bob-whatsapp-bridge .

FROM python:3.12-slim-bookworm

LABEL org.opencontainers.image.title="BOB WhatsApp MCP" \
      org.opencontainers.image.description="Universal local-first governed WhatsApp MCP server and pure-Go bridge" \
      org.opencontainers.image.source="https://github.com/div197/BOB-WhatsApp-MCP" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BOB_WHATSAPP_HOME=/data \
    BOB_WHATSAPP_TOOLSET=core

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        ffmpeg \
        tini \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE VERSION ./
COPY src ./src
COPY skills ./skills
COPY docs ./docs
COPY --from=bridge-builder /out/bob-whatsapp-bridge /app/src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge

RUN chmod +x /app/src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge \
    && pip install --no-cache-dir . \
    && mkdir -p /data \
    && chmod 700 /data

VOLUME ["/data"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD bob-whatsapp doctor >/dev/null || exit 1

ENTRYPOINT ["tini", "--", "bob-whatsapp"]
CMD ["doctor"]
