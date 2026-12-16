"""Définition des jobs (platform/batch/jobs.yaml) et calcul des horaires."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
JOBS_FILE = ROOT / "platform" / "batch" / "jobs.yaml"
RETRY_DELAYS_MIN = [1, 5, 15]


@dataclass(frozen=True)
class Job:
    id: str
    description: str
    command: list[str]
    schedule: str = "manual"
    after: str | None = None
    catch_up: bool = False
    timeout_min: int = 30
    retries: int = 0
    spark: bool = False
    min_free_mb: int = 0
    daily_at: time | None = field(default=None, compare=False)
    every: timedelta | None = field(default=None, compare=False)

    # ------------------------------------------------------------ horaires (heure locale du poste)
    def last_occurrence(self, now: datetime) -> datetime | None:
        """Dernier horaire prévu <= now (jobs « daily » uniquement)."""
        if self.daily_at is None:
            return None
        today = now.replace(hour=self.daily_at.hour, minute=self.daily_at.minute, second=0, microsecond=0)
        return today if today <= now else today - timedelta(days=1)

    def next_run(self, now: datetime, last_start: datetime | None) -> datetime | None:
        if self.daily_at is not None:
            return self.last_occurrence(now) + timedelta(days=1)
        if self.every is not None:
            return (last_start + self.every) if last_start else now
        return None


def _parse_schedule(text: str) -> tuple[time | None, timedelta | None]:
    text = (text or "manual").strip()
    if text == "manual":
        return None, None
    if m := re.fullmatch(r"daily (\d{1,2}):(\d{2})", text):
        return time(int(m[1]), int(m[2])), None
    if m := re.fullmatch(r"every (\d+)([mh])", text):
        n = int(m[1])
        return None, timedelta(minutes=n) if m[2] == "m" else timedelta(hours=n)
    raise ValueError(f"horaire invalide : {text!r} (attendu : 'daily HH:MM', 'every 15m', 'every 2h' ou 'manual')")


def load_jobs(path: Path = JOBS_FILE) -> dict[str, Job]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
    jobs: dict[str, Job] = {}
    for item in raw:
        daily_at, every = _parse_schedule(item.get("schedule", "manual"))
        job = Job(**{k: v for k, v in item.items()}, daily_at=daily_at, every=every)
        if job.id in jobs:
            raise ValueError(f"job en double : {job.id}")
        if not (ROOT / job.command[0]).exists():
            raise ValueError(f"{job.id} : script introuvable {job.command[0]}")
        jobs[job.id] = job
    for job in jobs.values():
        if job.after and job.after not in jobs:
            raise ValueError(f"{job.id} : after inconnu {job.after}")
    # Pas de cycle dans les chaînes « after »
    for job in jobs.values():
        seen, cur = {job.id}, job.after
        while cur:
            if cur in seen:
                raise ValueError(f"cycle dans les dépendances : {job.id}")
            seen.add(cur)
            cur = jobs[cur].after
    return jobs
