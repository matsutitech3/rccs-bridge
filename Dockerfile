# Multi-arch: builds natively on linux/arm64 (Windows 11 on Arm via Docker Desktop/WSL2) and linux/amd64.
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    BRIDGE_DB=/var/lib/bridge/bridge.db TZ=Asia/Tokyo

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

RUN useradd --uid 10001 --create-home bridge \
    && mkdir -p /var/lib/bridge && chown bridge:bridge /var/lib/bridge
COPY --chown=bridge:bridge bridge ./bridge
COPY --chown=bridge:bridge data ./data
COPY --chown=bridge:bridge docs ./docs
COPY --chown=bridge:bridge tests ./tests
USER bridge

EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/api/health',timeout=4).status==200 else 1)"
CMD ["uvicorn", "bridge.api:app", "--host", "0.0.0.0", "--port", "8080"]
