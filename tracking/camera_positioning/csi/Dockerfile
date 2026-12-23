FROM python:3.12-slim

WORKDIR /app
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN pip install --no-cache-dir numpy onnxruntime
COPY capture/csi_capture/ capture/csi_capture/
COPY tracking/camera_positioning/csi/ csi/
COPY tracking/camera_positioning/shared/ shared/

EXPOSE 5005/udp 8002/tcp
CMD ["python", "-m", "csi.service"]
