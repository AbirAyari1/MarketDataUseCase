"""Applique les migrations SQL de db/migrations dans l'ordre, une seule fois chacune.

Usage : .venv\\Scripts\\python db\\migrate.py
Les rôles de service (orders_svc, ...) sont créés ici avec les mots de passe lus dans .env,
pour qu'aucun mot de passe n'apparaisse dans les fichiers SQL.
"""
from pathlib import Path
import os

import psycopg
from psycopg import sql
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

SERVICE_ROLES = {
    "orders_svc": "ORDERS_DB_PASSWORD",
    "inventory_svc": "INVENTORY_DB_PASSWORD",
    "payments_svc": "PAYMENTS_DB_PASSWORD",
    "auth_svc": "AUTH_DB_PASSWORD",
    "streaming_svc": "STREAMING_DB_PASSWORD",
    "dashboard_svc": "DASHBOARD_DB_PASSWORD",
    "lake_reader": "LAKE_DB_PASSWORD",
    "batch_svc": "BATCH_DB_PASSWORD",
}


def admin_conninfo() -> str:
    return psycopg.conninfo.make_conninfo(
        host=os.environ["PG_HOST"],
        port=os.environ["PG_PORT"],
        dbname=os.environ["PG_DATABASE"],
        user=os.environ["PG_ADMIN_USER"],
        password=os.environ["PG_ADMIN_PASSWORD"],
    )


def ensure_roles(conn: psycopg.Connection) -> None:
    for role, env_var in SERVICE_ROLES.items():
        password = os.environ[env_var]
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        verb = "ALTER" if exists else "CREATE"
        conn.execute(
            sql.SQL(verb + " ROLE {} WITH LOGIN PASSWORD {}").format(sql.Identifier(role), sql.Literal(password))
        )


def main() -> None:
    with psycopg.connect(admin_conninfo(), autocommit=False) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS public.schema_migrations ("
            " version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        ensure_roles(conn)
        conn.commit()

        applied = {row[0] for row in conn.execute("SELECT version FROM public.schema_migrations")}
        for path in sorted((ROOT / "db" / "migrations").glob("*.sql")):
            if path.stem in applied:
                print(f"déjà appliquée : {path.name}")
                continue
            with conn.transaction():
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO public.schema_migrations(version) VALUES (%s)", (path.stem,))
            print(f"appliquée     : {path.name}")


if __name__ == "__main__":
    main()
