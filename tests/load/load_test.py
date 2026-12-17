"""Test de charge : intégrité et performance de la base, puis temps de réponse des API.

Partie A (base) : sur une copie jetable de la base Market, jamais sur la vraie.
  A0. Coût d'une connexion neuve, comparé à une connexion déjà ouverte.
  A1. Survente : 400 acheteurs simultanés pour 100 pièces, avec le vrai code du service Stock.
  A2. Charge mixte pgbench (80 % lecture, 20 % création de commande) avec 1, 8, 16 puis 32 clients.
  A3. Contrôles d'intégrité après la charge.
Partie B (API) : lectures seules sur la plateforme lancée, avec 1, 10, 30 puis 60 clients, puis quota de la gateway.

Rapport : docs/load-test-report.md
Lancer (plateforme démarrée) : .venv\\Scripts\\python tests\\load\\load_test.py
"""
from __future__ import annotations

import ctypes
import os
import platform
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import httpx
from sqlalchemy import URL

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "db"), str(ROOT / "services" / "inventory-service")]
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from backup_restore_test import PG_BIN, connect, env_pg, pg_args  # noqa: E402  (charge aussi le .env)

from app.service import InventoryService  # noqa: E402
from market_common.db import make_session_factory  # noqa: E402
from market_common.errors import Conflict  # noqa: E402

TEST_DB = f"market_load_test_{uuid.uuid4().hex[:8]}"
BUYERS, PIECES, WORKERS = 400, 100, 32
DURATION_S = 40
GATEWAY = "http://127.0.0.1:8090/api/v1"

# Les requêtes de OrdersRepository.list_orders : la page et le total pour l'équipe, puis la page d'un client et ses lignes
READ_SQL = r"""
\set cid random(1, :customers)
SELECT o.*, c.name FROM orders.orders o JOIN orders.customers c ON c.id = o.customer_id
 WHERE o.status = 'paid' ORDER BY o.created_at DESC LIMIT 20;
SELECT count(*) FROM orders.orders WHERE status = 'paid';
SELECT o.id, o.status, i.product_id, i.quantity
  FROM (SELECT * FROM orders.orders WHERE customer_id = :cid ORDER BY created_at DESC LIMIT 20) o
 CROSS JOIN LATERAL (SELECT * FROM orders.order_items i WHERE i.order_id = o.id AND i.order_created_at = o.created_at) i;
SELECT count(*) FROM orders.orders WHERE customer_id = :cid;
"""
# Une commande et ses deux lignes : tout ou rien
WRITE_SQL = r"""
\set cid random(1, :customers)
\set q random(1, 3)
\set p1 random(100, 9000)
\set p2 random(100, 9000)
BEGIN;
WITH o AS (
  INSERT INTO orders.orders (customer_id, status, total_cents, currency, idempotency_key)
  SELECT id, 'paid', :q * :p1 + :p2, 'EUR', gen_random_uuid() FROM orders.customers ORDER BY id OFFSET :cid - 1 LIMIT 1
  RETURNING id, created_at
)
INSERT INTO orders.order_items (order_id, order_created_at, product_id, quantity, unit_price_cents)
SELECT o.id, o.created_at, l.product_id, l.quantity, l.price
  FROM o CROSS JOIN (VALUES (1, :q, :p1), (2, 1, :p2)) AS l(product_id, quantity, price);
COMMIT;
"""


def power() -> str:
    """Sur batterie, Windows bride le processeur : les chiffres n'ont de sens qu'avec cette information."""
    class Status(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_byte), ("flag", ctypes.c_byte), ("pct", ctypes.c_byte), ("_", ctypes.c_byte),
                    ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]
    if not hasattr(ctypes, "windll"):
        return "alimentation inconnue"
    st = Status()
    ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st))
    return "sur secteur" if st.ac == 1 else "**sur batterie** (processeur bridé par Windows)"


def pct(values: list[float], p: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(len(s) * p))]


def fr(x: float, d: int = 1) -> str:
    return f"{x:,.{d}f}".replace(",", " ").replace(".", ",")


def cold_start(lines: list[str]) -> None:
    """Sous Windows, chaque connexion PostgreSQL est un nouveau processus : c'est ce que le pool des services évite."""
    query = "SELECT * FROM orders.orders WHERE status = 'paid' ORDER BY created_at DESC LIMIT 20"
    opened, first, warm = [], [], []
    for _ in range(5):
        t0 = time.perf_counter()
        conn = connect(TEST_DB)
        opened.append((time.perf_counter() - t0) * 1000)
        for i in range(20):
            t0 = time.perf_counter()
            conn.execute(query).fetchall()
            (warm if i else first).append((time.perf_counter() - t0) * 1000)
        conn.close()
    lines += ["## A0. Connexion neuve ou connexion gardée ouverte", "",
              "| Étape | Temps médian |", "|---|---|", f"| Ouvrir une connexion | {fr(pct(opened, .5), 0)} ms |",
              f"| Première requête de cette connexion (PostgreSQL charge la description des partitions) | {fr(pct(first, .5), 0)} ms |",
              f"| Même requête ensuite | {fr(pct(warm, .5))} ms |", "",
              "D'où le **pool de connexions** de chaque service. Les mesures suivantes portent sur des connexions déjà ouvertes.", ""]


def oversell(lines: list[str]) -> bool:
    with connect(TEST_DB) as c:
        pid, wid = c.execute("SELECT product_id, warehouse_id FROM inventory.stock ORDER BY 1, 2 LIMIT 1").fetchone()
        c.execute("UPDATE inventory.stock SET quantity = reserved WHERE product_id = %s", (pid,))
        c.execute("UPDATE inventory.stock SET quantity = reserved + %s WHERE product_id = %s AND warehouse_id = %s", (PIECES, pid, wid))
    url = URL.create("postgresql+psycopg", "inventory_svc", os.environ["INVENTORY_DB_PASSWORD"],
                     os.environ["PG_HOST"], int(os.environ["PG_PORT"]), TEST_DB)
    factory = make_session_factory(url)  # mêmes réglages qu'en service : 15 connexions au plus

    def buy(n: int) -> tuple[str, float]:
        t0 = time.perf_counter()
        try:
            with factory() as s:
                InventoryService(s).reserve(900_000_000 + n, [(pid, 1)])
            out = "reserve"
        except Conflict:
            out = "refus"
        except Exception as exc:  # une erreur technique compte comme un échec du test
            out = type(exc).__name__
        return out, (time.perf_counter() - t0) * 1000

    def warm(_: int) -> None:
        with factory() as s:
            InventoryService(s).product_stock(pid)
            time.sleep(1)

    with ThreadPoolExecutor(10) as pool:  # les 10 connexions permanentes du pool sont ouvertes avant la mesure
        list(pool.map(warm, range(10)))
    t0 = time.perf_counter()
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(buy, range(BUYERS)))
    total = time.perf_counter() - t0
    factory.kw["bind"].dispose()
    count, ms = Counter(r for r, _ in results), [t for _, t in results]
    with connect(TEST_DB) as c:
        left = c.execute("SELECT sum(quantity - reserved) FROM inventory.stock WHERE product_id = %s", (pid,)).fetchone()[0]
        booked = c.execute("SELECT coalesce(sum(quantity), 0) FROM inventory.reservations WHERE order_id >= 900000000").fetchone()[0]
    waited = count["TimeoutError"]  # aucune connexion libre en 5 s (pool de 15 par service) : refusé, rien n'est écrit
    errors = BUYERS - count["reserve"] - count["refus"] - waited
    ok = count["reserve"] == PIECES and left == 0 and booked == PIECES and errors == 0
    lines += ["## A1. Survente : 400 acheteurs pour 100 pièces", "",
              f"{BUYERS} demandes d'une pièce du même produit, {WORKERS} en parallèle, par le vrai code du service Stock "
              "(`InventoryService.reserve`, verrou `FOR UPDATE`).", "",
              "| Mesure | Attendu | Obtenu |", "|---|---|---|",
              f"| Réservations acceptées | {PIECES} | {count['reserve']} |",
              f"| Refus « stock insuffisant » | {BUYERS - PIECES} avec la ligne suivante | {count['refus']} |",
              f"| Refus faute de connexion libre en 5 s (rien d'écrit) | — | {waited} |",
              f"| Autres erreurs | 0 | {errors} |",
              f"| Stock restant | 0 | {left} |",
              f"| Pièces réservées en base | {PIECES} | {booked} |",
              f"| Durée totale | — | {fr(total, 2)} s |",
              f"| Temps par demande, p50 / p95 | — | {fr(pct(ms, .5), 0)} / {fr(pct(ms, .95), 0)} ms |", "",
              f"**{'Aucune survente.' if ok else 'ÉCART : voir les chiffres ci-dessus.'}**", ""]
    return ok


def mixed(lines: list[str]) -> bool:
    lines += ["## A2. Charge mixte sur PostgreSQL", "",
              f"`pgbench`, {DURATION_S} s par palier, 80 % de lectures (les requêtes de la page Commandes) et 20 % de "
              "créations de commande avec deux lignes.", "",
              "Les premières secondes, où les connexions s'ouvrent, ne sont pas comptées.", "",
              "| Clients simultanés | Transactions | Transactions/s | p50 | p95 | p99 | Échecs |", "|---|---|---|---|---|---|---|"]
    all_ok = True
    with connect(TEST_DB) as c:
        c.execute("ANALYZE")
        customers = c.execute("SELECT count(*) FROM orders.customers").fetchone()[0]
    with tempfile.TemporaryDirectory() as tmp:
        for name, sql in (("read.sql", READ_SQL), ("write.sql", WRITE_SQL)):
            (Path(tmp) / name).write_text(sql, encoding="utf-8")
        for clients in (1, 8, 16, 32):
            prefix = f"log{clients}"
            run = subprocess.run([str(PG_BIN / "pgbench.exe"), *pg_args(), "-n", "-c", str(clients), "-j", str(min(clients, 8)),
                                  "-T", str(DURATION_S), "-D", f"customers={customers}", "-f", "read.sql@8", "-f", "write.sql@2",
                                  "-l", f"--log-prefix={prefix}", TEST_DB], cwd=tmp, env=env_pg(), capture_output=True, text=True)
            if run.returncode or "tps" not in run.stdout:
                raise RuntimeError(run.stderr[-800:])
            # journal pgbench : client, n° de transaction, durée en µs, script, heure de fin (s, µs)
            rows = [[int(x) for x in row.split()[:6]] for f in Path(tmp).glob(f"{prefix}.*") for row in f.read_text().splitlines()]
            firsts: dict[int, float] = {}
            for c, _, _, _, sec, us in rows:
                firsts[c] = min(firsts.get(c, 1e12), sec + us / 1e6)
            ready, end = max(firsts.values()), max(row[4] + row[5] / 1e6 for row in rows)
            ms = [row[2] / 1000 for row in rows if row[4] + row[5] / 1e6 - row[2] / 1e6 >= ready]
            failed = int(next(x for x in run.stdout.splitlines() if "failed transactions" in x).split(":")[1].split()[0])
            all_ok &= failed == 0 and len(firsts) == clients
            lines.append(f"| {clients} | {fr(len(ms), 0)} | {fr(len(ms) / (end - ready), 0)} | {fr(pct(ms, .5))} ms | {fr(pct(ms, .95))} ms | {fr(pct(ms, .99))} ms | {failed} |")
            print(lines[-1], flush=True)
    return all_ok


def integrity(lines: list[str], before: int) -> bool:
    checks = {
        "Commande dont le total diffère de ses lignes (commandes du test)":
            "SELECT count(*) FROM (SELECT o.id FROM orders.orders o JOIN orders.order_items i ON i.order_id = o.id AND i.order_created_at = o.created_at "
            f"WHERE o.id > {before} GROUP BY o.id, o.total_cents HAVING sum(i.quantity * i.unit_price_cents) <> o.total_cents) x",
        "Commande du test sans ses deux lignes":
            f"SELECT count(*) FROM (SELECT o.id FROM orders.orders o LEFT JOIN orders.order_items i ON i.order_id = o.id AND i.order_created_at = o.created_at "
            f"WHERE o.id > {before} GROUP BY o.id HAVING count(i.id) <> 2) x",
        "Ligne sans commande": "SELECT count(*) FROM orders.order_items i LEFT JOIN orders.orders o ON o.id = i.order_id AND o.created_at = i.order_created_at WHERE o.id IS NULL",
        "Stock négatif ou réservé supérieur au stock": "SELECT count(*) FROM inventory.stock WHERE quantity < 0 OR reserved > quantity OR reserved < 0",
        "Commande dans la partition par défaut": "SELECT count(*) FROM orders.orders_default",
    }
    with connect(TEST_DB) as c:
        created = c.execute(f"SELECT count(*) FROM orders.orders WHERE id > {before}").fetchone()[0]
        found = {label: c.execute(sql).fetchone()[0] for label, sql in checks.items()}
    lines += ["", "## A3. Intégrité après la charge", "", f"{fr(created, 0)} commandes créées pendant le test.", "",
              "| Contrôle | Anomalies |", "|---|---|"] + [f"| {k} | {v} |" for k, v in found.items()] + [""]
    return not any(found.values())


def api(lines: list[str]) -> None:
    login = httpx.post(f"{GATEWAY}/auth/login", timeout=15, json={
        "email": os.environ.get("TEST_ANALYST_EMAIL", "analyste@madeintunisia.tn"), "password": os.environ["DEMO_PASSWORD"]})
    login.raise_for_status()
    auth = {"Authorization": f"Bearer {login.json()['access_token']}"}
    gql = {"query": "{ products(limit: 20) { items { productId name priceCents attributes } } }"}
    targets = {
        "Commandes `GET /v1/orders`": ("GET", "http://127.0.0.1:8001/v1/orders?limit=20", None),
        "Catalogue GraphQL `products`": ("POST", "http://127.0.0.1:8004/v1/graphql", gql),
        "Stock `GET /v1/warehouses`": ("GET", "http://127.0.0.1:8002/v1/warehouses", None),
    }
    lines += ["## B1. Temps de réponse des API (lecture seule)", "",
              "Appels directs aux services, car la gateway limite volontairement chaque adresse à 30 requêtes/s. 10 s par palier, "
              "après une mise en route non mesurée ; une seule instance par service, client et serveur sur la même machine. "
              "Aux paliers de 30 et 60 clients, le poste est saturé, car il porte à la fois les clients, les services et les bases : ces paliers cherchent le plafond.", "",
              "| API | Clients | Requêtes/s | p50 | p95 | p99 | Erreurs |", "|---|---|---|---|---|---|---|"]
    for label, (method, url, body) in targets.items():
        with ThreadPoolExecutor(15) as pool:  # mise en route, non mesurée : le service ouvre ses connexions
            list(pool.map(lambda _: httpx.request(method, url, json=body, headers=auth, timeout=60), range(60)))
        for clients in (1, 10, 30, 60):
            stop = time.perf_counter() + 10

            def loop(_: int) -> list[tuple[float, bool]]:
                out = []
                with httpx.Client(headers=auth, timeout=15) as client:
                    while time.perf_counter() < stop:
                        t0 = time.perf_counter()
                        try:
                            r = client.request(method, url, json=body)
                            ok = r.status_code == 200 and "errors" not in (r.json() if body else {})
                        except httpx.HTTPError:
                            ok = False
                        out.append(((time.perf_counter() - t0) * 1000, ok))
                return out

            t0 = time.perf_counter()
            with ThreadPoolExecutor(clients) as pool:
                res = [x for part in pool.map(loop, range(clients)) for x in part]
            rate, ms = len(res) / (time.perf_counter() - t0), [t for t, _ in res]
            lines.append(f"| {label} | {clients} | {fr(rate, 0)} | {fr(pct(ms, .5), 0)} ms | {fr(pct(ms, .95), 0)} ms | {fr(pct(ms, .99), 0)} ms | {sum(not ok for _, ok in res)} |")
            print(lines[-1], flush=True)
            time.sleep(2)

    time.sleep(5)
    with ThreadPoolExecutor(40) as pool:
        codes = Counter(pool.map(lambda _: httpx.get(f"{GATEWAY}/warehouses", headers=auth, timeout=15).status_code, range(300)))
    lines += ["", "## B2. Quota de la gateway", "", "300 appels envoyés d'un coup depuis la même adresse (quota : 30/s, réserve de 60).", "",
              "| Réponse | Nombre |", "|---|---|"] + [f"| {code} | {n} |" for code, n in sorted(codes.items())] + [""]


def main() -> int:
    lines = [f"# Test de charge — {datetime.now():%d/%m/%Y %H:%M}", "",
             f"Poste : {platform.system()} {platform.release()}, {os.cpu_count()} processeurs logiques, environ 16 Go de mémoire, {power()}, "
             "avec toute la plateforme lancée à côté. Script : `tests/load/load_test.py`.", ""]
    with connect("postgres") as admin:
        admin.execute(f"CREATE DATABASE {TEST_DB}")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / "m.dump"
            subprocess.run([str(PG_BIN / "pg_dump.exe"), *pg_args(), "-d", os.environ["PG_DATABASE"], "-Fc", "-f", str(dump)], check=True, env=env_pg())
            subprocess.run([str(PG_BIN / "pg_restore.exe"), *pg_args(), "-d", TEST_DB, "-j", "4", str(dump)], check=True, env=env_pg())
        with connect(TEST_DB) as c:
            rows, last = c.execute("SELECT count(*), max(id) FROM orders.orders").fetchone()
        lines += [f"La partie A tourne sur une **copie jetable** de la base ({fr(rows, 0)} commandes), supprimée à la fin.", ""]
        cold_start(lines)
        ok = oversell(lines)
        ok = mixed(lines) and ok
        ok = integrity(lines, last) and ok
    finally:
        with connect("postgres") as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    api(lines)
    lines[4:4] = [f"**Résultat : {'intégrité conservée sous charge, aucune anomalie' if ok else 'ANOMALIES DÉTECTÉES'}.**", ""]
    (ROOT / "docs" / "load-test-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
