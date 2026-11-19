"""Populate a Qdrant collection with the sample questions of the RAG knowledge-item dataset
(one vector per question, embedded whole).

Connection (names from try/example.env):
    QDRANT_URL, QDRANT_API_KEY      remote Qdrant (Cloud or self-hosted)
    POPULATING_COLLECTION           collection name (default: queryn_try)

If try/.env is missing, or QDRANT_URL isn't set (or is still the example value),
the data goes into a **local on-disk Qdrant** at try/data/qdrant_local — no
server, no Docker. Point Queryn at it with `file://<that path>`.

Usage:
    python populate_qdrant.py            # upsert (re-running is safe)
    python populate_qdrant.py --recreate # drop the collection first
"""

from __future__ import annotations

import argparse
import sys

import common


def connect():
    from qdrant_client import QdrantClient

    url = common.setting("QDRANT_URL")
    key = common.setting("QDRANT_API_KEY")
    if url:
        if not url.startswith(("http://", "https://")):
            url = f"https://{url}"
        return QdrantClient(url=url, api_key=key, timeout=60), url, "remote"
    common.LOCAL_QDRANT_PATH.mkdir(parents=True, exist_ok=True)
    path = str(common.LOCAL_QDRANT_PATH)
    return QdrantClient(path=path), f"file://{path}", "local"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--recreate", action="store_true", help="drop the collection first")
    args = ap.parse_args()

    from qdrant_client.models import Distance, PointStruct, VectorParams

    collection = common.collection_name()
    client, where, mode = connect()
    print(f"Qdrant ({mode}, settings from {common.env_source()}): {where}")
    if mode == "local":
        print("  QDRANT_URL not set → using the local on-disk database")

    items = common.load_items()
    m = common.embed_model()
    print(f"Embedding {len(items)} questions with {m['key']} ({m['model_id']}, {m['provider']}) …")
    vectors = common.embed([c["text"] for c in items])
    dim = len(vectors[0])

    try:
        if args.recreate and client.collection_exists(collection):
            client.delete_collection(collection)
        if not client.collection_exists(collection):
            client.create_collection(collection, vectors_config=VectorParams(
                size=dim, distance=Distance.COSINE))
        else:
            size = client.get_collection(collection).config.params.vectors.size
            if size != dim:
                print(f"✗ '{collection}' exists with dim {size}, but {common.embed_model()['key']} "
                      f"makes {dim}-d vectors. Re-run with --recreate, or set "
                      "POPULATING_COLLECTION to a new name.", file=sys.stderr)
                return 1
        points = [PointStruct(id=c["id"], vector=v,
                              payload={k: val for k, val in c.items() if k != "id"})
                  for c, v in zip(items, vectors)]
        client.upsert(collection, points=points, wait=True)
        total = client.count(collection, exact=True).count
    finally:
        client.close()      # releases the local file lock so Queryn can open it

    print(common.summary("Qdrant", where, collection, items, dim))
    print(f"  points in collection now: {total}")
    if total > len(items):
        print(f"  ⚠ {total - len(items)} points in this collection weren't written by this run "
              "(e.g. chunks from an older version). Re-run with --recreate to keep only the questions.")
    if mode == "local":
        print(f"\nIn Queryn → Vector stores, add a Qdrant store with URL:\n  {where}\n"
              "(local mode allows one process at a time: run this script before starting the engine.)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
