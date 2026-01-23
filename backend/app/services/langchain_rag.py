import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any, Dict, List, Tuple

import requests
from langchain_community.vectorstores import Chroma
from langchain_core.documents import Document

from app.config import settings

logger = logging.getLogger(__name__)

CHROMA_DIR = os.path.join(settings.VECTOR_STORE_DIR, "chroma")
_STORE_LOCK = threading.Lock()
_VECTOR_STORES: Dict[int, Chroma] = {}
_EMBEDDINGS = None


def _ensure_chroma_dir() -> None:
    os.makedirs(CHROMA_DIR, exist_ok=True)


class GeminiEmbeddingFunction:
    def __init__(self, model: str, api_key: str, base_url: str):
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")

    def _embed(self, text: str) -> List[float]:
        url = f"{self.base_url}/models/{self.model}:embedContent?key={self.api_key}"
        payload = {"content": {"parts": [{"text": text}]}}
        response = requests.post(url, json=payload, timeout=60)
        response.raise_for_status()
        data = response.json()
        embedding = data.get("embedding", {}).get("values")
        if not embedding:
            raise ValueError("Gemini embeddings response missing values")
        return embedding

    def _batch_embed(self, texts: List[str]) -> List[List[float]]:
        url = f"{self.base_url}/models/{self.model}:batchEmbedContents?key={self.api_key}"
        payload = {
            "requests": [
                {
                    "model": f"models/{self.model}",
                    "content": {"parts": [{"text": text}]}
                }
                for text in texts
            ]
        }
        try:
            response = requests.post(url, json=payload, timeout=120)
            response.raise_for_status()
            data = response.json()
            embeddings = data.get("embeddings", [])
            if len(embeddings) != len(texts):
                raise ValueError("Gemini batch embeddings size mismatch")
            return [item.get("values", []) for item in embeddings]
        except requests.HTTPError:
            # Fallback to single-call embedding if batch format is rejected.
            return [self._embed(text) for text in texts]

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []

        batch_size = max(1, settings.GEMINI_EMBED_BATCH_SIZE)
        batches = [
            (idx, texts[idx:idx + batch_size])
            for idx in range(0, len(texts), batch_size)
        ]

        results: List[List[float]] = [None] * len(texts)
        worker_count = max(1, settings.GEMINI_EMBED_WORKERS)

        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            future_map = {
                executor.submit(self._batch_embed, batch): (start_idx, len(batch))
                for start_idx, batch in batches
            }
            for future in as_completed(future_map):
                start_idx, batch_len = future_map[future]
                embeddings = future.result()
                for offset, embedding in enumerate(embeddings):
                    results[start_idx + offset] = embedding

        return results

    def embed_query(self, text: str) -> List[float]:
        return self._embed(text)


def get_embeddings():
    global _EMBEDDINGS
    _ensure_chroma_dir()
    if _EMBEDDINGS is None:
        if not settings.GEMINI_API_KEY:
            raise ValueError("GEMINI_API_KEY is required for Gemini embeddings")
        _EMBEDDINGS = GeminiEmbeddingFunction(
            model=settings.GEMINI_EMBEDDING_MODEL,
            api_key=settings.GEMINI_API_KEY,
            base_url=settings.GEMINI_API_BASE
        )
    return _EMBEDDINGS


def get_vector_store(document_id: int) -> Chroma:
    _ensure_chroma_dir()
    with _STORE_LOCK:
        if document_id not in _VECTOR_STORES:
            _VECTOR_STORES[document_id] = Chroma(
                collection_name=f"doc_{document_id}",
                persist_directory=CHROMA_DIR,
                embedding_function=get_embeddings(),
                collection_metadata={"hnsw:space": "cosine"}
            )
        return _VECTOR_STORES[document_id]


def reset_vector_store(document_id: int) -> None:
    store = get_vector_store(document_id)
    try:
        store.delete_collection()
    except Exception as exc:
        logger.debug(f"Delete collection failed for doc {document_id}: {exc}")
    with _STORE_LOCK:
        _VECTOR_STORES.pop(document_id, None)


def index_document(
    document_id: int,
    texts: List[str],
    metadata_list: List[Dict[str, Any]]
) -> None:
    if len(texts) != len(metadata_list):
        raise ValueError("Number of texts must match metadata entries")

    reset_vector_store(document_id)

    docs = [
        Document(page_content=texts[idx], metadata=metadata_list[idx])
        for idx in range(len(texts))
    ]

    store = get_vector_store(document_id)
    store.add_documents(docs)
    store.persist()


def retrieve_context(
    document_id: int,
    query: str,
    top_k: int = 10,
    threshold: float = 0.01
) -> List[Dict[str, Any]]:
    store = get_vector_store(document_id)
    try:
        results: List[Tuple[Document, float]] = store.similarity_search_with_score(
            query,
            k=top_k
        )
    except Exception as exc:
        # Handle missing or corrupt local index state
        logger.warning(f"Vector store query failed for doc {document_id}: {exc}")
        reset_vector_store(document_id)
        return []

    context_chunks: List[Dict[str, Any]] = []
    seen_hashes = set()

    for doc, distance in results:
        chunk_text = doc.page_content or ""
        chunk_hash = hash(chunk_text)
        if chunk_hash in seen_hashes:
            continue
        seen_hashes.add(chunk_hash)

        similarity_score = max(0.0, 1.0 - float(distance))
        if similarity_score < threshold:
            continue

        metadata = doc.metadata or {}
        context_chunks.append({
            "chunk_id": metadata.get("chunk_id"),
            "chunk_index": metadata.get("chunk_index"),
            "page_number": metadata.get("page_number"),
            "text": chunk_text,
            "similarity_score": similarity_score,
            "char_start": metadata.get("char_start"),
            "char_end": metadata.get("char_end")
        })

    context_chunks.sort(key=lambda x: x.get("chunk_index", 0))
    return context_chunks


def get_vector_store_stats(document_id: int) -> Dict[str, Any]:
    store = get_vector_store(document_id)
    vector_count = 0

    try:
        vector_count = store._collection.count()
    except Exception:
        pass

    return {
        "document_id": document_id,
        "vector_count": vector_count,
        "index_type": "chroma",
        "last_updated": datetime.now().isoformat()
    }
