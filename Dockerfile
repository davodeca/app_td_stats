# TradeBattle web service. A Dockerfile rather than Render's native Python
# runtime because the app needs ffmpeg as a system package.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
COPY templates ./templates
COPY static ./static
COPY scripts/start.sh ./scripts/start.sh

RUN chmod +x scripts/start.sh \
    && useradd --create-home appuser \
    && chown -R appuser /srv
USER appuser

# Render sets PORT; 10000 is its default.
EXPOSE 10000
CMD ["./scripts/start.sh"]
