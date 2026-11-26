FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    git ca-certificates build-essential \
    && rm -rf /var/lib/apt/lists/*

# iLEAPP in its own virtual environment, at a pinned release.
ARG ILEAPP_VERSION=v2026.4.7
RUN git clone --depth 1 --branch ${ILEAPP_VERSION} https://github.com/abrignoni/iLEAPP.git /ileapp \
    && python -m venv /ileapp/.venv \
    && /ileapp/.venv/bin/pip install --no-cache-dir -r /ileapp/requirements.txt \
    && (cd /ileapp && /ileapp/.venv/bin/python admin/scripts/fetch_unifiedlog_iterator.py \
        || echo "unifiedlog_iterator not fetched; Unified Log artifacts will not run")
ENV ILEAPP_DIR=/ileapp
ENV ILEAPP_PYTHON=/ileapp/.venv/bin/python

WORKDIR /openrelik
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
COPY uv.lock pyproject.toml .python-version ./
RUN uv sync --locked --no-install-project --no-dev
COPY . ./
RUN uv sync --locked --no-dev
ENV PATH="/openrelik/.venv/bin:$PATH"

CMD ["celery", "--app=src.app", "worker", "--task-events", "--concurrency=1", "--loglevel=INFO"]
