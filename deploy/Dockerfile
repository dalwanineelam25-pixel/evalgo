# EvalGo web app (trusted side). The harness runs separately, in the isolated VM.
FROM python:3.12-slim
COPY --from=ghcr.io/sigstore/cosign/cosign:v2.6.1 /ko-app/cosign /usr/local/bin/cosign
COPY --from=ghcr.io/astral-sh/uv:0.9.7 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY evalgo ./evalgo
COPY evaluators ./evaluators
COPY evidence ./evidence
COPY gate ./gate
COPY keys ./keys
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER 65534:65534
EXPOSE 8080
CMD ["python", "-m", "evalgo.cli", "serve", "--host", "0.0.0.0", "--port", "8080"]
