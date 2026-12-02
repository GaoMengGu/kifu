FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b

RUN apt-get update && apt-get install -y --no-install-recommends git openssh-client rsync zstd \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 1000 kifu \
    && useradd -u 1000 -g 1000 -d /home/kifu -m -s /bin/sh kifu

WORKDIR /app
COPY deploy/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY pyproject.toml README.md LICENSE ./
COPY kifu ./kifu
RUN pip install --no-cache-dir --no-deps .

ENV PYTHONUNBUFFERED=1 KIFU_CONFIG=/config/config.toml HOME=/home/kifu
USER 1000:1000
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=8)"
CMD ["kifu", "serve"]
