# Lab: a client floods the API

The API lets each client IP make **3 requests to `/earthquakes/near-me` in 5 minutes**. The 4th
and every later request in that window gets `429 Too Many Requests` with a `Retry-After`
header. In this lab one client goes over the limit on purpose while two others use the API
normally. You then use Grafana to answer three questions, one per signal:

| Question | Signal | Where |
| --- | --- | --- |
| **When** did it start, and how big is it? | Metrics (Prometheus) | Rate limit decisions, the alert marker |
| **Who** is it, and what was refused? | Logs (Loki) | Top rate-limited IPs, Rate limit rejections |
| **How** was a request handled? | Traces (Tempo) | Traces of rejected requests |

## 1. Start the stack and run the incident

```sh
docker compose up -d --build --wait
docker compose restart api        # forget earlier clients, such as verify.py's abuser
python lab/rate-limit/run.py
```

`verify.py` plays an abusive client of its own, `203.0.113.66`. Restarting the API empties the
limiter, but its earlier rejections stay in Prometheus and Loki: set the time picker to start
after the restart, or the dashboard shows two abusers and an alert that was already firing.

The script prints a timeline. `203.0.113.99` gets three 200s, then only 429s. The two normal
clients, with new `198.51.100.x` addresses on every run, keep getting 200, even in the middle of
the flood: each IP has its own window.

> Every request reaches the container from Docker's gateway, so the stack trusts the
> `X-Forwarded-For` header to tell clients apart (`TRUST_FORWARDED_FOR` in
> `docker-compose.yml`). That is how one script plays three clients. Never trust that header
> unless a proxy you run sets it: anyone can write it.

## 2. When: the metrics

Open http://localhost:3000 and scroll to **Rate limiting (per client IP)**.

- **Rate limit decisions**: the orange `rejected` line jumps at the moment the 4th request
  arrived. Drag across the spike to zoom in: every panel, the logs included, follows.
- **IPs over the limit now** turns yellow at 1, and goes back to 0 when the abuser's window
  ends, 5 minutes after its first request.
- About 10 seconds after the first rejection, the **ClientRateLimited** alert fires
  (http://localhost:9090/alerts). It marks every chart with an orange line.

None of these metrics can tell you which IP is abusing the API. That is on purpose: each address
as a label would create a new time series, and an attacker could change addresses on every request
to fill Prometheus. **Metrics say that something is wrong. Logs and traces say who and why.**

## 3. Who: the logs

- **Top rate-limited IPs** counts rejection log lines in Loki, by `client_address`.
  `203.0.113.99` is at the top. Click it: the **Client IP** box at the top is filled in, and the
  logs and traces below show only that client. Set the box back to `.*` to see everyone.
- **Rate limit rejections** has one WARNING per refused request:
  `Rate limit exceeded by 203.0.113.99: more than 3 requests in 300 s, retry in 296 s`.
- The main **Logs** panel, with Client IP set, shows that client's whole history, the
  three allowed requests included.

Open a line. Its details include `request_id`, `client_address`, `decision` and `trace_id`,
and two links: **Show this request** and **Show trace**.

## 4. How: the traces

Choose **Show trace** on a rejection, or click a trace ID in **Traces of rejected requests**.
The trace of a 429 has only two spans:

```
GET /earthquakes/near-me    429, client.address=203.0.113.99
└── ratelimit.check         red: decision=rejected, event rate_limited
```

Compare it with an allowed request, which also has `feed.get` and, on a cache miss,
`usgs.fetch`. The rejected request never reached the feed: the limiter stopped it first, which
is also why it took about a millisecond. The request span itself is not red: by convention a 4xx
is the client's mistake, not a server failure. The `ratelimit.check` step is red because that
is where the refusal happened.

From any span, the logs icon opens the log lines written during that trace.

## 5. Recovery

```sh
python lab/rate-limit/run.py --recover
```

This waits for the `Retry-After` time and retries: the abuser gets a 200 again with
`remaining=2`. To get there faster, shorten the window. In PowerShell:

```powershell
$env:RATE_LIMIT_WINDOW_SECONDS = "30"; docker compose up -d --wait api
python lab/rate-limit/run.py --recover
Remove-Item Env:RATE_LIMIT_WINDOW_SECONDS; docker compose up -d --wait api   # back to 5 minutes
```

Restarting the API also resets every client's count: the limiter keeps it in memory.

## Things to try

- Run the script twice in a row: the abuser gets no 200 at all the second time, because its
  window is still open, while the new normal clients are still served.
- Search Tempo directly (Grafana, Explore, Tempo) with TraceQL:
  `{ span.orion.ratelimit.decision = "rejected" }`.
- In Explore with Loki, find every client that was refused:
  `sum by (client_address) (count_over_time({service_name="orion-api"} | decision="rejected" [1h]))`.
