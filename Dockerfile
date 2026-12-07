FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    METRO_DB_PATH=/data/metrology.db

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY run.py .

RUN mkdir -p /data
VOLUME ["/data"]

EXPOSE 8000

# gunicorn 多 worker 下 SQLite 为本地文件、写少读多,足够本场景使用
CMD ["gunicorn", "--bind=0.0.0.0:8000", "--workers=2", "--timeout=60", "run:app"]
