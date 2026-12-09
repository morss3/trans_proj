"""Загружает справочные и архивные данные в Qdrant."""

import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from dotenv import load_dotenv
from langchain_core.documents import Document
from qdrant_client.http.models import Distance, VectorParams

from rag import COLLECTION, EMBEDDING_DIMENSION, create_qdrant_client, get_vector_store

ROOT = Path(__file__).resolve().parent


def main() -> None:
    load_dotenv(ROOT / ".env")
    data = json.loads((ROOT / "data" / "knowledge_base.json").read_text(encoding="utf-8"))
    documents = [
        Document(
            page_content=item["text"],
            metadata={
                "doc_id": item["id"],
                **{key: item[key] for key in ("type", "topic", "route", "transport") if key in item},
            },
        )
        for item in data
    ]
    ids = [str(uuid5(NAMESPACE_URL, f"mut-transport-bot:{item['id']}")) for item in data]
    client = create_qdrant_client()
    if not client.collection_exists(COLLECTION):
        client.create_collection(
            collection_name=COLLECTION,
            vectors_config=VectorParams(size=EMBEDDING_DIMENSION, distance=Distance.COSINE),
        )
    get_vector_store().add_documents(documents, ids=ids)
    print(f"Данные загружены в Qdrant: {len(documents)} документов.")


if __name__ == "__main__":
    main()
