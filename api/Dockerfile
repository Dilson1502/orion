FROM python:3.13-slim-bookworm AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Lint and test: docker build --target test ./api
FROM base AS test
COPY requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY . .
RUN ruff check . && ruff format --check . && pytest -q -p no:cacheprovider

FROM base AS runtime
COPY orion ./orion
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"]
# One worker on purpose: metrics and the feed cache live in this process's memory.
# The app logs its own requests, with IDs, so uvicorn's access log would repeat them.
CMD ["uvicorn", "orion.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
