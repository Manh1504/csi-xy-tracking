FROM python:3.12-slim-bookworm
WORKDIR /app
COPY shared shared
COPY backend backend
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
CMD ["python","-m","backend.service"]
