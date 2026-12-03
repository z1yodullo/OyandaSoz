# --- Этап 1: сборка CSS (Tailwind) и htmx. Node в итоговый образ не попадает. ---
FROM node:22-alpine AS frontend
WORKDIR /build
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend ./frontend
COPY templates ./templates
COPY apps ./apps
RUN npm run build

# --- Этап 2: Python-приложение ---
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# gettext — для compilemessages (переводы); fonts-dejavu-core — кириллица в PDF (акты сверки)
RUN apt-get update \
    && apt-get install -y --no-install-recommends gettext fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# dev-зависимости (pytest) ставим по умолчанию, чтобы тесты запускались в контейнере
ARG REQUIREMENTS=requirements/dev.txt
COPY requirements ./requirements
RUN pip install -r ${REQUIREMENTS}

COPY . .
COPY --from=frontend /build/static/dist ./static/dist

# Папки под volumes создаём заранее с правильным владельцем,
# иначе именованный volume окажется принадлежащим root
RUN sed -i 's/\r$//' docker/entrypoint.sh \
    && chmod +x docker/entrypoint.sh \
    && useradd --create-home --uid 1000 app \
    && mkdir -p /app/media /app/private_media /app/staticfiles \
    && chown -R app:app /app

USER app

EXPOSE 8000
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["daphne", "-b", "0.0.0.0", "-p", "8000", "config.asgi:application"]
