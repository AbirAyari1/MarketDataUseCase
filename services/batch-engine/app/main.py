"""Moteur batch — port 8008. Contrat : contracts/openapi/batch.v1.yaml

Ordonnanceur des traitements par lots déclarés dans platform/batch/jobs.yaml (sauvegarde, partitions,
pipeline Spark du Lakehouse, rechargement du graphe des recommandations). Voir engine.py et ADR-009.
Lecture : admin, analyst. Lancement manuel et journaux : admin.
"""
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Path as PathParam, Query, Response
from pydantic import BaseModel

from market_common.app import create_app
from market_common.errors import ApiError, NotFound
from market_common.security import Principal, require_roles

from .engine import Engine, free_memory_mb, now
from .jobs import ROOT


class RunOut(BaseModel):
    id: int
    job_id: str
    trigger: str
    attempt: int
    status: str
    started_at: datetime
    finished_at: datetime | None
    duration_s: float | None
    exit_code: int | None = None
    message: str | None


class JobOut(BaseModel):
    id: str
    description: str
    schedule: str
    after: str | None
    spark: bool
    retries: int
    timeout_min: int
    state: str  # idle, queued, running, retry_scheduled
    next_run_at: datetime | None
    last_success_at: datetime | None
    last_run: RunOut | None


class EngineOut(BaseModel):
    jobs: list[JobOut]
    running: str | None
    queued: list[str]
    free_memory_mb: int


engine = Engine()
app = create_app("batch-engine", "Made in Tunisia — Batch Engine API", description="Ordonnanceur des traitements par lots")


@app.on_event("startup")
def _start() -> None:
    engine.start()


@app.on_event("shutdown")
def _stop() -> None:
    engine.stop()


router = APIRouter(prefix="/v1/batch", tags=["batch"])


def _job_out(job, summary: dict) -> JobOut:
    info = summary.get(job.id, {})
    last = info.get("last_run")
    return JobOut(
        id=job.id, description=job.description, schedule=f"après {job.after}" if job.after and job.schedule == "manual" else job.schedule,
        after=job.after, spark=job.spark, retries=job.retries, timeout_min=job.timeout_min,
        state=engine.state(job.id), next_run_at=engine.next_run(job, info.get("last_start")),
        last_success_at=info.get("last_success_at"), last_run=RunOut(**last) if last else None,
    )


@router.get("/jobs", response_model=EngineOut)
def list_jobs(_: Principal = Depends(require_roles("admin", "analyst"))):
    summary = engine.store.summary()
    return EngineOut(
        jobs=[_job_out(j, summary) for j in engine.jobs.values()],
        running=engine.running, queued=sorted(engine.queued), free_memory_mb=free_memory_mb(),
    )


@router.post("/jobs/{job_id}/run", status_code=202)
def run_now(job_id: str, response: Response, user: Principal = Depends(require_roles("admin"))):
    job = engine.jobs.get(job_id)
    if job is None:
        raise NotFound(f"Job inconnu : {job_id}")
    if not engine.enqueue(job, f"manual:{user.user_id}"):
        raise ApiError(409, "JOB_ALREADY_QUEUED", f"{job_id} est déjà en file ou en cours")
    return {"job_id": job_id, "state": engine.state(job_id), "queued_at": now()}


@router.get("/runs", response_model=list[RunOut])
def list_runs(
    job_id: str | None = None,
    limit: int = Query(20, ge=1, le=200),
    _: Principal = Depends(require_roles("admin", "analyst")),
):
    return engine.store.runs(job_id, limit)


@router.get("/runs/{run_id}/log")
def run_log(run_id: int = PathParam(ge=1), lines: int = Query(200, ge=1, le=2000), _: Principal = Depends(require_roles("admin"))):
    run = engine.store.run(run_id)
    if not run or not run["log_file"]:
        raise NotFound(f"Pas de journal pour l'exécution {run_id}")
    path = (ROOT / run["log_file"]).resolve()
    if ROOT / "logs" / "batch" not in path.parents or not path.exists():  # jamais de lecture hors de logs/batch
        raise NotFound(f"Journal introuvable pour l'exécution {run_id}")
    text = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    return {"run_id": run_id, "job_id": run["job_id"], "status": run["status"], "lines": text[-lines:]}


app.include_router(router)
