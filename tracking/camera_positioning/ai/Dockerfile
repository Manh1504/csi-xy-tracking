FROM python:3.12-slim-bookworm
ARG TORCH_CHANNEL=cpu
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 ca-certificates && rm -rf /var/lib/apt/lists/*
RUN case "$TORCH_CHANNEL" in cpu|cu128) ;; *) exit 2;; esac && pip install --no-cache-dir torch==2.8.0 torchvision==0.23.0 --index-url "https://download.pytorch.org/whl/${TORCH_CHANNEL}"
WORKDIR /app
COPY ai/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt && pip check
COPY shared shared
COPY ai ai
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 YOLO_CONFIG_DIR=/tmp/ultralytics XDG_CACHE_HOME=/tmp/cache HOME=/tmp
CMD ["python","-m","ai.service"]
