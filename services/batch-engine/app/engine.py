"""Moteur batch : ordonnanceur + exécuteur des jobs de platform/batch/jobs.yaml.

- Ordonnanceur (thread, tour toutes les 15 s) : met en file les jobs dus (horaire, rattrapage, nouvel essai).
- Exécuteur (UN thread) : un seul job à la fois. Raison : RAM du poste (jamais deux applications Spark) et
  pas de sauvegarde pendant le pipeline. Les jobs sont des scripts Python du projet lancés en sous-processus
  (journal par exécution dans logs/batch/<job>/), arrêtés au-delà de timeout_min.
- Jobs Spark : le job de streaming est mis en pause (il reprend sur son checkpoint, ADR-003), la RAM libre
  est contrôlée, puis le streaming est relancé quoi qu'il arrive.
- Historique dans PostgreSQL (batch.job_runs) : survit aux redémarrages, sert au rattrapage.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from prometheus_client import Counter, Gauge

from market_common.config import env

from .jobs import RETRY_DELAYS_MIN, ROOT, Job, load_jobs

log = logging.getLogger("batch")

PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
LOGS = ROOT / "logs" / "batch"
TICK_S = 15
CATCH_UP_GRACE = timedelta(minutes=2)  # au-delà, un horaire manqué est un « rattrapage »

RUNS = Counter("batch_job_runs_total", "Exécutions des jobs batch", ["job", "status"])
DURATION = Gauge("batch_job_last_duration_seconds", "Durée de la dernière exécution", ["job"])
LAST_SUCCESS = Gauge("batch_job_last_success_timestamp_seconds", "Heure du dernier succès (0 si jamais)", ["job"])
LAST_STATUS = Gauge("batch_job_last_status", "1 si la dernière exécution terminée a réussi, 0 sinon", ["job"])
RUNNING = Gauge("batch_job_running", "1 pendant l'exécution du job", ["job"])
QUEUED = Gauge("batch_queue_length", "Jobs en attente d'exécution")


def now() -> datetime:
    return datetime.now().astimezone()


def free_memory_mb() -> int:
    class MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong), ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]

    status = MemoryStatus(dwLength=ctypes.sizeof(MemoryStatus))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return int(status.ullAvailPhys / 1024 / 1024)


def kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)


@dataclass
class Pending:
    job: Job
    trigger: str
    attempt: int = 1


class Store:
    """batch.job_runs (rôle batch_svc)."""

    def __init__(self):
        self.conninfo = psycopg.conninfo.make_conninfo(
            host=env("PG_HOST", "127.0.0.1"), port=env("PG_PORT", "5432"), dbname=env("PG_DATABASE"),
            user="batch_svc", password=env("BATCH_DB_PASSWORD"), application_name="batch-engine", connect_timeout=5,
        )

    def _conn(self):
        return psycopg.connect(self.conninfo, autocommit=True, row_factory=dict_row)

    def start(self, job_id: str, trigger: str, attempt: int, log_file: str) -> int:
        with self._conn() as c:
            return c.execute("INSERT INTO job_runs (job_id, trigger, attempt, log_file) VALUES (%s, %s, %s, %s) RETURNING id",
                             (job_id, trigger, attempt, log_file)).fetchone()["id"]

    def finish(self, run_id: int, status: str, exit_code: int | None, message: str) -> None:
        with self._conn() as c:
            c.execute("""UPDATE job_runs SET status = %s, exit_code = %s, message = %s, finished_at = now(),
                         duration_s = extract(epoch FROM now() - started_at) WHERE id = %s""", (status, exit_code, message[:500], run_id))

    def skipped(self, job_id: str, trigger: str, message: str) -> None:
        with self._conn() as c:
            c.execute("""INSERT INTO job_runs (job_id, trigger, status, finished_at, duration_s, message)
                         VALUES (%s, %s, 'skipped', now(), 0, %s)""", (job_id, trigger, message))

    def close_orphans(self) -> int:
        """Exécutions « running » d'un moteur arrêté brutalement : elles n'ont pas de fin connue."""
        with self._conn() as c:
            return c.execute("""UPDATE job_runs SET status = 'failed', finished_at = now(), message = 'moteur batch arrêté pendant l''exécution'
                                WHERE status = 'running'""").rowcount

    def last_scheduled_start(self, job_id: str) -> datetime | None:
        with self._conn() as c:
            row = c.execute("""SELECT max(started_at) AS t FROM job_runs
                               WHERE job_id = %s AND trigger IN ('schedule', 'catchup')""", (job_id,)).fetchone()
            return row["t"]

    def summary(self) -> dict[str, dict]:
        with self._conn() as c:
            last = c.execute("""SELECT DISTINCT ON (job_id) job_id, id, status, trigger, attempt, started_at, finished_at,
                                       duration_s, message FROM job_runs WHERE status <> 'running' ORDER BY job_id, started_at DESC""").fetchall()
            ok = c.execute("SELECT job_id, max(finished_at) AS t FROM job_runs WHERE status = 'succeeded' GROUP BY job_id").fetchall()
            starts = c.execute("SELECT job_id, max(started_at) AS t FROM job_runs WHERE status <> 'skipped' GROUP BY job_id").fetchall()
        out: dict[str, dict] = {}
        for r in last:
            out.setdefault(r["job_id"], {})["last_run"] = r
        for r in ok:
            out.setdefault(r["job_id"], {})["last_success_at"] = r["t"]
        for r in starts:
            out.setdefault(r["job_id"], {})["last_start"] = r["t"]
        return out

    def runs(self, job_id: str | None, limit: int) -> list[dict]:
        with self._conn() as c:
            return c.execute("""SELECT id, job_id, trigger, attempt, status, started_at, finished_at, duration_s, exit_code, message
                                FROM job_runs WHERE %(job)s::text IS NULL OR job_id = %(job)s
                                ORDER BY started_at DESC LIMIT %(limit)s""", {"job": job_id, "limit": limit}).fetchall()

    def run(self, run_id: int) -> dict | None:
        with self._conn() as c:
            return c.execute("SELECT * FROM job_runs WHERE id = %s", (run_id,)).fetchone()


class Engine:
    def __init__(self):
        self.jobs = load_jobs()
        self.store = Store()
        self.queue: queue.Queue[Pending] = queue.Queue()
        self.queued: set[str] = set()
        self.running: str | None = None
        self.retry_at: dict[str, tuple[datetime, Pending]] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._current: subprocess.Popen | None = None

    # ------------------------------------------------------------ cycle de vie
    def start(self) -> None:
        closed = self.store.close_orphans()
        if closed:
            log.warning("exécutions interrompues marquées en échec", extra={"count": closed})
        self._refresh_metrics()
        # start-all.ps1 -NoBatch : moteur lancé sans horaires ni rattrapage (lancements manuels seulement),
        # pour une démonstration sans pipeline Spark qui démarre tout seul.
        if env("BATCH_SCHEDULER_ENABLED", "true").lower() == "true":
            threading.Thread(target=self._scheduler, name="batch-scheduler", daemon=True).start()
        else:
            log.warning("ordonnanceur désactivé (BATCH_SCHEDULER_ENABLED=false) : lancements manuels seulement")
        threading.Thread(target=self._worker, name="batch-worker", daemon=True).start()
        log.info("moteur batch démarré", extra={"jobs": list(self.jobs)})

    def stop(self) -> None:
        self._stop.set()
        if self._current and self._current.poll() is None:
            kill_tree(self._current.pid)

    # ------------------------------------------------------------ file d'attente
    def enqueue(self, job: Job, trigger: str, attempt: int = 1) -> bool:
        with self._lock:
            if job.id in self.queued or self.running == job.id:
                return False
            self.queued.add(job.id)
            self.retry_at.pop(job.id, None)
        self.queue.put(Pending(job, trigger, attempt))
        QUEUED.set(len(self.queued))
        log.info("job mis en file", extra={"job": job.id, "trigger": trigger, "attempt": attempt})
        return True

    def state(self, job_id: str) -> str:
        with self._lock:
            if self.running == job_id:
                return "running"
            if job_id in self.queued:
                return "queued"
            if job_id in self.retry_at:
                return "retry_scheduled"
        return "idle"

    def next_run(self, job: Job, last_start: datetime | None) -> datetime | None:
        if job.id in self.retry_at:
            return self.retry_at[job.id][0]
        return job.next_run(now(), last_start)

    # ------------------------------------------------------------ ordonnanceur
    def _scheduler(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:  # base momentanément injoignable… : on retente au tour suivant
                log.exception("tour de l'ordonnanceur en échec")
            self._stop.wait(TICK_S)

    def _tick(self) -> None:
        t = now()
        for job_id, (when, pending) in list(self.retry_at.items()):
            if when <= t:
                self.enqueue(pending.job, "retry", pending.attempt)
        for job in self.jobs.values():
            if job.daily_at is not None:
                due = job.last_occurrence(t)
                last = self.store.last_scheduled_start(job.id)
                if last is None or last < due:
                    late = t - due > CATCH_UP_GRACE
                    if not late:
                        self.enqueue(job, "schedule")
                    elif job.catch_up:
                        self.enqueue(job, "catchup")
            elif job.every is not None:
                last = self.store.last_scheduled_start(job.id)
                if last is None or t - last >= job.every:
                    self.enqueue(job, "schedule")

    # ------------------------------------------------------------ exécuteur
    def _worker(self) -> None:
        while not self._stop.is_set():
            try:
                pending = self.queue.get(timeout=1)
            except queue.Empty:
                continue
            with self._lock:
                self.queued.discard(pending.job.id)
                self.running = pending.job.id
            QUEUED.set(len(self.queued))
            RUNNING.labels(pending.job.id).set(1)
            try:
                status = self._execute(pending)
            except Exception as exc:
                log.exception("exécution impossible", extra={"job": pending.job.id})
                status = "failed"
                self.store.skipped(pending.job.id, pending.trigger, f"erreur du moteur : {exc}")
            finally:
                RUNNING.labels(pending.job.id).set(0)
                with self._lock:
                    self.running = None
            self._after(pending, status)
            self._refresh_metrics()

    def _after(self, pending: Pending, status: str) -> None:
        job = pending.job
        if status == "succeeded":
            for nxt in self.jobs.values():
                if nxt.after == job.id:
                    self.enqueue(nxt, f"after:{job.id}")
        elif status in ("failed", "timeout") and pending.attempt <= job.retries:
            delay = RETRY_DELAYS_MIN[min(pending.attempt - 1, len(RETRY_DELAYS_MIN) - 1)]
            when = now() + timedelta(minutes=delay)
            with self._lock:
                self.retry_at[job.id] = (when, Pending(job, "retry", pending.attempt + 1))
            log.warning("nouvel essai programmé", extra={"job": job.id, "attempt": pending.attempt + 1, "at": when.isoformat()})

    def _execute(self, pending: Pending) -> str:
        job = pending.job
        stamp = now().strftime("%Y%m%d-%H%M%S")
        log_file = LOGS / job.id / f"{stamp}.log"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        run_id = self.store.start(job.id, pending.trigger, pending.attempt, str(log_file.relative_to(ROOT)))
        RUNS.labels(job.id, "started").inc()
        log.info("job démarré", extra={"job": job.id, "run_id": run_id, "trigger": pending.trigger})

        streaming_paused = False
        status, code, message = "failed", None, ""
        started = time.perf_counter()
        try:
            if job.spark:
                streaming_paused = self._pause_streaming()
                free = free_memory_mb()
                if free < job.min_free_mb:
                    message = f"RAM libre insuffisante : {free} Mo < {job.min_free_mb} Mo requis"
                    return self._finish(job, run_id, "failed", None, message, started)
            with open(log_file, "w", encoding="utf-8") as out:
                out.write(f"# {job.id} — run {run_id} — {pending.trigger} — essai {pending.attempt} — {now():%d/%m/%Y %H:%M:%S}\n")
                out.flush()
                self._current = subprocess.Popen(
                    [str(PYTHON), "-X", "utf8", *job.command], cwd=ROOT, stdout=out, stderr=subprocess.STDOUT,
                    env={**os.environ, "PYTHONUNBUFFERED": "1"}, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                try:
                    code = self._current.wait(timeout=job.timeout_min * 60)
                    status = "succeeded" if code == 0 else "failed"
                except subprocess.TimeoutExpired:
                    kill_tree(self._current.pid)
                    self._current.wait(10)
                    status, message = "timeout", f"arrêté après {job.timeout_min} min"
            if not message:
                message = self._last_line(log_file)
            return self._finish(job, run_id, status, code, message, started)
        finally:
            self._current = None
            if streaming_paused:
                self._resume_streaming()

    def _finish(self, job: Job, run_id: int, status: str, code: int | None, message: str, started: float) -> str:
        self.store.finish(run_id, status, code, message)
        RUNS.labels(job.id, status).inc()
        DURATION.labels(job.id).set(time.perf_counter() - started)
        level = logging.INFO if status == "succeeded" else logging.ERROR
        log.log(level, "job terminé", extra={"job": job.id, "run_id": run_id, "status": status, "exit_code": code, "detail": message})
        return status

    # Bruit de la JVM ignoré dans le résumé : piles d'appels et journaux Spark (ex. échec du nettoyage des
    # dossiers temporaires à l'arrêt, inoffensif sous Windows). On garde la dernière ligne écrite par le job.
    # (« Opération réussie… arrêté. » : sortie de taskkill, appelé par PySpark pour arrêter sa JVM.)
    _NOISE = re.compile(r"^(\s|at |java\.|Caused by|\.\.\. \d+ more|\d\d/\d\d/\d\d \d\d:\d\d:\d\d (WARN|ERROR|INFO) |SLF4J|::|confs:"
                        r"|Op.ration r.ussie|SUCCESS: |arr.t.\.$|.* INFO Closing down clientserver)")

    @classmethod
    def _last_line(cls, path: Path) -> str:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[1:]  # 1re ligne : en-tête du moteur
        useful = [line.strip() for line in lines if line.strip() and not cls._NOISE.match(line)]
        return useful[-1] if useful else ""

    # ------------------------------------------------------------ pause du streaming (jobs Spark)
    @staticmethod
    def _streaming_pids() -> list[int]:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -match 'stream_job.py' } | "
             "Select-Object -ExpandProperty ProcessId | ConvertTo-Json"],
            capture_output=True, text=True, timeout=30,
        ).stdout.strip()
        if not out:
            return []
        value = json.loads(out)
        return value if isinstance(value, list) else [value]

    def _pause_streaming(self) -> bool:
        pids = self._streaming_pids()
        for pid in pids:
            kill_tree(pid)
        if pids:
            log.warning("job de streaming mis en pause pour un job Spark (reprise sur checkpoint ensuite)", extra={"pids": pids})
            time.sleep(5)  # libération de la mémoire de la JVM
        return bool(pids)

    @staticmethod
    def _resume_streaming() -> None:
        # Dossiers temporaires Spark laissés par les applications arrêtées : un reste peut bloquer le démarrage suivant
        for leftover in Path(tempfile.gettempdir()).glob("spark-*"):
            shutil.rmtree(leftover, ignore_errors=True)
        logs = ROOT / "logs"
        subprocess.Popen(
            [str(PYTHON), "data/streaming/stream_job.py"], cwd=ROOT,
            stdout=open(logs / "streaming.log", "a"), stderr=open(logs / "streaming.err.log", "a"),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        log.info("job de streaming relancé (reprise sur checkpoint)")

    # ------------------------------------------------------------ métriques
    def _refresh_metrics(self) -> None:
        try:
            summary = self.store.summary()
        except Exception:
            return
        for job_id in self.jobs:
            info = summary.get(job_id, {})
            ok = info.get("last_success_at")
            LAST_SUCCESS.labels(job_id).set(ok.timestamp() if ok else 0)
            last = info.get("last_run")
            if last and last["status"] in ("succeeded", "failed", "timeout"):
                LAST_STATUS.labels(job_id).set(1 if last["status"] == "succeeded" else 0)


