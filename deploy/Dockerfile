# EvalGo web app (trusted side). The harness runs separately, in the isolated VM.

# Build the front end (decision 006). Node is only used here; the running image has none.
FROM node:24.11.1-slim AS web
WORKDIR /src/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.12-slim
# git: the app reads a local repository's last commit to connect it (read-only; decision O24).
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/sigstore/cosign/cosign:v2.6.1 /ko-app/cosign /usr/local/bin/cosign
COPY --from=ghcr.io/astral-sh/uv:0.9.7 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY evalgo ./evalgo
COPY --from=web /src/evalgo/web/static/app ./evalgo/web/static/app
COPY evaluators ./evaluators
COPY evidence ./evidence
COPY gate ./gate
COPY keys ./keys
COPY skills ./skills
COPY contract ./contract
COPY docs ./docs
COPY adapters ./adapters
COPY boundary/templates ./boundary/templates
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER 65534:65534
EXPOSE 8080
CMD ["python", "-m", "evalgo.cli", "serve", "--host", "0.0.0.0", "--port", "8080"]
