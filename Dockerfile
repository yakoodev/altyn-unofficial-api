FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/altyn
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY VERSION ./
COPY app ./app
COPY deploy/entrypoint.sh /usr/local/bin/altyn-entrypoint
RUN chmod 755 /usr/local/bin/altyn-entrypoint \
    && useradd -r -u 10001 altyn && mkdir -p /data && chown altyn /data
USER altyn
VOLUME /data
EXPOSE 8080
ENTRYPOINT ["altyn-entrypoint"]
