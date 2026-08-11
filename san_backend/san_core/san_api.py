"""Vector API — serves the command-center frontend.

Run: uv run uvicorn san_core.san_api:app --port 8400 --app-dir san_backend
"""

from __future__ import annotations

import asyncio
import subprocess
import threading

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from . import san_tracing as tracing, san_warehouse as warehouse
from .san_agent.san_investigator import run_investigation, run_repair_phase
from .san_agent.san_tools import infer_layer
from .san_config import REPO_ROOT, settings
from .san_models import IncidentStage, IncidentState, LineageEdge, LineageNode
from .san_store import store

app = FastAPI(title="Vector", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def _bind_loop() -> None:
    store.bind_loop(asyncio.get_running_loop())


# ------------------------------------------------------------------ health


@app.get("/api/health")
def health() -> dict:
    warehouse_ready = settings.warehouse_path.exists() and settings.metric_snapshot_path.exists()
    from .san_datahub import san_client as dh

    return {
        "status": "ok",
        "warehouse_ready": warehouse_ready,
        "datahub_connected": dh.ping(),
        "anthropic_configured": bool(settings.anthropic_api_key),
    }


# ------------------------------------------------------------------ metrics


@app.get("/api/metrics/snapshot")
def metrics_snapshot() -> dict:
    try:
        return warehouse.get_metric_snapshot().model_dump()
    except FileNotFoundError:
        raise HTTPException(503, "warehouse not built — run `make demo-reset`")


# ------------------------------------------------------------------ lineage


@app.get("/api/lineage/graph")
def lineage_graph() -> dict:
    """The real pipeline graph as DataHub knows it (upstream of the KPI)."""
    from .san_datahub import san_client as dh
    from .san_datahub.san_ingest import dataset_urn

    if not dh.ping():
        raise HTTPException(503, "DataHub is not reachable — start it with `datahub docker quickstart`")
    metric_urn = dataset_urn("marts.exec_revenue_metric")
    lin = dh.lineage(metric_urn, direction="UPSTREAM", max_hops=4)
    try:
        anomalous = warehouse.get_metric_snapshot().status == "anomalous"
    except Exception:
        anomalous = False
    nodes = []
    for n in lin["nodes"]:
        status = "affected" if (anomalous and n["urn"] == metric_urn) else "healthy"
        nodes.append(
            LineageNode(
                urn=n["urn"], name=n["name"], platform=n.get("platform") or "duckdb",
                layer=infer_layer(n["name"]), status=status,
            ).model_dump()
        )
    edges = [
        LineageEdge(source=e["source"], target=e["target"], columns=e.get("columns") or None).model_dump()
        for e in lin["edges"]
    ]
    return {"nodes": nodes, "edges": edges}


# ---------------------------------------------------------------- incidents


class ReportIn(BaseModel):
    report_text: str


def _traced(fn, *args, **kwargs):
    """Run a background investigation inside the caller's trace.

    The work happens on a worker thread, so without carrying the OTel context
    across the boundary its spans would land in a separate, orphaned trace
    instead of the one incident timeline we want to show. No-op when tracing
    is off.
    """
    token = tracing.capture_context()

    def _run() -> None:
        with tracing.continue_context(token):
            fn(*args, **kwargs)

    return _run


@app.post("/api/incidents")
def create_incident(body: ReportIn) -> dict:
    if not settings.anthropic_api_key:
        raise HTTPException(503, "ANTHROPIC_API_KEY is not configured — set it in .env")
    state = IncidentState(report_text=body.report_text.strip())
    store.save(state)
    threading.Thread(
        target=_traced(run_investigation, state.id, store, pause_before_repair=True),
        daemon=True, name=f"investigate-{state.id}",
    ).start()
    return {"incident_id": state.id}


@app.get("/api/incidents")
def list_incidents() -> list[dict]:
    out = []
    for iid in store.list_ids():
        s = store.get(iid)
        if s:
            out.append({"id": s.id, "stage": s.stage, "report_text": s.report_text, "created_at": s.created_at})
    return sorted(out, key=lambda x: x["created_at"], reverse=True)


@app.get("/api/incidents/{incident_id}")
def get_incident(incident_id: str) -> dict:
    state = store.get(incident_id)
    if state is None:
        raise HTTPException(404, "unknown incident")
    return state.model_dump()


@app.post("/api/incidents/{incident_id}/repair")
def start_repair(incident_id: str) -> dict:
    state = store.get(incident_id)
    if state is None:
        raise HTTPException(404, "unknown incident")
    if state.root_cause is None or state.stage != IncidentStage.ROOT_CAUSE_CONFIRMED:
        raise HTTPException(409, f"incident is in stage {state.stage}; repair needs a confirmed root cause")
    threading.Thread(
        target=_traced(run_repair_phase, incident_id, store),
        daemon=True, name=f"repair-{incident_id}",
    ).start()
    return {"ok": True}


@app.get("/api/incidents/{incident_id}/events")
async def incident_events(incident_id: str) -> EventSourceResponse:
    state = store.get(incident_id)
    if state is None:
        raise HTTPException(404, "unknown incident")
    queue = store.subscribe(incident_id)

    async def gen():
        try:
            yield {"event": "state", "data": state.model_dump_json()}
            while True:
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=15)
                    yield {"event": "state", "data": payload}
                except asyncio.TimeoutError:
                    yield {"event": "ping", "data": "{}"}
        finally:
            store.unsubscribe(incident_id, queue)

    return EventSourceResponse(gen())


# --------------------------------------------------------------------- demo


@app.post("/api/demo/reset")
def demo_reset() -> dict:
    """Return the whole demo to the exact broken initial state (idempotent)."""
    steps: list[str] = []
    # 1. restore any patched transforms
    subprocess.run(["git", "checkout", "--", "san_pipeline/san_transforms/"], cwd=REPO_ROOT, check=False)
    for orig in settings.transforms_dir.glob("*.sql.orig"):
        orig.unlink()
    steps.append("transforms restored")
    # 2. regenerate incident-mode sources + rebuild warehouse
    for cmd in (
        ["uv", "run", "python", "san_pipeline/san_generate_sources.py", "--mode", "incident"],
        ["uv", "run", "python", "san_pipeline/san_run.py"],
    ):
        proc = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            raise HTTPException(500, f"reset step failed: {' '.join(cmd)}: {proc.stderr[-500:]}")
    steps.append("incident data regenerated + warehouse rebuilt")
    # 3. clear incident records
    n = store.clear_all()
    steps.append(f"{n} incident record(s) cleared")
    # 4. drop old fix branches
    branches = subprocess.run(
        ["git", "branch", "--list", "vector/fix-*", "--format=%(refname:short)"],
        cwd=REPO_ROOT, capture_output=True, text=True,
    ).stdout.split()
    for b in branches:
        subprocess.run(["git", "branch", "-D", b], cwd=REPO_ROOT, capture_output=True)
    if branches:
        steps.append(f"dropped {len(branches)} fix branch(es)")
    # 5. scrub Vector-written DataHub state (incident notes / tags / ACTIVE
    #    incidents) — a leftover remediation note is the next run's answer key
    try:
        from .san_datahub.san_reset import reset_vector_state

        scrub = reset_vector_state()
        steps.append(f"DataHub scrubbed: {scrub}")
    except Exception as e:
        steps.append(f"DataHub scrub skipped ({type(e).__name__})")
    # 6. re-sync DataHub metadata (transform SQL text reverted; idempotent upserts)
    try:
        from .san_datahub import san_ingest as dh_ingest

        dh_ingest.ingest()
        steps.append("DataHub metadata re-synced")
    except Exception as e:
        steps.append(f"DataHub re-sync skipped ({type(e).__name__})")
    return {"ok": True, "steps": steps}
