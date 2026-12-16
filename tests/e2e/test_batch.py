"""Tests de bout en bout du moteur batch (ADR-009), sur la plateforme qui tourne.

Seul le job partition-maintenance est lancé, car il est rapide et idempotent :
il ne crée une partition que si elle manque. Les jobs lourds (sauvegarde, Spark) ne sont jamais lancés ici.

Lancer : .venv\\Scripts\\python -m pytest tests\\e2e -v
"""
import os
import time

import httpx
import pytest
import yaml

from test_platform import GATEWAY, admin, analyst, register  # noqa: F401 (fixtures)

BATCH = f"{GATEWAY}/batch"
JOBS_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "platform", "batch", "jobs.yaml")
QUICK_JOB = "partition-maintenance"


def declared_jobs() -> dict:
    with open(JOBS_FILE, encoding="utf-8") as f:
        return {j["id"]: j for j in yaml.safe_load(f)["jobs"]}


def wait_run(headers, job_id, after_id, timeout=60) -> dict:
    """Attend la fin de la première exécution de job_id plus récente que after_id."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        runs = httpx.get(f"{BATCH}/runs", headers=headers, params={"job_id": job_id, "limit": 5}).json()
        new = [r for r in runs if r["id"] > after_id and r["status"] != "running"]
        if new:
            return new[-1]
        time.sleep(1)
    pytest.fail(f"{job_id} n'a pas terminé en {timeout} s")


# ---------------------------------------------------------------- droits
def test_batch_requires_a_token():
    assert httpx.get(f"{BATCH}/jobs").status_code == 401
    assert httpx.post(f"{BATCH}/jobs/{QUICK_JOB}/run").status_code == 401


def test_customer_cannot_see_batch():
    headers, _ = register(via_gateway=True)
    assert httpx.get(f"{BATCH}/jobs", headers=headers).status_code == 403
    assert httpx.get(f"{BATCH}/runs", headers=headers).status_code == 403


def test_analyst_reads_but_cannot_run(analyst):
    assert httpx.get(f"{BATCH}/runs", headers=analyst).status_code == 200
    r = httpx.post(f"{BATCH}/jobs/{QUICK_JOB}/run", headers=analyst)
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN"


def test_analyst_cannot_read_logs(analyst, admin):
    runs = httpx.get(f"{BATCH}/runs", headers=admin, params={"limit": 1}).json()
    if not runs:
        pytest.skip("aucune exécution encore enregistrée")
    assert httpx.get(f"{BATCH}/runs/{runs[0]['id']}/log", headers=analyst).status_code == 403


# ---------------------------------------------------------------- planification
def test_jobs_match_declaration(analyst):
    r = httpx.get(f"{BATCH}/jobs", headers=analyst)
    assert r.status_code == 200, r.text
    body = r.json()
    declared = declared_jobs()
    assert {j["id"] for j in body["jobs"]} == set(declared)
    assert body["free_memory_mb"] > 0
    for job in body["jobs"]:
        spec = declared[job["id"]]
        assert job["spark"] == bool(spec.get("spark", False))
        if spec.get("after"):
            assert job["after"] == spec["after"] and job["next_run_at"] is None  # déclenché par l'autre job
        elif str(spec.get("schedule", "")).startswith("daily"):
            assert job["next_run_at"] is not None


def test_unknown_job_is_404(admin):
    r = httpx.post(f"{BATCH}/jobs/no-such-job/run", headers=admin)
    assert r.status_code == 404, r.text


# ---------------------------------------------------------------- exécution manuelle
def test_admin_runs_job_and_reads_its_log(admin):
    previous = httpx.get(f"{BATCH}/runs", headers=admin, params={"limit": 1}).json()
    last_id = previous[0]["id"] if previous else 0

    r = httpx.post(f"{BATCH}/jobs/{QUICK_JOB}/run", headers=admin)
    assert r.status_code == 202, r.text
    assert r.json()["state"] in ("queued", "running")

    run = wait_run(admin, QUICK_JOB, last_id)
    assert run["status"] == "succeeded", run
    assert run["trigger"].startswith("manual:")
    assert run["duration_s"] is not None and run["finished_at"] is not None
    assert "lignes dans la partition par défaut : 0" in run["message"]  # aucune commande hors partition

    log = httpx.get(f"{BATCH}/runs/{run['id']}/log", headers=admin)
    assert log.status_code == 200, log.text
    assert log.json()["lines"][0].startswith(f"# {QUICK_JOB}")

    job = next(j for j in httpx.get(f"{BATCH}/jobs", headers=admin).json()["jobs"] if j["id"] == QUICK_JOB)
    assert job["last_run"]["id"] == run["id"] and job["state"] == "idle"


def test_batch_metrics_exposed():
    text = httpx.get("http://127.0.0.1:8008/metrics").text
    assert f'batch_job_last_status{{job="{QUICK_JOB}"}} 1.0' in text
    assert "batch_queue_length" in text
