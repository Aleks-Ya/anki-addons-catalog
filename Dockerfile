FROM python:3.13.18-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534

COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv

RUN useradd --create-home --uid 1000 user
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev && chown -R user /app

USER user
ENV HOME=/home/user \
    PATH=/app/.venv/bin:$PATH \
    ANKI_CATALOG_HOST=0.0.0.0 \
    PORT=7860

# The in-process MCP server's full-text search; installed at build time, not downloaded on start
RUN python -c "import duckdb; duckdb.connect().execute('INSTALL fts')"

# The commit, for /healthz; /deploy passes it (fly deploy --build-arg GIT_SHA=<sha>)
ARG GIT_SHA=""
ENV ANKI_CATALOG_COMMIT=$GIT_SHA

EXPOSE 7860
CMD ["anki-addons-catalog"]
