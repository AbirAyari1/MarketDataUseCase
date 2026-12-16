"""Déclaration des jobs du moteur batch (ADR-009) : horaires, enchaînements, fichier refusé s'il est incohérent."""
import importlib.util
import sys
from datetime import datetime, time, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("batch_jobs", ROOT / "services" / "batch-engine" / "app" / "jobs.py")
jobs = importlib.util.module_from_spec(_spec)
sys.modules["batch_jobs"] = jobs  # @dataclass relit le module dans sys.modules
_spec.loader.exec_module(jobs)


@pytest.mark.parametrize("text, expected", [
    ("manual", (None, None)),
    ("daily 01:30", (time(1, 30), None)),
    ("every 15m", (None, timedelta(minutes=15))),
    ("every 2h", (None, timedelta(hours=2))),
])
def test_horaires_lisibles(text, expected):
    assert jobs._parse_schedule(text) == expected


@pytest.mark.parametrize("text", ["daily 1h30", "tous les jours", "every 5s"])
def test_horaire_illisible_refuse(text):
    with pytest.raises(ValueError):
        jobs._parse_schedule(text)


def test_prochain_passage_quotidien():
    job = jobs.Job(id="j", description="", command=["x"], schedule="daily 01:30", daily_at=time(1, 30))
    assert job.next_run(datetime(2026, 12, 16, 0, 10), None) == datetime(2026, 12, 16, 1, 30)
    assert job.next_run(datetime(2026, 12, 16, 9, 0), None) == datetime(2026, 12, 17, 1, 30)


def test_prochain_passage_periodique():
    job = jobs.Job(id="j", description="", command=["x"], schedule="every 15m", every=timedelta(minutes=15))
    now = datetime(2026, 12, 16, 9, 0)
    assert job.next_run(now, None) == now
    assert job.next_run(now, now - timedelta(minutes=5)) == now + timedelta(minutes=10)


def test_le_vrai_fichier_jobs_yaml_est_valide():
    loaded = jobs.load_jobs()
    assert {"partition-maintenance", "backup", "lakehouse-pipeline"} <= set(loaded)
    assert loaded["lakehouse-pipeline"].after == "backup"
    assert loaded["lakehouse-pipeline"].spark and loaded["lakehouse-pipeline"].min_free_mb >= 1000


def _write(tmp_path, body):
    p = tmp_path / "jobs.yaml"
    p.write_text("jobs:\n" + body, encoding="utf-8")
    return p


JOB = "  - id: {id}\n    description: test\n    command: [db/migrate.py]\n{extra}"


def test_cycle_refuse(tmp_path):
    p = _write(tmp_path, JOB.format(id="a", extra="    after: b\n") + JOB.format(id="b", extra="    after: a\n"))
    with pytest.raises(ValueError, match="cycle"):
        jobs.load_jobs(p)


def test_after_inconnu_refuse(tmp_path):
    with pytest.raises(ValueError, match="after inconnu"):
        jobs.load_jobs(_write(tmp_path, JOB.format(id="a", extra="    after: fantome\n")))


def test_job_en_double_refuse(tmp_path):
    with pytest.raises(ValueError, match="double"):
        jobs.load_jobs(_write(tmp_path, JOB.format(id="a", extra="") + JOB.format(id="a", extra="")))
