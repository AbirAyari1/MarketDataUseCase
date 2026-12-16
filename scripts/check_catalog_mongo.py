"""Volet Catalogue, point 1 : montrer que les produits sont dans MongoDB, avec un index texte (nom, description)
et un index sur la catégorie. Lecture seule : ne modifie rien.

    .venv\\Scripts\\python scripts\\check_catalog_mongo.py [mot à chercher]
"""
import sys

from pymongo import MongoClient

db = MongoClient("mongodb://localhost:27017", serverSelectionTimeoutMS=3000)["market"]
catalog = db["catalog"]

print("== 1. Les produits sont dans MongoDB (base market, collection catalog)")
print(f"   {catalog.count_documents({})} produits")
doc = catalog.find_one({"product_id": 1}, {"_id": 0, "product_id": 1, "name": 1, "category": 1, "price_cents": 1, "attributes": 1})
print(f"   exemple : {doc}")

print("\n== 2. Les index")
for idx in catalog.list_indexes():
    keys = sorted(idx["weights"]) if "weights" in idx else dict(idx["key"])
    extra = f"  (langue : {idx['default_language']})" if "default_language" in idx else ""
    extra += "  (unique)" if idx.get("unique") else ""
    print(f"   {idx['name']:<22} {keys}{extra}")

word = sys.argv[1] if len(sys.argv) > 1 else "tapis"
print(f"\n== 3. L'index texte : recherche « {word} » dans le nom et la description")
for d in catalog.find({"$text": {"$search": word}}, {"_id": 0, "product_id": 1, "name": 1, "score": {"$meta": "textScore"}}).sort([("score", {"$meta": "textScore"})]).limit(5):
    print(f"   #{d['product_id']:<3} {d['name']}  (pertinence {d['score']:.2f})")
plan = catalog.find({"$text": {"$search": word}}).explain()["queryPlanner"]["winningPlan"]
print(f"   plan MongoDB : {'TEXT (index texte utilisé)' if 'TEXT' in str(plan) else plan}")

print("\n== 4. L'index catégorie : produits par catégorie")
for c in catalog.aggregate([{"$group": {"_id": "$category", "n": {"$sum": 1}}}, {"$sort": {"_id": 1}}]):
    print(f"   {c['_id']:<16} {c['n']}")
plan = catalog.find({"category": "Poterie", "status": "active"}).explain()["queryPlanner"]["winningPlan"]
used = "idx_category_status" if "idx_category_status" in str(plan) else "aucun index"
print(f"   filtre « Poterie » → plan MongoDB : IXSCAN sur {used}")
