FROM node:24-bookworm-slim AS ui
WORKDIR /build/frontend
COPY frontend/package*.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

WORKDIR /app

# Install Python dependencies (psycopg2-binary needs no system libs)
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --upgrade pip==26.3 \
    && python -m pip install --no-cache-dir --require-hashes -r requirements.txt

# Copy application code
COPY . .
# Outside the development /app bind mount so Compose can serve built assets.
COPY --from=ui /build/app/static/assistant /opt/assistant
ENV ASSISTANT_ASSETS=/opt/assistant
RUN chmod +x entrypoint.sh

# Create non-root user
RUN useradd --create-home appuser && chown -R appuser:appuser /app
USER appuser

# Render uses its own health check via the healthCheckPath in render.yaml
EXPOSE 8000
ENTRYPOINT ["./entrypoint.sh"]
