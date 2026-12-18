# Gear Finder, hosted for friends (see docker-compose.yml and README "Hosting for friends").
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    # app mode: config in /data/config/gearfinder, data in /data/gearfinder
    GEARFINDER_APP=1 \
    XDG_CONFIG_HOME=/data/config \
    XDG_DATA_HOME=/data \
    # friends sign in with invite links
    GEARFINDER_HOSTED=1

RUN useradd --create-home --uid 1000 gearfinder \
    && mkdir /data && chown gearfinder:gearfinder /data

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY gearfinder ./gearfinder
COPY addon ./addon
COPY config.example.toml README.md ./

USER gearfinder
VOLUME /data
EXPOSE 8765
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=4)"
CMD ["python", "-m", "gearfinder", "web", "--host", "0.0.0.0", "--port", "8765", "--no-browser"]
