FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN groupadd --system app \
    && useradd --system --gid app --home-dir /app --no-create-home app \
    && mkdir -p /app/received_files \
    && chown app:app /app/received_files

COPY backend/requirements.txt /tmp/requirements.txt
RUN python -c "from pathlib import Path; p = Path('/tmp/requirements.txt'); p.write_text(p.read_text(encoding='utf-16'), encoding='utf-8')" \
    && pip install --requirement /tmp/requirements.txt \
    && rm /tmp/requirements.txt

COPY --chown=app:app backend/ /app/backend/

USER app

EXPOSE 8000

CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
