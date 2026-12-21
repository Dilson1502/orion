# Orion

FastAPI earthquake API instrumented with OpenTelemetry. Metrics go to Prometheus, logs to Loki
and traces to Tempo, and one realtime Grafana dashboard shows all three. All in Docker.
**The owner is using this repo to learn instrumentation in Python**, so clarity beats
cleverness.

## Layout

- `api/orion/`: the `orion` package, one subpackage per responsibility
  - `main.py` wires the packages into the app and holds no logic; `config.py` reads settings
  - `earthquakes/`: `geo.py` (pure functions), `feed.py` (USGS client and cache), `routes.py`
  - `ratelimit/`: `limiter.py` (per-client-IP counting, pure), `guard.py` (the FastAPI
    dependency that enforces it and records each decision)
  - `telemetry/`: `instruments.py` (every metric instrument), `logs.py` (request IDs, logs to
    Loki), `tracing.py` (spans to Tempo), `middleware.py` (per-request measuring, client IP),
    `routes.py` (`/health`, `/metrics`)
- `api/tests/`: pytest, one `test_<area>.py` per area; helpers in `support.py`; USGS is always
  faked, never called
- `monitoring/prometheus/`: scrape config and alert rules
- `monitoring/loki/`: log storage config
- `monitoring/tempo/`: trace storage config
- `monitoring/grafana/`: provisioned datasources and dashboard JSON
- `docker-compose.yml`: api :8000, prometheus :9090, loki :3100, tempo :3200,
  grafana :3000, bound to localhost
- `lab/rate-limit/`: a script that floods the API from one client IP, and a walkthrough

## Commands

Local Python may be older than FastAPI supports, so lint and tests run in Docker:

```sh
docker build --target test ./api                  # ruff + pytest; fails if either fails
docker compose up -d --build --wait               # start the stack
python .claude/skills/verify-stack/verify.py      # end-to-end check, standard library only
docker compose down                               # stop (add -v to erase metric and log history)
```

## Rules

- Instrument with the OpenTelemetry API, by hand. Do not add `opentelemetry-instrumentation-*`
  packages, and keep FastAPI's native metrics off (`telemetry={"metrics": False}`): seeing how
  each metric works is the point of the repo, and both would double-count requests.
- `prometheus_client` is only the output format behind `/metrics`. Never create metrics with it.
- Define instruments only in `api/orion/telemetry/instruments.py`. Record them where the event
  happens.
- Attribute values must come from a small fixed set. Never use raw paths, coordinates,
  earthquake IDs or error messages: every distinct value creates a new time series.
- Use OpenTelemetry semantic-convention names where one exists; otherwise `orion.<thing>`.
  Set `unit` (`s`, `{request}`) and leave unit and `_total` out of the name. The exporter adds
  them: `orion.feed.fetch.duration` becomes `orion_feed_fetch_duration_seconds`.
- Metrics say that something is wrong; logs say why. Details that cannot be metric attributes,
  such as the request ID, exact error or real path, go in a log beside the metric.
- Log with `logger` from `orion.telemetry.logs`, passing `extra={...}` with the same names and values
  as the metric's attributes. The request ID is added automatically.
- Never log query strings or coordinates: they reveal the user's location.
- The API must keep working when Loki or Tempo is down.
- Open spans by hand with `telemetry.tracer`, around a step worth seeing in a trace. Span
  attributes may be unique (IP, path), like log attributes, but never coordinates or query strings.
- Client IPs go in logs and spans (`client.address`), never in metric attributes.
- Rate limit: 3 requests per client IP per 5 minutes on `/earthquakes/near-me`. The stack trusts
  `X-Forwarded-For` so scripts can play several clients; `verify.py` and the lab rely on it.
- The dashboard covers API health only, not seismic activity.
- Dashboards live in JSON. Edits made in the Grafana UI are lost unless copied to the file.
- Run one uvicorn worker. Metrics and the feed cache live in process memory, so with more
  workers each scrape would see only one of them.
- Pin exact versions for packages and image tags.
- Import by full path (`from orion.telemetry.logs import logger`); ruff rejects relative imports.
  Each subpackage has one responsibility; keep a concept in one module rather than splitting it.
- Type-hint every function argument and return value, tests and scripts included; ruff's `ANN`
  rules enforce it in `api/`.
- Name functions with imperative verbs (`find_nearest`, `enforce_rate_limit`). Docstrings start
  with an imperative verb too, and list `Args:`, `Returns:` and `Raises:` when not obvious.

## Done means

The test build passes and, if the API, metrics or monitoring changed, `verify.py` passes
against a freshly built stack. When adding instrumentation, explain to the owner why that
instrument type and those attributes were chosen.

## Skills and agents

- `/verify-stack` checks the running stack end to end; `/observability` covers instruments,
  spans, panels and alerts
- `telemetry-reviewer` reviews changes and is read-only
