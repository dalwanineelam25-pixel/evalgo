# Lab ITSM agent, built unchanged from its frozen baseline tag.
# The build context is a `git archive` of the tag (see build.sh): EvalGo
# never edits the agent's source, and the exact commit is recorded.
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.7 /uv /usr/local/bin/uv
WORKDIR /agent
COPY agent/ /agent/
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1
RUN uv sync --frozen --no-dev && chmod -R a+rX /agent /opt/venv \
    && mkdir /state && chown 65534:65534 /state
ENV PATH=/opt/venv/bin:$PATH
USER 65534:65534
