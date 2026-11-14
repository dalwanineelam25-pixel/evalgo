# Lab Knowledge agent (plain JavaScript), built unchanged from its baseline tag.
FROM node:25-slim
WORKDIR /agent
COPY agent/ /agent/
RUN npm ci --omit=dev --no-audit --no-fund && mkdir /state && chown 65534:65534 /state
USER 65534:65534
CMD ["node", "src/server.js"]
