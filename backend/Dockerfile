# One image for the API, the Celery worker, the folder watcher and the migrate job.
# Build context is the repository root (so db/init can be included).
ARG GDAL_IMAGE=ghcr.io/osgeo/gdal:ubuntu-small-3.10.3

# ---------- builder: compile Python deps against the image's GDAL ----------
FROM ${GDAL_IMAGE} AS builder
ARG INSTALL_DEV=false
# Visual location (step 3): PyTorch, DINOv2, FAISS, OpenCV; about 1.2 GB. false: the step is off.
ARG INSTALL_VISUAL=true
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3-venv python3-dev python3-pip build-essential \
 && rm -rf /var/lib/apt/lists/*
# --system-site-packages: reuse the image's GDAL Python bindings (osgeo) and numpy.
RUN python3 -m venv --system-site-packages /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY backend/requirements.txt backend/requirements-dev.txt backend/requirements-visual.txt /tmp/
RUN pip install --no-cache-dir --upgrade pip \
 && if [ "$INSTALL_DEV" = "true" ]; then REQ=/tmp/requirements-dev.txt; else REQ=/tmp/requirements.txt; fi \
 && pip install --no-cache-dir --no-binary rasterio -r "$REQ"
RUN if [ "$INSTALL_VISUAL" = "true" ]; then pip install --no-cache-dir -r /tmp/requirements-visual.txt; fi

# ---------- runtime ----------
FROM ${GDAL_IMAGE} AS runtime
# Tesseract OCR for pipeline step 2. Language packs: English, Malayalam, Arabic (override at build time).
ARG TESSERACT_LANGS="eng mal ara"
# Microsoft ODBC Driver 18, needed only when DATABASE_URL points at SQL Server (mssql+pyodbc).
# Downloads from packages.microsoft.com: build with --build-arg MSSQL_ODBC=false where that is blocked.
ARG MSSQL_ODBC=true
RUN apt-get update \
 && apt-get install -y --no-install-recommends unixodbc tesseract-ocr $(for l in $TESSERACT_LANGS; do printf 'tesseract-ocr-%s ' "$l"; done) \
 && if [ "$MSSQL_ODBC" = "true" ]; then \
      apt-get install -y --no-install-recommends curl ca-certificates \
      && . /etc/os-release \
      && curl -fsSL -o /tmp/ms.deb "https://packages.microsoft.com/config/ubuntu/${VERSION_ID}/packages-microsoft-prod.deb" \
      && dpkg -i /tmp/ms.deb && rm /tmp/ms.deb \
      && apt-get update && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18; \
    fi \
 && rm -rf /var/lib/apt/lists/*
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
RUN (userdel -r ubuntu 2>/dev/null || true) \
 && groupadd --gid 1000 app && useradd --uid 1000 --gid app --create-home app
COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
COPY backend/ /app/
COPY db/init/ /app/db_init/
# /var/lib/sic: the SQLite database (a volume; created here so the app user owns it)
RUN chmod +x /app/entrypoint.sh && chown -R app:app /app \
 && mkdir -p /var/lib/sic && chown app:app /var/lib/sic
USER app
EXPOSE 8000
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["api"]
