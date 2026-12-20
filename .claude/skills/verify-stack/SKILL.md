---
name: verify-stack
description: Build, start and check the whole orion stack (API, Prometheus, Loki, Tempo, Grafana) end to end. Use after changing the API, metrics, compose file, alerts or dashboard, or when a dashboard panel is empty or the stack will not start.
---

# Verify the stack

1. `docker build --target test ./api` runs ruff and pytest. Stop and fix if it fails.
2. `docker compose up -d --build --wait` starts everything and waits for health checks.
   Config files are bind-mounted, so after editing only `monitoring/` run
   `docker compose restart prometheus loki tempo grafana` instead. A new datasource file needs
   a Grafana restart; a new alert needs a Prometheus restart.
3. `python .claude/skills/verify-stack/verify.py` sends traffic, then checks the scrape
   target, alert rules, Grafana provisioning, that a request's log can be found by its ID,
   that the 4th request from one IP gets 429 and its log leads to its trace in Tempo, and that
   **every dashboard query returns data**, also with the Client IP box filled in.

To watch the dashboard move, keep traffic flowing: `verify.py --traffic 120` (seconds).
It mixes successful, invalid and unknown-route requests, so some 4xx is expected. Each normal
request claims a new client IP through `X-Forwarded-For`, and one client, `203.0.113.66`,
keeps sending so that it is always rate limited.

## When it fails

| Symptom | Look at |
| --- | --- |
| API never healthy | `docker compose logs api` |
| Target down | http://localhost:9090/targets and `monitoring/prometheus/prometheus.yml` |
| Rules missing | `docker compose exec prometheus promtool check rules /etc/prometheus/alerts.yml` |
| Panel query empty | Compare its metric name and labels with http://localhost:8000/metrics |
| Log not found | `docker compose logs loki`, and export errors in `docker compose logs api` |
| Dashboard missing | `docker compose logs grafana`, searching for `provisioning` |
| 502 from the API | USGS unreachable; check `orion_feed_fetches_total` by `outcome` |
| Trace not found | `docker compose logs tempo`, and export errors in `docker compose logs api` |
| Unexpected 429 | The rate limit; send `X-Forwarded-For` with a new IP, or restart the API |

Report what actually ran and its output. Leave the stack running unless asked to stop it.
