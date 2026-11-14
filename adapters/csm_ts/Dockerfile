# Lab CSM agent (TypeScript, Fastify), built unchanged from its baseline tag.
# Full image: better-sqlite3 compiles from source on linux/arm64 with Node 25.
FROM node:25-bookworm
WORKDIR /agent
COPY agent/ /agent/
RUN npm ci --no-audit --no-fund && mkdir /state && chown 65534:65534 /state
USER 65534:65534
