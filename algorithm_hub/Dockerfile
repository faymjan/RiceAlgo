ARG BASE_IMAGE=python:3.11.10-slim-bookworm
FROM ${BASE_IMAGE}
ARG GIT_COMMIT=unknown
ARG PLATFORM_RELEASE=dev
LABEL org.opencontainers.image.source="https://github.com/faymjan/rice-algorithms" \
      org.opencontainers.image.revision="${GIT_COMMIT}" \
      org.opencontainers.image.version="${PLATFORM_RELEASE}"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    ALGORITHM_GIT_COMMIT=${GIT_COMMIT} PLATFORM_RELEASE=${PLATFORM_RELEASE}
WORKDIR /app
COPY algorithm_hub/requirements.txt /app/algorithm_hub/requirements.txt
RUN python -m pip install --no-cache-dir --disable-pip-version-check -r /app/algorithm_hub/requirements.txt
COPY algorithm_hub /app/algorithm_hub
COPY algorithm_runtime ./algorithm_runtime
RUN useradd --system --uid 10001 --create-home appuser \
    && mkdir -p /var/lib/rice-platform /srv/rice-platform/assets /srv/rice-platform/artifacts \
    && chown -R appuser:appuser /app /var/lib/rice-platform /srv/rice-platform
USER 10001
EXPOSE 33456
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:33456/health', timeout=3).read()"
CMD ["python", "-m", "uvicorn", "algorithm_hub.main:app", "--host", "0.0.0.0", "--port", "33456", "--no-access-log"]
