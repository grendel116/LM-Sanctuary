FROM node:22-slim AS web-builder

WORKDIR /app
COPY package.json package-lock.json* vite.config.js ./
COPY scripts/buildWeb.js ./scripts/buildWeb.js
COPY packages ./packages
RUN npm install && node scripts/buildWeb.js

FROM python:3.12-slim

WORKDIR /app

# Install system dependencies (git and libsndfile1 for local audio/TTS)
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
COPY packages/shell/__init__.py packages/shell/paths.py packages/shell/setup_env.py ./packages/shell/
RUN python packages/shell/setup_env.py

COPY . .
COPY --from=web-builder /app/dist/web ./dist/web

EXPOSE 5000

CMD ["python", "packages/shell/app.py"]
