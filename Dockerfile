FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TENDER_RADAR_DB=/data/tender_radar.db

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY tender_radar/ ./tender_radar/
COPY config/ ./config/
COPY docker-entrypoint.sh .
RUN chmod +x docker-entrypoint.sh && mkdir -p /data

# Bid packs are written here. On Fly this lives on the same volume as the DB
# so drafts survive a restart.
ENV TENDER_RADAR_OUT=/data/bids

EXPOSE 8080
ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["sh", "-c", "uvicorn tender_radar.web.app:app --host 0.0.0.0 --port ${PORT:-8080}"]
