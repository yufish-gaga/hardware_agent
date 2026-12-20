FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

ARG ROBOLOG_INSTALL_EXTRAS=""
ARG ROBOLOG_ENABLE_OCR="false"
RUN if [ "$ROBOLOG_ENABLE_OCR" = "true" ]; then \
      apt-get update && apt-get install -y --no-install-recommends \
        poppler-utils tesseract-ocr tesseract-ocr-eng tesseract-ocr-chi-sim \
      && rm -rf /var/lib/apt/lists/*; \
    fi

COPY pyproject.toml README.md alembic.ini requirements.lock ./
COPY packages ./packages
COPY apps ./apps
COPY migrations ./migrations

RUN if [ -n "$ROBOLOG_INSTALL_EXTRAS" ]; then \
      python -m pip install --no-cache-dir -c requirements.lock ".[${ROBOLOG_INSTALL_EXTRAS}]"; \
    else \
      python -m pip install --no-cache-dir -c requirements.lock .; \
    fi

RUN useradd --create-home --uid 10001 robolog \
    && mkdir -p /home/robolog/.cache \
    && chown robolog:robolog /home/robolog/.cache
USER robolog

EXPOSE 8000
CMD ["robolog-api"]
