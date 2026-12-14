FROM python:3.12.16-slim-trixie

# Tesseract does the OCR for scanned documents; poppler is not needed (pypdfium2 renders pages).
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
# Download the embedding model at build time so containers start without network access.
ENV FASTEMBED_CACHE_PATH=/opt/fastembed
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5')"

COPY . .
RUN useradd --create-home --uid 10001 app && mkdir -p /data/uploads && chown -R app /data /app /opt/fastembed
USER app
ENV UPLOAD_DIR=/data/uploads PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["uvicorn", "rcm.api:app", "--host", "0.0.0.0", "--port", "8000"]
