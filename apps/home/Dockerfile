# Every UniFi MCP server for the home plus the relay, in one container.
# Needs no published port: the relay dials out, and the servers listen inside only. The control page listens on
# 8443 once it is turned on, and is reached from outside only if that port is published.
FROM python:3.15-slim AS build
WORKDIR /app
# Each package's own version, from `python3 scripts/package_versions.py --home`.
ARG PACKAGE_VERSIONS=SETUPTOOLS_SCM_PRETEND_VERSION=0.0.0.dev0
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
RUN pip install --no-cache-dir uv
COPY pyproject.toml uv.lock ./
COPY packages/unifi-core packages/unifi-core
COPY packages/unifi-mcp-shared packages/unifi-mcp-shared
COPY packages/unifi-mcp-relay packages/unifi-mcp-relay
COPY apps/network apps/network
COPY apps/protect apps/protect
COPY apps/access apps/access
COPY apps/drive apps/drive
COPY apps/innerspace apps/innerspace
COPY apps/home apps/home
RUN env $PACKAGE_VERSIONS uv sync --frozen --no-dev --no-editable --package unifi-mcp-home

FROM python:3.15-slim
COPY --from=build /app/.venv /app/.venv
RUN useradd --uid 1000 --create-home unifi \
 && install -d -o unifi -g unifi -m 0700 /config \
 && for command in setup page status; do \
      printf '#!/bin/sh\nexec /app/.venv/bin/unifi-mcp-home %s\n' "$command" >"/usr/local/bin/$command"; \
      chmod 755 "/usr/local/bin/$command"; \
    done \
 && ln -s /app/.venv/bin/unifi-mcp-home /usr/local/bin/unifi-mcp-home
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1
USER unifi
WORKDIR /home/unifi
VOLUME /config
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s CMD ["unifi-mcp-home", "health"]
ENTRYPOINT ["unifi-mcp-home"]
CMD ["run"]
