FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

RUN pip install --no-cache-dir uv

WORKDIR /app

# Optional extras, e.g. `--extra nlp` for the news worker's sentiment labels (ADR 0020); the API
# image leaves it empty, so it stays small.
ARG UV_EXTRAS=""

# Dependencies first, so code changes don't reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project $UV_EXTRAS

COPY src ./src
RUN uv sync --frozen --no-dev $UV_EXTRAS

# No secrets are baked in: settings come from the environment at run time (see docker-compose.yml).
# HF_HOME is where downloaded models are cached; compose mounts a volume there.
RUN useradd --system --no-create-home stockpad \
    && mkdir -p /cache/hf && chown stockpad /cache/hf
ENV HF_HOME=/cache/hf
USER stockpad

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"

CMD ["uvicorn", "stockpad.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
