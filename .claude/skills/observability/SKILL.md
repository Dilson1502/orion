---
name: observability
description: Add or change orion's telemetry end to end, from an OpenTelemetry instrument or span in the API to its Grafana panel and Prometheus alert. Use when asked to measure, count, time, trace or track something, or for any dashboard panel, PromQL, LogQL, TraceQL, threshold or alert.
---

# Observability: from instrument to dashboard

## Add a metric

1. **Start from the question.** Write down what the owner wants to find out. Check
   `api/orion/telemetry/instruments.py` first: an existing instrument may already answer it. A
   histogram also counts (`_count`) and adds up (`_sum`) its observations, so never add a counter
   beside one with the same attributes.
2. **Choose the instrument.**

   | Question | Instrument | Query with |
   | --- | --- | --- |
   | How often does it happen? | `create_counter` | `rate(x_total[$__rate_interval])` |
   | How many are there now, as they come and go? | `create_up_down_counter` | the value itself |
   | What is the latest value? | `create_gauge` | the value itself |
   | What does something we already hold say right now? | `create_observable_gauge` | the value itself |
   | How long or how big, as a distribution? | `create_histogram` | `histogram_quantile(0.95, sum by (le) (rate(x_bucket[$__rate_interval])))` |

3. **Name it.** Use the OpenTelemetry semantic convention if one exists, otherwise
   `orion.<thing>`. Set `unit` and leave it, and `_total`, out of the name.
4. **Choose attributes.** List every possible value. If you cannot, do not make it an
   attribute: put it in the log or span instead. Series count is the product of the attribute
   values, times about 15 for a histogram.
5. **Define it** in the `Telemetry` class, with a description of what is counted. For a counter
   with known attribute values, `add(0, {...})` for each so the series starts at 0. Give
   histograms buckets that fit the data (`explicit_bucket_boundaries_advisory`).
6. **Record it** where the event happens, through the `Telemetry` object. Cover failure paths
   too, using `try/finally` for durations. If someone seeing the metric would ask why, log the
   detail beside it with the same attribute names, and open a span if the step is worth seeing
   in a trace (`telemetry.tracer.start_as_current_span`).
7. **Test it** with `read_metric` from `api/tests/support.py`, asserting on the Prometheus name,
   because the dashboard depends on it. Test spans with an `InMemorySpanExporter`.
8. **Explain** to the owner, in two or three sentences, the instrument, the attributes and how
   to read it.

## Edit the dashboard

The source of truth is `monitoring/grafana/dashboards/orion-api.json`. The UI is read-only
for provisioned dashboards. Alert rules are in `monitoring/prometheus/alerts.yml`.

1. Try the query at http://localhost:9090 before putting it in a panel.
2. Edit the JSON. Copy a similar panel, give it a unique `id`, and set `gridPos`
   (the grid is 24 wide; panels must not overlap).
3. Grafana reloads the file within about 15 seconds. Alert changes need
   `docker compose restart prometheus`.
4. Run `python .claude/skills/verify-stack/verify.py`; it executes every panel query.
5. Look at the dashboard, healthy and broken, with Grafana's side menu open: titles that fit in
   full-screen mode can be cut off. Queries can all succeed while a panel misleads.
   To simulate a USGS outage, recreate the API with `FEED_URL=http://127.0.0.1:9/feed` set, send
   traffic, then recreate it without the variable.

## Logs

The Logs panel uses the datasource uid `loki`. Start every query with the one indexed label,
`{service_name="orion-api"}`, then filter: `| severity_text="ERROR" | outcome="timeout"`.
Attribute names have underscores, as in Prometheus (`http_route`). Prefer a metric for anything
drawn as a chart: Loki would have to reread every line at each refresh.

## Traces

Tempo panels use the datasource uid `tempo` and TraceQL:
`{ span.http.response.status_code = 429 }`. Attribute names keep their dots here.

## Variables in LogQL and TraceQL

`client_ip` defaults to `.*`, meaning every client. Use it as is, with no `.*` around it:
both languages match a regex against the whole value, so `10.0.0.1` does not also match
`10.0.0.10`. LogQL: ``client_address=~`$client_ip` ``; TraceQL:
`span.client.address =~ "$client_ip"`. Avoid `${client_ip:regex}`: it escapes dots as `\.`,
an error inside `"..."` in both languages. `verify.py` runs these panels with an IP filled in
and checks that only that IP comes back.

## Conventions

- Use the datasource uid `prometheus`.
- Use `$__rate_interval` inside `rate()` and `increase()`. Exception: events rarer than a few
  per minute, such as feed fetches, need a fixed `[5m]` or the panel is mostly empty.
- For totals over the period chosen in the time picker, use `increase(x_total[$__range])`.
- Query the translated name shown at http://localhost:8000/metrics
  (`http_server_request_duration_seconds`), not the OpenTelemetry one.
- Requests to unknown paths have no `http_route` label.
- Apply `rate()` before `sum()`, so counter resets are handled per series.
- Keep `le` in the `sum by (...)` of a `histogram_quantile`.
- For ratios, add `or vector(0)` to the numerator so no errors reads 0, not "No data".
- Stat panels use instant queries (`"instant": true, "range": false`). With range queries they
  keep showing the last known value after the data stops, so an outage looks healthy.
- Start stat thresholds with a neutral `text` step, then green at 0. Missing data takes the first
  colour, and must not look healthy.
- Always set a `unit` (`reqps`, `s`, `percentunit`) and a `description` saying how to read it.
- Set each series' colour with a fixed override, never an automatic palette, so a name keeps its
  colour. These were checked for colour blindness on Grafana's dark and light panels:
  - Ordinary series, in this order: `#338ced`, `#e76624`, `#00a888`, `#d28e05`, `#e24d8b`.
    The order matters: neighbours were chosen to be distinguishable. Past five, group the rest.
  - Ordered levels such as p50, p95, p99: `#84b9f3`, `#338ced`, `#1757ac`.
  - Grouped or unimportant series (`unmatched`, 3xx): grey `#8e8e8e`.
  - Stat thresholds: good `#0aac23`, warning `#fbb315`, critical `#dc3c3d`.
- Reserve critical red for failures. Never tell two lines apart by green and red: they look alike
  to many people, which is why 2xx is blue.
- With two or more series, show a table legend with last and max values. With one, hide it.
- Never put two different y-axes on one chart.
- Every alert needs a `for:` duration and a `summary` annotation.
