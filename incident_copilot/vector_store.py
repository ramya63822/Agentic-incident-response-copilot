
"""Create and query the ChromaDB knowledge base."""

import os
import threading
from pathlib import Path

import chromadb
from dotenv import load_dotenv
from sentence_transformers import SentenceTransformer

from incident_copilot.document_processor import build_chunks


BASE_DIR = Path(__file__).resolve().parent.parent
# Scripts such as rebuild_knowledge_base.py import this module first.
load_dotenv()

# IRC_CHROMA_DIR moves the persistent index (e.g. onto a volume).
CHROMA_DIR = Path(os.getenv("IRC_CHROMA_DIR", "").strip() or BASE_DIR / "data" / "chroma_db")

COLLECTION_NAME = "incident_knowledge"

EMBEDDING_MODEL = "all-MiniLM-L6-v2"


# Load the local embedding model.
embedding_model = SentenceTransformer(EMBEDDING_MODEL)


def _open_collection():
    """Open the persistent collection; return ``(collection, error)``.

    A damaged store must not stop modules that import this one (the
    dashboard imports it at start-up): the error is kept and raised when
    the knowledge base is used, where retrieval failures are non-fatal.
    """
    try:
        client = chromadb.PersistentClient(path=str(CHROMA_DIR))
        return client.get_or_create_collection(
            name=COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        ), None
    except Exception as exc:  # noqa: BLE001 - any store failure
        return None, f"{type(exc).__name__}: {exc}"


collection, collection_error = _open_collection()


def _require_collection():
    if collection is None:
        raise RuntimeError(
            f"Knowledge base unavailable ({collection_error}). Remove "
            f"{CHROMA_DIR} and run python rebuild_knowledge_base.py."
        )
    return collection


AUTO_INIT_ENV = "IRC_AUTO_INIT_KNOWLEDGE_BASE"

# Serialises initialisation within one process (Streamlit runs sessions in
# threads). Across processes, index_documents uses deterministic ids and
# upsert, so a concurrent second initialisation cannot add duplicates.
_init_lock = threading.Lock()


def auto_init_enabled() -> bool:
    """``IRC_AUTO_INIT_KNOWLEDGE_BASE`` (default true)."""
    raw = os.getenv(AUTO_INIT_ENV, "").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def ensure_knowledge_base() -> int:
    """Index the knowledge files if the collection is empty.

    Returns the number of chunks indexed: 0 when the collection already has
    data (it is never re-indexed or duplicated here; run
    ``rebuild_knowledge_base.py`` after editing knowledge files).
    """
    collection = _require_collection()
    if collection.count() > 0:
        return 0
    with _init_lock:
        if collection.count() > 0:  # another session finished first
            return 0
        return index_documents()


def index_documents() -> int:
    """Rebuild the knowledge base using current document chunks."""

    collection = _require_collection()
    chunks = build_chunks()

    # Remove old records to prevent stale chunks.
    existing = collection.get()

    if existing["ids"]:
        collection.delete(ids=existing["ids"])

    if not chunks:
        return 0

    embeddings = embedding_model.encode(
        [chunk["content"] for chunk in chunks],
        normalize_embeddings=True,
    ).tolist()

    # upsert, not add: chunk ids are deterministic, so concurrent or
    # repeated indexing overwrites records instead of duplicating them.
    collection.upsert(
        ids=[chunk["id"] for chunk in chunks],
        documents=[chunk["content"] for chunk in chunks],
        metadatas=[chunk["metadata"] for chunk in chunks],
        embeddings=embeddings,
    )

    return len(chunks)




def search_knowledge(
    query: str,
    top_k: int = 3,
    max_per_source: int = 2,
    max_distance: float = 0.75,
    source_type: str | None = None,
) -> list[dict]:
    """Retrieve relevant and diverse knowledge chunks.

    ``source_type`` (``"runbook"`` or ``"historical_incident"``) restricts the
    search with a ChromaDB metadata filter. Diversity is enforced per
    document: per runbook file, and per historical incident id.
    """

    if not query.strip():
        raise ValueError("Query cannot be empty")

    if top_k < 1:
        raise ValueError("top_k must be at least 1")

    if max_per_source < 1:
        raise ValueError("max_per_source must be at least 1")

    if not 0 <= max_distance <= 2:
        raise ValueError("max_distance must be between 0 and 2")

    collection = _require_collection()
    count = collection.count()

    if count == 0 and auto_init_enabled():
        ensure_knowledge_base()
        count = collection.count()

    if count == 0:
        return []

    query_embedding = embedding_model.encode(
        query,
        normalize_embeddings=True,
    ).tolist()

    query_options = {}

    if source_type is not None:
        query_options["where"] = {"type": source_type}

    results = collection.query(
        query_embeddings=[query_embedding],
        n_results=min(count, max(top_k * 3, top_k)),
        include=["documents", "metadatas", "distances"],
        **query_options,
    )

    retrieved = []
    source_counts = {}

    for index, content in enumerate(results["documents"][0]):

        metadata = results["metadatas"][0][index]
        distance = results["distances"][0][index]

        if distance > max_distance:
            continue

        source = metadata["source"]

        # Historical incidents share one file; diversify per incident.
        document_key = (
            f'{source}:{metadata["incident_id"]}'
            if metadata.get("incident_id")
            else source
        )

        source_counts.setdefault(document_key, 0)

        if source_counts[document_key] >= max_per_source:
            continue

        retrieved.append({
            "content": content,
            "source": source,
            "type": metadata["type"],
            "metadata": metadata,
            "distance": distance,
        })

        source_counts[document_key] += 1

        if len(retrieved) >= top_k:
            break

    return retrieved

