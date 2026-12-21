# Orion

Orion is a small earthquake API, built to **learn how to instrument a Python service by hand
with OpenTelemetry**. It answers one question, "which recent earthquakes happened near this
point?", using the public USGS feed. Every metric, log line and span it produces is written out
explicitly and explained in comments. You can read exactly how each signal is created, where it
is stored and how Grafana shows it.

## Why Orion was built

Auto-instrumentation packages give you dashboards quickly but hide how they work. Orion does the
opposite:

- **No auto-instrumentation.** Requests are measured by a middleware you can read, not by a
  library that patches the framework.
- **All three signals, side by side.** Metrics say *something is wrong*, logs say *why*, and
  traces show *how* a single request ran. Each event records all three with the same names, so
  you can move from a chart to a log line to a trace.
- **A realistic incident to practise on.** Each client IP may call the API 3 times in
  5 minutes. A [lab](lab/rate-limit/README.md) floods it from one IP, and you use Grafana to find
  when it happened, who did it, and how each refused request was handled.
- **Small enough to read in an evening.** One API route, one dependency (USGS) and one dashboard.

## Stack

| Layer | Component | Version | Role | Port |
| --- | --- | --- | --- | --- |
| API | Python, FastAPI, Uvicorn | 3.13, 0.168.3, 0.58.0 | The earthquake API, one worker | 8000 |
| Instrumentation | OpenTelemetry SDK | 1.46.2 | Metrics, logs and traces, written by hand | |
| Metrics | Prometheus | 3.17.0 | Collects `/metrics` every 5 seconds | 9090 |
| Logs | Loki | 3.7.11 | Receives logs over OTLP every second | 3100 |
| Traces | Tempo | 2.10.11 | Receives spans over OTLP every second | 3200 |
| Dashboards | Grafana | 13.4.0 | One dashboard for all three, plus alerts | 3000 |
| Runtime | Docker Compose | | Runs everything, ports bound to localhost | |

### How the signals flow

```mermaid
flowchart LR
    client(["Client<br/>browser · curl · lab"])
    usgs[("USGS feed")]

    subgraph api["API · FastAPI :8000"]
        app["Orion code<br/>middleware · rate limit · feed"]
        meter["MeterProvider<br/>keeps running totals"]
        logp["LoggerProvider<br/>batches log lines"]
        tracep["TracerProvider<br/>batches spans"]
        endpoint["GET /metrics<br/>Prometheus format"]
        logx["OTLPLogExporter<br/>every 1 s"]
        tracex["OTLPSpanExporter<br/>every 1 s"]
    end

    prom[("Prometheus :9090<br/>metrics · alert rules")]
    loki[("Loki :3100<br/>logs")]
    tempo[("Tempo :3200<br/>traces")]
    grafana["Grafana :3000<br/>one dashboard"]
    you(["You"])

    client -- "HTTP request" --> app
    app -. "response<br/>+ X-Request-ID" .-> client
    app -- "on cache miss" --> usgs

    app -- "metrics" --> meter --> endpoint
    app -- "logs" --> logp --> logx
    app -- "spans" --> tracep --> tracex

    endpoint -- "① PULL<br/>scraped every 5 s" --> prom
    logx -- "② PUSH<br/>OTLP/HTTP" --> loki
    tracex -- "③ PUSH<br/>OTLP/HTTP" --> tempo

    prom -- "PromQL" --> grafana
    loki -- "LogQL" --> grafana
    tempo -- "TraceQL" --> grafana
    grafana --> you
```

Every request is recorded three ways, inside the API process, by the OpenTelemetry SDK:

1. **Metrics are pulled.** Code adds to counters and histograms; the `MeterProvider` only keeps
   running totals in memory. Every 5 seconds Prometheus calls `GET /metrics` and stores what it
   reads. If Prometheus is down, nothing is lost but history: the totals keep growing.
2. **Logs are pushed.** Each `logger.info(...)` line, with its request ID, is batched and sent to
   Loki over OTLP/HTTP about once a second, in the background, so requests never wait for Loki.
3. **Traces are pushed.** Each step of a request is a span; finished spans are batched and sent to
   Tempo the same way. A request that never reaches the feed simply has fewer spans.

Grafana queries all three with their own language: PromQL, LogQL and TraceQL. They share
`service.name="orion-api"`, and every log line carries the `trace_id` of the span open when it was
written, so the dashboard can jump from a chart to a log line to its trace. The response also
carries an `X-Request-ID` header, which finds that request's logs.

## Run it

```sh
docker compose up -d --build --wait
python lab/rate-limit/run.py                                  # play an incident
python .claude/skills/verify-stack/verify.py --traffic 120   # or just keep the charts moving
```

| Open | For |
| --- | --- |
| http://localhost:3000 | The dashboard, no login needed |
| http://localhost:8000/docs | Try the API |
| http://localhost:8000/metrics | The raw numbers behind the dashboard |
| http://localhost:9090/alerts | Alert states |

Stop with `docker compose down`; add `-v` to erase the metric, log and trace history too.

## What it looks like

These screenshots come from a real run of the stack. Steady normal traffic was flowing, and
[`lab/rate-limit/run.py`](lab/rate-limit/run.py) was run twice: once with a 15-request flood
from `203.0.113.99`, then again with 40.

**API health.** Traffic, errors, latency and the feed cache. The orange band is the
`ClientRateLimited` alert, marked on every chart while it fires. The 4xx line includes the 429s.

![API health row of the dashboard](docs/images/dashboard-health.png)

**Rate limiting: when and who.** The orange `rejected` line shows when each flood hit: a small
bump at 18:18:10 and a larger one at 18:19:17. The metrics carry no IP, on purpose. The **Top
rate-limited IPs** table counts rejection logs in Loki and names the abuser. Click it to filter
the logs and traces to that client.

![Rate limiting row of the dashboard](docs/images/dashboard-rate-limit.png)

**Traces: how.** A refused request has only two spans and takes under 3 ms. The red
`ratelimit.check` span shows where it stopped, before the feed was ever touched:

![Trace of a request refused with 429](docs/images/trace-rejected.png)

Compare an allowed request that missed the cache. It waited 1.8 s for USGS in `usgs.fetch`:

![Trace of an allowed request with a cache miss](docs/images/trace-cache-miss.png)

**Cost (simulated).** The request-duration histogram already counts requests and adds up their
seconds, so cost is that times a price. The prices are boxes at the top of the dashboard that you
can edit. Defaults: $0.0000166667 per second of compute, on the scale of a 1 GB serverless
function, and $0.01 per successful request. Refused requests cost almost nothing, which is the
rate limit paying for itself.

![Simulated cost row of the dashboard](docs/images/dashboard-cost.png)

## Learn from it

The code is the `orion` package in `api/orion/`, with one subpackage per responsibility:

```
api/orion/
  main.py          wires the packages together, holds no logic
  config.py        settings from environment variables
  earthquakes/     geo.py (distances) · feed.py (USGS client and cache) · routes.py
  ratelimit/       limiter.py (counting per IP) · guard.py (enforces it, records every decision)
  telemetry/       instruments.py · logs.py · tracing.py · middleware.py · routes.py
```

Read in this order:

1. `telemetry/instruments.py`: each instrument type, and how a measurement reaches Prometheus.
2. `telemetry/logs.py` and `telemetry/tracing.py`: the same for logs and traces.
3. `telemetry/middleware.py`: one request, measured, logged and traced.
4. `earthquakes/feed.py` and `ratelimit/guard.py`: all three signals recorded for one event.

Then work through the [rate-limit lab](lab/rate-limit/README.md).

## Investigate a failure

You can also break the API by pointing it at a dead address. In PowerShell:

```powershell
$env:FEED_URL = "http://127.0.0.1:9/feed"; docker compose up -d --wait api
python .claude/skills/verify-stack/verify.py --traffic 60
Remove-Item Env:FEED_URL; docker compose up -d --wait api   # recover
```

Then, at http://localhost:3000:

1. **Metrics say something is wrong.** The 5xx line jumps in "Requests by status".
2. **Zoom in.** Drag across the spike. Every chart, and the logs, move to that moment.
3. **Logs say why.** Set "Log level" to Problems: `ConnectError('All connection attempts failed')`.
4. **Follow one request.** Open a line and choose "Show this request" to see only its lines, or
   "Show trace" for its spans. The API also returns the request ID in the `X-Request-ID` header.

If the outage lasts, the alert `HighErrorRate` fires after about a minute and `FeedFailing` after
about three.

## Develop

```sh
docker build --target test ./api               # ruff and pytest, in Docker
python .claude/skills/verify-stack/verify.py   # check the running stack end to end
```

Working with Claude Code: the rules are in `CLAUDE.md`, the skills are `/observability` and
`/verify-stack`, and the agent is `telemetry-reviewer`.
