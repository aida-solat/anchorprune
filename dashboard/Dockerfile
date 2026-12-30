# AnchorPrune read-only dashboard image (v0.9). Build context: ./dashboard.
FROM node:20-slim AS base

ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci --include=dev

COPY . .
RUN npm run build

EXPOSE 3000

CMD ["npm", "run", "start"]
