# The long codes after "@" fix the exact version of each image. Dependabot updates them.
FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

# Stage 1 installs the packages. Only the finished .venv folder is taken from it.
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS builder
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# The packages come first, so a change in our own code does not install them again.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY LICENSE ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

# Stage 2 is the image that runs.
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
WORKDIR /app
# These files belong to root, so the program cannot change its own code.
COPY --from=builder /app/.venv ./.venv
COPY sources.toml ./
# "data" is the only folder where the program may write.
RUN useradd --uid 1000 --no-create-home --shell /usr/sbin/nologin radar \
    && mkdir data && chown radar:radar data
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    RADAR_REPORT_FILE=data/report.html
USER 1000:1000
ENTRYPOINT ["radar"]
CMD ["--help"]
