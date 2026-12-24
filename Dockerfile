# syntax=docker/dockerfile:1
# API and worker image. Build: docker build -t wisen-modelmigration .
FROM python:3.12-slim AS build
WORKDIR /src
RUN pip install --no-cache-dir build
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN python -m build --wheel --outdir /dist

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    WMM_ENV=production
RUN useradd --system --uid 10001 --create-home --home-dir /home/wmm wmm
# The wheel is mounted for this one step only, so it never lands in an image layer.
RUN --mount=type=bind,from=build,source=/dist,target=/wheels \
    pip install --no-cache-dir "$(ls /wheels/*.whl)[all]"
USER wmm
WORKDIR /home/wmm
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=4).status == 200 else 1)"
# Graceful shutdown: uvicorn drains in-flight requests on SIGTERM.
CMD ["uvicorn", "--factory", "wisen_modelmigration.api.app:create_app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--no-server-header", "--timeout-graceful-shutdown", "20"]
