"""Инструменты агента для поиска по реестру и базе знаний."""

import os

from langchain_core.tools import tool
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_qdrant import QdrantVectorStore
from qdrant_client import QdrantClient

from mocks import mock_get_active_incidents, mock_get_all_active_incidents

os.environ["NO_PROXY"] = "localhost,127.0.0.1"

client = QdrantClient(
    host="localhost",
    port=6333,
    timeout=60,
    prefer_grpc=False,
    check_compatibility=False,
)
embeddings = HuggingFaceEmbeddings(
    model_name="intfloat/multilingual-e5-small",
    model_kwargs={"device": "cpu"},
    encode_kwargs={"normalize_embeddings": True},
)
vector_store = QdrantVectorStore(
    client=client,
    collection_name="incidents",
    embedding=embeddings,
)


@tool
def search_incidents(query: str) -> str:
    """Ищет в базе знаний (FAQ, причины задержек, общие правила), а не в реестре инцидентов."""
    results = vector_store.similarity_search(query, k=2)
    if not results:
        return "В базе знаний нет информации по этому запросу."
    return "\n".join(
        f"[FAQ: {document.metadata.get('topic', 'общая информация')}] "
        f"{document.page_content}"
        for document in results
    )


@tool
def get_active_incidents(route: int, transport: str) -> str:
    """Возвращает активные инциденты по номеру маршрута и типу транспорта."""
    incidents = mock_get_active_incidents(route, transport)
    if not incidents:
        return f"На маршруте {route} ({transport}) активных задержек нет."
    return "\n".join(
        f"Маршрут {incident.route} ({incident.transport}): {incident.reason}"
        for incident in incidents
    )


@tool
def get_all_active_incidents() -> str:
    """Возвращает все активные инциденты в городе."""
    incidents = mock_get_all_active_incidents()
    if not incidents:
        return "В городе нет активных задержек."
    return "\n".join(
        f"Маршрут {incident.route} ({incident.transport}): {incident.reason}"
        for incident in incidents
    )
