FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY worker/pyproject.toml ./worker/pyproject.toml
COPY worker/app ./worker/app
RUN python -m pip install --no-cache-dir ./worker

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--app-dir", "worker", "--host", "0.0.0.0", "--port", "8000"]
