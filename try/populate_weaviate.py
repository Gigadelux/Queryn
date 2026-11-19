"""Populate a Weaviate collection with the sample questions of the RAG knowledge-item dataset
(one vector per question, embedded whole).

Connection (names from try/example.env):
    WEAVIATE_DB_URL, WEAVIATE_API_KEY   Weaviate Cloud cluster (or any https/http URL)
    POPULATING_COLLECTION               collection name (default: queryn_try;
                                        Weaviate capitalises it → Queryn_try)

If try/.env is missing, or WEAVIATE_DB_URL isn't set (or is still the example
value), it uses a **local Weaviate** at http://localhost:8080 (gRPC 50051).
Unlike Qdrant, the Weaviate client has no file-only mode, so the local fallback
is a server; start one with:

    docker run -d -p 8080:8080 -p 50051:50051 cr.weaviate.io/semitechnologies/weaviate:latest

Usage:
    python populate_weaviate.py            # upsert (re-running is safe)
    python populate_weaviate.py --recreate # drop the collection first
"""

from __future__ import annotations

import argparse
import sys
import warnings
from urllib.parse import urlparse

# Noise from weaviate-client's dependency authlib; harmless, not ours to fix.
# authlib installs an "always show" filter when imported, so import it first and
# add ours afterwards (newer filters take precedence).
try:
    import authlib.deprecate  # noqa: F401
except ImportError:
    pass
warnings.filterwarnings("ignore", message="The httpx module is deprecated")

import common

LOCAL_URL = "http://localhost:8080"


def class_name(name: str) -> str:
    import re

    clean = re.sub(r"[^0-9A-Za-z_]", "_", name.strip()) or "Queryn"
    if not clean[0].isalpha():
        clean = "C" + clean
    return clean[0].upper() + clean[1:]


# Some Weaviate deployments (e.g. Weaviate Cloud sandboxes) only allow specific
# vector index types and reject the client's default `hnsw` with a 422
# CONFIG_NOT_ALLOWED that lists the allowed ones. Prefer hnsw; if refused, retry
# with the first allowed type the server names, keeping cosine distance.
_INDEX_PREFERENCE = ("hnsw", "hfresh", "dynamic", "flat")


def _allowed_index_types(exc: Exception) -> list[str]:
    import re

    text = str(exc)
    if "CONFIG_NOT_ALLOWED" not in text and "not allowed for vector_index_type" not in text:
        return []
    m = re.search(r"Allowed values:\s*([A-Za-z_,\s]+)", text)
    found = re.findall(r"[a-z_]+", m.group(1)) if m else []
    if not found:
        m = re.search(r"'allowed':\s*\[([^\]]*)\]", text)
        found = re.findall(r"'([a-z_]+)'", m.group(1)) if m else []
    return found


def create_self_provided_collection(client, name: str, **kwargs) -> str:
    """Create a self-provided-vector collection with cosine distance, falling back
    to an index type the server allows. Returns the index type used."""
    from weaviate.classes.config import Configure, VectorDistances

    def attempt(index: str) -> None:
        factory = getattr(Configure.VectorIndex, index)
        client.collections.create(
            name,
            vector_config=Configure.Vectors.self_provided(
                vector_index_config=factory(distance_metric=VectorDistances.COSINE)),
            **kwargs,
        )

    try:
        attempt("hnsw")
        return "hnsw"
    except Exception as exc:  # noqa: BLE001
        allowed = _allowed_index_types(exc)
        choice = next((t for t in _INDEX_PREFERENCE if t in allowed and t != "hnsw"), None)
        if choice is None or not hasattr(Configure.VectorIndex, choice):
            raise
        attempt(choice)
        return choice


def connect():
    import weaviate
    from weaviate.classes.init import Auth

    url = common.setting("WEAVIATE_DB_URL")
    key = common.setting("WEAVIATE_API_KEY")
    auth = Auth.api_key(key) if key else None
    if url:
        host = urlparse(url if "://" in url else f"https://{url}")
        if host.hostname and host.hostname.endswith((".weaviate.cloud", ".weaviate.network")):
            client = weaviate.connect_to_weaviate_cloud(cluster_url=host.geturl(),
                                                        auth_credentials=auth)
        else:
            secure = host.scheme == "https"
            client = weaviate.connect_to_custom(
                http_host=host.hostname, http_port=host.port or (443 if secure else 8080),
                http_secure=secure, grpc_host=host.hostname,
                grpc_port=443 if secure else 50051, grpc_secure=secure,
                auth_credentials=auth)
        return client, host.geturl(), "remote"
    try:
        client = weaviate.connect_to_local(host="localhost", port=8080, grpc_port=50051)
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(
            f"✗ WEAVIATE_DB_URL isn't set and no local Weaviate answered at {LOCAL_URL} ({exc}).\n"
            "  Start one:  docker run -d -p 8080:8080 -p 50051:50051 "
            "cr.weaviate.io/semitechnologies/weaviate:latest\n"
            "  or set WEAVIATE_DB_URL / WEAVIATE_API_KEY in try/.env") from exc
    return client, LOCAL_URL, "local"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--recreate", action="store_true", help="drop the collection first")
    args = ap.parse_args()

    from weaviate.classes.config import DataType, Property

    collection = class_name(common.collection_name())
    client, where, mode = connect()
    print(f"Weaviate ({mode}, settings from {common.env_source()}): {where}")
    if mode == "local":
        print("  WEAVIATE_DB_URL not set → using the local Weaviate server")

    try:
        if not client.is_ready():
            print("✗ Weaviate isn't ready.", file=sys.stderr)
            return 1

        items = common.load_items()
        m = common.embed_model()
        print(f"Embedding {len(items)} questions with {m['key']} ({m['model_id']}, {m['provider']}) …")
        vectors = common.embed([c["text"] for c in items])
        dim = len(vectors[0])

        if args.recreate and client.collections.exists(collection):
            client.collections.delete(collection)
        if not client.collections.exists(collection):
            index = create_self_provided_collection(
                client, collection,
                properties=[
                    Property(name="question_id", data_type=DataType.TEXT),
                    Property(name="text", data_type=DataType.TEXT),
                    Property(name="topic", data_type=DataType.TEXT),
                    Property(name="ground_truth", data_type=DataType.TEXT),
                    Property(name="row_index", data_type=DataType.INT),
                    Property(name="embedding_model", data_type=DataType.TEXT),
                    Property(name="embedding_model_key", data_type=DataType.TEXT),
                    Property(name="source", data_type=DataType.TEXT),
                ],
            )
            print(f"  created '{collection}' (vector index: {index}, cosine)")
        coll = client.collections.get(collection)
        sample = coll.query.fetch_objects(limit=1, include_vector=True).objects
        if sample:
            vec = sample[0].vector
            have = len(next(iter(vec.values())) if isinstance(vec, dict) else vec)
            if have != dim:
                print(f"✗ '{collection}' holds {have}-d vectors, but {common.embed_model()['key']} "
                      f"makes {dim}-d vectors. Re-run with --recreate, or set "
                      "POPULATING_COLLECTION to a new name.", file=sys.stderr)
                return 1
        with coll.batch.fixed_size(batch_size=64) as batch:
            for c, v in zip(items, vectors):
                batch.add_object(properties={k: val for k, val in c.items() if k != "id"},
                                 uuid=c["id"], vector=v)
        failed = coll.batch.failed_objects
        if failed:
            print(f"✗ {len(failed)} objects failed, e.g. {failed[0].message}", file=sys.stderr)
            return 1
        total = coll.aggregate.over_all(total_count=True).total_count
    finally:
        client.close()

    print(common.summary("Weaviate", where, collection, items, dim))
    print(f"  objects in collection now: {total}")
    if total > len(items):
        print(f"  ⚠ {total - len(items)} objects in this collection weren't written by this run "
              "(e.g. chunks from an older version). Re-run with --recreate to keep only the questions.")
    print(f"\nIn Queryn → Vector stores, add a Weaviate store with URL:\n  {where}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
