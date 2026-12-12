FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    IRSIMULATOR_HOST="0.0.0.0" \
    IRSIMULATOR_PORT="8765"

RUN groupadd --gid 10001 irsimulator \
    && useradd --uid 10001 --gid 10001 --create-home --no-log-init irsimulator \
    && mkdir /data \
    && chown irsimulator:irsimulator /data
WORKDIR /app
COPY irsimulator ./irsimulator

USER irsimulator
VOLUME ["/data"]

EXPOSE 8765
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8765/health', timeout=2).read()"]
CMD ["python", "-m", "irsimulator", "--profiles", "/data/profiles.json", "serve", "--host", "0.0.0.0"]

