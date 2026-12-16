"""Accès MongoDB : collection `catalog` (+ compteur pour des product_id entiers partagés avec PostgreSQL)."""
from __future__ import annotations

import re
from datetime import datetime, timezone

from pymongo import ASCENDING, MongoClient, ReturnDocument, TEXT
from pymongo.collection import Collection

from market_common.config import env


class CatalogRepository:
    def __init__(self, client: MongoClient | None = None):
        self.client = client or MongoClient(env("MONGO_URL", "mongodb://localhost:27017"), serverSelectionTimeoutMS=3000)
        db = self.client[env("MONGO_DATABASE", "market")]
        self.products: Collection = db["catalog"]
        self.counters: Collection = db["counters"]

    def ensure_indexes(self) -> None:
        self.products.create_index([("product_id", ASCENDING)], unique=True, name="uq_product_id")
        self.products.create_index([("category", ASCENDING), ("status", ASCENDING)], name="idx_category_status")
        self.products.create_index([("name", TEXT), ("description", TEXT)], name="txt_name_description", default_language="french")

    def next_product_id(self) -> int:
        doc = self.counters.find_one_and_update(
            {"_id": "product_id"}, {"$inc": {"seq": 1}}, upsert=True, return_document=ReturnDocument.AFTER
        )
        return int(doc["seq"])

    def _query(self, category: str | None, search: str | None, status: str | None, region: str | None) -> dict:
        query: dict = {}
        if category:
            query["category"] = category
        if status:
            query["status"] = status
        if region:
            query["region"] = {"$regex": f"^{re.escape(region)}$", "$options": "i"}
        if search:
            query["$text"] = {"$search": search}
        return query

    def find(self, category=None, search=None, status="active", region=None, limit=20, offset=0) -> tuple[list[dict], int]:
        query = self._query(category, search, status, region)
        cursor = self.products.find(query).sort("product_id", ASCENDING).skip(offset).limit(limit)
        return list(cursor), self.products.count_documents(query)

    def get(self, product_id: int) -> dict | None:
        return self.products.find_one({"product_id": product_id})

    def categories(self) -> list[dict]:
        pipeline = [
            {"$match": {"status": "active"}},
            {"$group": {"_id": "$category", "count": {"$sum": 1}}},
            {"$sort": {"_id": 1}},
        ]
        return [{"name": c["_id"], "productCount": c["count"]} for c in self.products.aggregate(pipeline)]

    def insert(self, doc: dict) -> dict:
        doc["indexed_at"] = datetime.now(timezone.utc)
        self.products.insert_one(doc)
        return doc

    def update(self, product_id: int, changes: dict) -> dict | None:
        changes["indexed_at"] = datetime.now(timezone.utc)
        return self.products.find_one_and_update(
            {"product_id": product_id}, {"$set": changes}, return_document=ReturnDocument.AFTER
        )

    def delete(self, product_id: int) -> None:
        self.products.delete_one({"product_id": product_id})
