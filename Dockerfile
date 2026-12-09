FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 BAEL_DATABASE=/data/bael.sqlite3
WORKDIR /app
RUN groupadd --gid 10001 bael \
 && useradd --uid 10001 --gid bael --no-create-home bael \
 && install -d -o bael -g bael -m 0700 /data
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py backup.py viro_study.py ./
COPY static/ ./static/
COPY templates/ ./templates/
USER bael
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=4s --start-period=12s \
  CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/healthz', timeout=3).close()"]
CMD ["gunicorn", "--workers", "2", "--bind", "0.0.0.0:8000", "--access-logfile", "-", "--error-logfile", "-", "app:app"]
