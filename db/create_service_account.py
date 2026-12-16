r"""Crée (ou met à jour) un compte technique à partir de sa clé d'API dans .env (format <compte>.<secret>).

Le compte <compte>@services.internal reçoit le rôle service_account ; seuls des hachés bcrypt sont stockés
(clé d'API et mot de passe inutilisable : un compte technique ne se connecte jamais par mot de passe).

Usage : .venv\Scripts\python db\create_service_account.py BATCH_SVC_API_KEY
"""
from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

import bcrypt
import psycopg
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def hashed(secret: str) -> str:
    return bcrypt.hashpw(secret.encode(), bcrypt.gensalt(rounds=12)).decode()  # même coût que le service Auth


def main(env_var: str) -> None:
    api_key = os.environ[env_var]
    account = api_key.partition(".")[0]
    email = f"{account}@services.internal"
    with psycopg.connect(host=os.environ["PG_HOST"], port=os.environ["PG_PORT"], dbname=os.environ["PG_DATABASE"],
                         user=os.environ["PG_ADMIN_USER"], password=os.environ["PG_ADMIN_PASSWORD"]) as conn:
        user_id = conn.execute(
            """INSERT INTO auth.users (email, password_hash, api_key_hash, is_service, is_active)
               VALUES (%s, %s, %s, true, true)
               ON CONFLICT (email) DO UPDATE SET api_key_hash = EXCLUDED.api_key_hash, is_active = true
               RETURNING id""",
            (email, hashed(secrets.token_urlsafe(32)), hashed(api_key)),
        ).fetchone()[0]
        conn.execute(
            """INSERT INTO auth.user_roles (user_id, role_id)
               SELECT %s, id FROM auth.roles WHERE name = 'service_account'
               ON CONFLICT DO NOTHING""",
            (user_id,),
        )
    print(f"compte technique prêt : {email} (rôle service_account)")


if __name__ == "__main__":
    main(sys.argv[1])
