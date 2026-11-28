# Production Cloud Run Container for DhanyaQuant UP (RicePaddyPricePredictor)
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr python3-pil \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8080

WORKDIR /app

COPY backend/ ./backend/
COPY frontend/ ./frontend/
COPY docs/ ./docs/
COPY scripts/ ./scripts/
COPY tests/ ./tests/
COPY data/seed_market_data.json.gz ./data/seed_market_data.json.gz
COPY README.md ./README.md

# Pre-build SQLite database from anonymized market seed & verify test suite before shipping image
RUN python3 -c "from backend.database import rebuild_database; print(rebuild_database(force=True))" \
    && python3 -m unittest discover -s tests -v

EXPOSE 8080

CMD ["python3", "-m", "backend.server"]
