FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=UTC

RUN useradd --create-home --shell /bin/bash appuser
WORKDIR /app

COPY gateway/requirements.lock /app/requirements.lock
RUN pip install --no-cache-dir --require-hashes -r /app/requirements.lock && \
    python -c "import tiktoken; tiktoken.get_encoding('o200k_base')"

COPY gateway/app /app/app
COPY migrations /app/migrations

USER appuser

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2", "--proxy-headers"]
