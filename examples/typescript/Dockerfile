FROM node:25-slim
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund
COPY src ./src
USER 65534:65534
CMD ["node", "src/server.ts"]
