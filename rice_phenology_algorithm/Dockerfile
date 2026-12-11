FROM python:3.10-slim-bookworm

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV JAVA_TOOL_OPTIONS="-Dfile.encoding=UTF-8"
ENV PIP_INDEX_URL="https://pypi.tuna.tsinghua.edu.cn/simple"
ENV PIP_TRUSTED_HOST="pypi.tuna.tsinghua.edu.cn"

WORKDIR /app

RUN set -eux; \
    sed -i 's|http://deb.debian.org/debian|https://mirrors.tuna.tsinghua.edu.cn/debian|g' /etc/apt/sources.list.d/debian.sources; \
    sed -i 's|http://deb.debian.org/debian-security|https://mirrors.tuna.tsinghua.edu.cn/debian-security|g' /etc/apt/sources.list.d/debian.sources; \
    apt-get update; \
    apt-get install -y --no-install-recommends openjdk-17-jdk-headless ca-certificates; \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt

RUN python -m pip install --upgrade pip \
    && python -m pip install --no-cache-dir -r /app/requirements.txt

COPY . /app

RUN find /app -name "__pycache__" -type d -prune -exec rm -rf {} + \
    && find /app -name ".pytest_cache" -type d -prune -exec rm -rf {} + \
    && useradd -r -u 10001 appuser \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 19094

CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "19094"]
