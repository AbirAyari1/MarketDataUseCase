"""Photos produits réelles : Wikimedia Commons → S3 (SeaweedFS, bucket catalog-media) → MongoDB.

La liste des photos retenues (une par produit, vérifiée à la main) est dans db/product_photos.json :
    { "<product_id>": { "file": "File:….jpg", "author": "…", "license": "CC BY-SA 4.0", "source": "https://commons…" } }

Pour chaque produit :
1. résolution de l'URL de la photo en 1024 px via l'API Commons ;
2. téléchargement puis dépôt dans s3://catalog-media/products/<id>.jpg ;
3. MongoDB : image_url = /api/v1/media/products/<id>.jpg (servie par le catalogue, via la gateway)
   et image_credit = {author, license, source}, affiché sous la photo comme l'exigent les licences CC BY / BY-SA.

Les photos sont hébergées chez nous (pas de lien direct vers Commons) : pas de dépendance à un site tiers à l'affichage.
Idempotent : un produit dont la photo est déjà dans S3 n'est pas retéléchargé (--force pour tout refaire).

Usage : .venv\\Scripts\\python db\\import_product_photos.py [--force] [--only 1,2,3] [--cache DOSSIER]
  --cache : dossier de photos <id>.jpg déjà téléchargées depuis Commons (Commons limite le débit : évite de retélécharger).
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

import boto3
import httpx
from botocore.exceptions import ClientError
from dotenv import load_dotenv
from pymongo import MongoClient

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

BUCKET = os.environ.get("CATALOG_MEDIA_BUCKET", "catalog-media")
WIDTH = 1024
UA = {"User-Agent": "catalog-photo-import/1.0 (student data-engineering project)"}


def s3_client():
    return boto3.client(
        "s3", endpoint_url=os.environ["S3_ENDPOINT"], aws_access_key_id=os.environ["S3_ACCESS_KEY"],
        aws_secret_access_key=os.environ["S3_SECRET_KEY"], region_name="us-east-1",
    )


def exists(s3, key: str) -> bool:
    try:
        s3.head_object(Bucket=BUCKET, Key=key)
        return True
    except ClientError:
        return False


def get(http: httpx.Client, url: str, **params) -> httpx.Response:
    for attempt in range(6):
        try:
            r = http.get(url, params=params or None)
            if r.status_code == 200:
                return r
        except httpx.HTTPError:
            pass
        time.sleep(4 * (attempt + 1))  # Commons limite le débit (429) : on ralentit
    raise RuntimeError(f"échec du téléchargement : {url}")


def image_url(http: httpx.Client, file_title: str) -> str:
    r = get(http, "https://commons.wikimedia.org/w/api.php", action="query", format="json", titles=file_title,
            prop="imageinfo", iiprop="url|mime", iiurlwidth=WIDTH)
    page = next(iter(r.json()["query"]["pages"].values()))
    info = page["imageinfo"][0]
    if info.get("mime") != "image/jpeg":
        raise RuntimeError(f"{file_title} : JPEG attendu, reçu {info.get('mime')}")
    return info.get("thumburl") or info["url"]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--only", default="", help="liste d'identifiants produit, ex. 1,2,3")
    parser.add_argument("--cache", type=Path, default=None, help="dossier de photos <id>.jpg déjà téléchargées")
    args = parser.parse_args()

    photos: dict = json.loads((ROOT / "db" / "product_photos.json").read_text(encoding="utf-8"))
    only = {p.strip() for p in args.only.split(",") if p.strip()}
    s3 = s3_client()
    try:
        s3.create_bucket(Bucket=BUCKET)
    except ClientError:
        pass  # déjà créé
    db = MongoClient(os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017"))[os.environ.get("MONGO_DATABASE", "market")]
    http = httpx.Client(headers=UA, timeout=30, follow_redirects=True)

    done = skipped = 0
    for pid, photo in sorted(photos.items(), key=lambda kv: int(kv[0])):
        if only and pid not in only:
            continue
        key = f"products/{pid}.jpg"
        if args.force or not exists(s3, key):
            cached = args.cache / f"{pid}.jpg" if args.cache else None
            if cached and cached.exists():
                body = cached.read_bytes()
            else:
                body = get(http, image_url(http, photo["file"])).content
                time.sleep(1.5)
            if not body.startswith(b"\xff\xd8"):
                raise RuntimeError(f"produit {pid} : le fichier n'est pas un JPEG")
            s3.put_object(Bucket=BUCKET, Key=key, Body=body, ContentType="image/jpeg")
            done += 1
        else:
            skipped += 1
        credit = {"author": photo["author"], "license": photo["license"], "source": photo["source"]}
        result = db.catalog.update_one(
            {"product_id": int(pid)}, {"$set": {"image_url": f"/api/v1/media/{key}", "image_credit": credit}}
        )
        if result.matched_count == 0:
            print(f"  produit {pid} absent du catalogue")
    print(f"photos importées : {done}, déjà présentes : {skipped}")


if __name__ == "__main__":
    main()
