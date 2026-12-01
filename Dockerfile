FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY pyproject.toml ./
COPY autotarget ./autotarget
COPY simulator ./simulator
COPY manage.py ./
# editable: code, templates and prompts run from /app, so BASE_DIR and file lookups match local dev
# vision: CPU-only torch (the default wheel drags in GBs of CUDA); CLIP models baked in so the worker never downloads
ENV HF_HOME=/app/.hf
RUN pip install -e ".[vision]" --extra-index-url https://download.pytorch.org/whl/cpu \
 && python -c "from simulator import vision; assert vision._models()"
RUN DJANGO_DEBUG=1 TOKEN_ENCRYPTION_KEY=build python manage.py collectstatic --noinput

# media/ belongs to the app user: a fresh named volume copies this ownership, so photo uploads can write there
RUN useradd --create-home app && mkdir -p /app/media && chown app:app /app/media
USER app
EXPOSE 8000
CMD ["gunicorn", "autotarget.config.wsgi", "--bind", "0.0.0.0:8000", "--workers", "3", "--access-logfile", "-"]
