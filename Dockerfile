# trajectory-gate: `tg` as the entrypoint, for CI outside GitHub, and the viewer on port 8070.
#   docker build -t trajectory-gate:dev .
#   docker run --rm -v "$PWD:/work" -w /work -e ANTHROPIC_API_KEY trajectory-gate:dev check --cases cases
#   docker compose up --build          # the viewer over the bundled examples, no key needed
#   docker run -e PUBLIC_MODE=1 -p 127.0.0.1:8070:8070 trajectory-gate:dev
#                                      # the hosted try-it: visitors bring their own key; behind a TLS proxy
# Builds for linux/amd64 and linux/arm64 alike (CI builds both).
# To gate your own agent, build FROM this image and add your agent's dependencies with
#   RUN uv pip install --python /app/.venv/bin/python <your packages>
FROM python:3.15-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.15-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
RUN useradd --create-home --uid 10001 tg
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
# The approved recordings and a real check report of a drifted build, for the viewer;
# owned by tg so "Run check" in the viewer can write its report there.
COPY --chown=tg:tg examples ./examples
# For public mode, read only: the cases recorded and calibrated with Claude Haiku 5.5, which visitors replay
# on their own key, and the two real checks of them shown as bundled reports.
COPY replay/data/haiku-cases/cases ./replay/data/haiku-cases/cases
COPY replay/data/haiku-cases/check-unchanged ./replay/data/haiku-cases/check-unchanged
COPY replay/data/haiku-cases/check-wobbly ./replay/data/haiku-cases/check-wobbly
COPY results/study-haiku-2026-11-27/cases ./results/study-haiku-2026-11-27/cases
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 TG_HOST=0.0.0.0 TG_PORT=8070 TG_IN_CONTAINER=1
USER tg
EXPOSE 8070
# Checks the viewer; a one-off `tg check` container simply exits before this matters.
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('TG_PORT', '8070')}/healthz\", timeout=4)"]
ENTRYPOINT ["tg"]
CMD ["serve", "--cases", "examples/cases-offline", "--report-dir", "examples/reports/drifted-build"]
