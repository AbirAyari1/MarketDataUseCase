"""Démonstration jury : panne VOLONTAIRE du traitement temps réel (Spark), puis reprise SANS PERTE NI DOUBLON.

1. Photo de départ : position de fin du topic order-events, commandes du jour et alertes (via l'API du tableau de bord).
2. ARRÊT de Spark (processus python stream_job.py et sa JVM). La boutique continue de marcher : les services
   n'appellent pas Spark, ils écrivent dans Kafka (outbox, ADR-010). Sur la Vue d'ensemble, plus d'alerte.
3. Pendant la panne, tu passes des commandes dans le navigateur (carte 4242 payée, 9995 refusée, 9979 volée).
   Leurs événements s'empilent dans Kafka : le script affiche ce qui attend.
4. REDÉMARRAGE de Spark : il relit son checkpoint (offsets Kafka déjà traités + état des fenêtres) et reprend
   juste après le dernier lot validé. Les alertes manquées apparaissent, avec « détectée en N s ».
5. Preuve : chaque commande passée pendant la panne est comptée UNE fois dans les chiffres du jour, et chaque
   paiement refusé a son alerte. Les écritures sont idempotentes (UPSERT, ON CONFLICT DO NOTHING, dédoublonnage
   par event_id) : un lot rejoué après la panne ne compte rien deux fois.

Usage : .venv\\Scripts\\python scripts\\demo_spark_recovery.py
Prévoir ~1 min pour le redémarrage de Spark (fermer les applications gourmandes en mémoire avant la soutenance).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
from confluent_kafka import Consumer, TopicPartition
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
G = "http://127.0.0.1:8090/api/v1"
METRICS = "http://127.0.0.1:8010/metrics"
TOPIC = "order-events"
KAFKA = "127.0.0.1:9092"
PY = ROOT / ".venv" / "Scripts" / "python.exe"


def step(n: int, text: str) -> None:
    print(f"\n=== {n}. {text}")


def token() -> str:
    r = httpx.post(f"{G}/auth/login", json={"email": os.environ["TEST_ADMIN_EMAIL"], "password": os.environ["DEMO_PASSWORD"]}, timeout=60)
    r.raise_for_status()
    return r.json()["access_token"]


def dashboard(h: dict) -> tuple[dict, set[str]]:
    summary = httpx.get(f"{G}/dashboard/summary", headers=h, timeout=30).json()
    alerts = httpx.get(f"{G}/alerts", params={"limit": 200}, headers=h, timeout=30).json()["items"]
    return summary, {a["alert_id"] for a in alerts}


def end_offsets(consumer: Consumer) -> dict[int, int]:
    parts = consumer.list_topics(TOPIC, timeout=10).topics[TOPIC].partitions
    return {p: consumer.get_watermark_offsets(TopicPartition(TOPIC, p), timeout=10)[1] for p in parts}


def read_between(consumer: Consumer, start: dict[int, int], end: dict[int, int]) -> list[dict]:
    """Relit les événements arrivés pendant la panne (lecture seule, aucun offset de groupe validé)."""
    todo = {p: (start[p], end[p]) for p in end if end[p] > start.get(p, 0)}
    if not todo:
        return []
    consumer.assign([TopicPartition(TOPIC, p, lo) for p, (lo, _) in todo.items()])
    events, remaining = [], sum(hi - lo for lo, hi in todo.values())
    deadline = time.time() + 30
    while remaining and time.time() < deadline:
        m = consumer.poll(1)
        if m is None or m.error():
            continue
        if m.offset() < todo[m.partition()][1]:
            events.append(json.loads(m.value()))
            remaining -= 1
    return events


def spark_processes() -> list[int]:
    ps = ("Get-CimInstance Win32_Process | Where-Object { $_.Name -ne 'powershell.exe' -and "
          "$_.CommandLine -match 'stream_job.py|pyspark' } | ForEach-Object { $_.ProcessId }")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True).stdout
    return [int(x) for x in out.split()]


def start_spark() -> None:
    """Même lancement que start-all.ps1 (Start-Process, fenêtre cachée) : le lanceur Windows de Spark a besoin
    d'une console, un processus détaché sans console fait échouer le démarrage de la JVM."""
    ps = (f"Start-Process -FilePath '{PY}' -ArgumentList 'data\\streaming\\stream_job.py' -WorkingDirectory '{ROOT}' "
          f"-WindowStyle Hidden -RedirectStandardOutput '{ROOT / 'logs' / 'streaming.log'}' "
          f"-RedirectStandardError '{ROOT / 'logs' / 'streaming.err.log'}'")
    # Aucun handle hérité : sinon Spark garderait ouverte la sortie du script (un terminal ou un tube attendrait).
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def spark_ready(pending: int) -> bool:
    """Prêt = serveur de métriques de Spark joignable, et, s'il y avait des événements en attente, retard Kafka
    revenu à 0 sur order-events. Spark ne publie le retard qu'après un lot contenant des données : sans événement
    en attente, il n'y a rien à rattraper."""
    try:
        text = httpx.get(METRICS, timeout=3).text
    except httpx.HTTPError:
        return False
    if pending == 0:
        return True
    lags = [line for line in text.splitlines() if line.startswith("stream_kafka_lag_messages{") and TOPIC in line]
    return len(lags) >= 3 and all(float(line.rsplit(" ", 1)[1]) == 0 for line in lags)


def main() -> None:
    h = {"Authorization": f"Bearer {token()}"}
    consumer = Consumer({"bootstrap.servers": KAFKA, "group.id": "demo-spark-recovery-lecture", "enable.auto.commit": False})

    step(1, "Photo de départ")
    if not spark_processes():
        sys.exit("Spark ne tourne pas : lance d'abord start-all.ps1.")
    before_summary, before_alerts = dashboard(h)
    start = end_offsets(consumer)
    print(f"Commandes du jour : {before_summary['orders']} (payées {before_summary['orders_paid']}, refusées {before_summary['orders_failed']})")
    print(f"Fin du topic {TOPIC} : {sum(start.values())} messages")

    step(2, "PANNE VOLONTAIRE : arrêt de Spark")
    for pid in spark_processes():
        subprocess.run(["taskkill", "/PID", str(pid), "/F", "/T"], capture_output=True)
    time.sleep(2)
    print("Spark arrêté." if not spark_processes() else "ATTENTION : un processus Spark tourne encore.")
    print("Sur la Vue d'ensemble : la pastille Kafka passe au rouge (plus de lecteur), aucune nouvelle alerte.")

    step(3, "Pendant la panne : passe des commandes dans le navigateur")
    print("  4242 4242 4242 4242 → payée   |   4000 0000 0000 9995 → refusée   |   4000 0000 0000 9979 → carte volée")
    input("La boutique marche toujours. Appuie sur Entrée quand tu as fini... ")
    end = end_offsets(consumer)
    events = read_between(consumer, start, end)
    created = {e["order_id"] for e in events if e["event_type"] == "order_created"}
    failed = [e for e in events if e["event_type"] == "order_payment_failed"]
    paid = [e for e in events if e["event_type"] == "order_paid"]
    print(f"En attente dans Kafka, non traités : {len(events)} événements — {len(created)} commande(s), "
          f"{len(paid)} payée(s), {len(failed)} refusée(s)")

    step(4, "REPRISE : redémarrage de Spark sur son checkpoint")
    start_spark()
    t0 = time.time()
    while not spark_ready(len(events)):
        if time.time() - t0 > 300:
            sys.exit("Spark n'a pas repris en 5 min : voir logs\\streaming.err.log")
        time.sleep(3)
        print(f"  ... redémarrage ({int(time.time() - t0)} s)", end="\r")
    print(f"Spark a repris et rattrapé son retard en {int(time.time() - t0)} s (retard Kafka : 0).")
    time.sleep(4)  # laisser le tableau de bord relire les lots écrits

    step(5, "Preuve : rien de perdu, rien en double")
    after_summary, after_alerts = dashboard(h)
    gained = after_summary["orders"] - before_summary["orders"]
    print(f"Commandes du jour : {before_summary['orders']} → {after_summary['orders']} (+{gained}) ; "
          f"passées pendant la panne : {len(created)}  →  {'OK, chacune comptée une fois' if gained == len(created) else 'ÉCART (autre trafic pendant la démo ?)'}")
    missing = []
    for e in failed:
        ids = {f"payment_failure:{e['order_id']}", f"fraud_suspected:stolen_card:{e['order_id']}"}
        if not ids & after_alerts:
            missing.append(e["order_id"])
    new_alerts = len(after_alerts - before_alerts)
    print(f"Paiements refusés pendant la panne : {len(failed)} ; alertes manquantes : {missing or 'aucune'} ; "
          f"nouvelles alertes affichées : {new_alerts}")
    consumer.close()


if __name__ == "__main__":
    main()
