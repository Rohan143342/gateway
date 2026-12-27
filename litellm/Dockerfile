FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=UTC

RUN useradd --create-home --shell /bin/bash appuser
WORKDIR /app

COPY requirements.lock /app/requirements.lock
RUN pip install --no-cache-dir --require-hashes -r /app/requirements.lock
# LiteLLM 1.114.0 imports the A2A resolver during startup even when A2A is unused.
RUN pip install --no-cache-dir a2a-sdk==1.4.1

COPY config.yaml /app/config.yaml
USER appuser

EXPOSE 4000
CMD ["litellm", "--config", "/app/config.yaml", "--host", "0.0.0.0", "--port", "4000"]
