"""Serve the endpoints that monitoring polls: the health check and the metrics."""

from fastapi import APIRouter, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

router = APIRouter(tags=["operations"])


@router.get("/health")
async def report_health() -> dict[str, str]:
    """Report that the process is up. It ignores USGS: restarting us would not fix them."""
    return {"status": "ok"}


@router.get("/metrics", include_in_schema=False)
async def export_metrics(request: Request) -> Response:
    """Print the current value of every metric, in the text format Prometheus reads."""
    registry = request.app.state.registry
    return Response(generate_latest(registry), headers={"Content-Type": CONTENT_TYPE_LATEST})
