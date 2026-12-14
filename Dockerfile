FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DJANGO_READ_DOT_ENV=false \
    RECOMMENDATION_ENGINE=v2 \
    RECOMMENDATION_SEMANTIC_ENABLED=false

WORKDIR /app

# Create non-root user and private storage directory
RUN addgroup --system app && adduser --system --ingroup app app \
    && mkdir -p /app/private_storage/resumes /app/staticfiles \
    && chown -R app:app /app

COPY requirements-web.txt /app/
RUN pip install --upgrade pip && pip install -r requirements-web.txt

COPY --chown=app:app . /app/

# Collect static assets at build time using a disposable secret
RUN DJANGO_DEBUG=false \
    DJANGO_SECRET_KEY="build-only-placeholder-secret-never-used-at-runtime-0123456789abcdef" \
    DJANGO_ALLOWED_HOSTS=localhost \
    python manage.py collectstatic --noinput

USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz/', timeout=4)"

# gthread workers keep SSE streaming (Coach Chat) responsive without blocking other requests
CMD ["gunicorn", "careercoach.wsgi:application", "--bind", "0.0.0.0:8000", "--worker-class", "gthread", "--workers", "2", "--threads", "4", "--timeout", "120", "--access-logfile", "-"]
