FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Create non-root user and writable logs directory
RUN groupadd --gid 10001 finguard \
    && useradd --uid 10001 --gid finguard --shell /bin/bash --create-home finguard \
    && mkdir -p /app/logs \
    && chown -R finguard:finguard /app

COPY requirements.txt /app/requirements.txt
RUN pip install --upgrade pip && pip install -r /app/requirements.txt

COPY --chown=finguard:finguard app /app/app
COPY --chown=finguard:finguard semantic /app/semantic
COPY --chown=finguard:finguard evals /app/evals
COPY --chown=finguard:finguard db /app/db

USER finguard

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
