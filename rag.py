# rag.py — контракт 4: rag_search(query, top_k, filters)
# Агент (Человек 1) может вызывать его вместо прямой работы с Qdrant.

import os
from functools import lru_cache
from typing import Optional

os.environ.setdefault("NO_PROXY", "localhost,127.0.0.1")

from langchain_huggingface import HuggingFaceEmbeddings
from langchain_qdrant import QdrantVectorStore
from qdrant_client import QdrantClient
from qdrant_client.http import models

QDRANT_URL = os.getenv("QDRANT_URL", "http://localhost:6333")
COLLECTION = "incidents"


@lru_cache(maxsize=1)
def _store() -> QdrantVectorStore:
    # lru_cache: модель эмбеддингов и клиент создаются один раз, а не на каждый запрос
    client = QdrantClient(url=QDRANT_URL, timeout=60, check_compatibility=False)
    embeddings = HuggingFaceEmbeddings(
        model_name="intfloat/multilingual-e5-small",
        model_kwargs={"device": "cpu"},
        encode_kwargs={"normalize_embeddings": True},
    )
    return QdrantVectorStore(client=client, collection_name=COLLECTION, embedding=embeddings)


def rag_search(query: str, top_k: int = 5, filters: Optional[dict] = None) -> list[dict]:
    """Семантический поиск. filters, например: {"route": 5, "transport": "tram"}.
    Возвращает [{"text": str, "score": float, "metadata": dict}, ...]"""
    flt = None
    if filters:
        flt = models.Filter(must=[
            models.FieldCondition(key=f"metadata.{k}", match=models.MatchValue(value=v))
            for k, v in filters.items()
        ])
    results = _store().similarity_search_with_score(query, k=top_k, filter=flt)
    return [{"text": d.page_content, "score": float(s), "metadata": d.metadata}
            for d, s in results]
