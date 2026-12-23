# Build: docker build --build-context registry=../../agent-registry \
#   --build-context sdk=../../agent-registry-sdk --build-context catalog=../../agent-catalog \
#   -t audit-jobs .
FROM ghcr.io/astral-sh/uv@sha256:10787c682e4184e4f290de1171fd4703dc63de99221f10fe1c99002ce7fa9acc AS uv

FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS build
COPY --from=uv /uv /bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1
WORKDIR /src/platform-ops/audit-jobs
COPY --from=sdk pyproject.toml README.md LICENSE /src/agent-registry-sdk/
COPY --from=sdk src /src/agent-registry-sdk/src
COPY --from=registry pyproject.toml README.md /src/agent-registry/
COPY --from=registry src /src/agent-registry/src
COPY --from=registry sql /src/agent-registry/sql
COPY --from=registry catalogs /src/agent-registry/catalogs
# Only catalog_kit.digest is used.
COPY --from=catalog pyproject.toml README.md /src/agent-catalog/
COPY --from=catalog catalog_kit /src/agent-catalog/catalog_kit
COPY --from=catalog tools /src/agent-catalog/tools
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY audit_jobs ./audit_jobs
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY --from=build /opt/venv /opt/venv
RUN useradd --uid 10001 --no-create-home app
USER 10001
CMD ["audit-jobs", "--help"]
