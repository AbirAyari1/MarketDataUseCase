r"""Job batch « reco-graph-rebuild » : recharge le graphe Neo4j des recommandations via l'API (gateway).

Passe par l'API plutôt que par Neo4j directement : le service Recommandations met alors son consommateur
Kafka en pause pendant le chargement (verrou interne), donc aucune commande n'est comptée deux fois.
Compte technique du moteur batch : clé BATCH_SVC_API_KEY → JWT (rôle service_account).

Usage : .venv\Scripts\python services\batch-engine\tasks\reco_rebuild.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[3] / ".env")
GATEWAY = os.environ.get("GATEWAY_URL", "http://127.0.0.1:8090") + "/api/v1"


def main() -> None:
    token = httpx.post(f"{GATEWAY}/auth/service-token", headers={"X-API-Key": os.environ["BATCH_SVC_API_KEY"]}, timeout=10)
    token.raise_for_status()
    r = httpx.post(f"{GATEWAY}/recommendations/rebuild", headers={"Authorization": f"Bearer {token.json()['access_token']}"}, timeout=300)
    if r.status_code != 200:
        print(f"rechargement refusé : HTTP {r.status_code} {r.text[:300]}", file=sys.stderr)
        sys.exit(1)
    b = r.json()
    print(f"graphe rechargé : {b['orders']} commandes, {b['products']} produits, {b['pairs']} paires en {b['duration_s']} s")


if __name__ == "__main__":
    main()
