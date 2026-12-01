FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

# Chromium for «Сайт и заявки» (integrations/browser.py): Debian's package, not Playwright's download
RUN apt-get update && apt-get install -y --no-install-recommends chromium fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*
ENV BROWSER_EXECUTABLE=/usr/bin/chromium

# dependencies before the code: a code change rebuilds from COPY below, not from pip.
# vision: CPU-only torch (the default wheel drags in GBs of CUDA); CLIP models baked in so the worker never downloads
ENV HF_HOME=/app/.hf
COPY pyproject.toml ./
RUN mkdir autotarget simulator && touch autotarget/__init__.py simulator/__init__.py \
 && pip install -e ".[vision]" --extra-index-url https://download.pytorch.org/whl/cpu \
 && python -c "from sentence_transformers import SentenceTransformer as S; \
S('clip-ViT-B-32', device='cpu'); S('sentence-transformers/clip-ViT-B-32-multilingual-v1', device='cpu')" \
 && rm -rf autotarget simulator

# editable: code, templates and prompts run from /app, so BASE_DIR and file lookups match local dev
COPY autotarget ./autotarget
COPY simulator ./simulator
COPY manage.py ./
RUN python -c "from simulator import vision; assert vision._models()"
RUN DJANGO_DEBUG=1 TOKEN_ENCRYPTION_KEY=build python manage.py collectstatic --noinput

# media/ belongs to the app user: a fresh named volume copies this ownership, so photo uploads can write there
RUN useradd --create-home app && mkdir -p /app/media && chown app:app /app/media
USER app
EXPOSE 8000
CMD ["gunicorn", "autotarget.config.wsgi", "--bind", "0.0.0.0:8000", "--workers", "3", "--access-logfile", "-"]
