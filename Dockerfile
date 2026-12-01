FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b

RUN apt-get update && apt-get install -y --no-install-recommends git rsync zstd \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY deploy/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY pyproject.toml README.md LICENSE ./
COPY kifu ./kifu
RUN pip install --no-cache-dir --no-deps .
ENV PYTHONUNBUFFERED=1 KIFU_CONFIG=/config/config.toml HOME=/tmp
USER 1000:1000
EXPOSE 8765
CMD ["kifu", "serve"]
