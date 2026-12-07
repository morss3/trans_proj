# seed_qdrant.py
from langchain_qdrant import QdrantVectorStore
from qdrant_client import QdrantClient
from qdrant_client.http.models import Distance, VectorParams
from langchain_core.documents import Document
from langchain_huggingface import HuggingFaceEmbeddings

# 1. Подключаемся к Qdrant
client = QdrantClient(url="http://localhost:6333", timeout = 30)

# 2. Создаём коллекцию (размерность 384 для multilingual-e5-small)
collection_name = "incidents"
if client.collection_exists(collection_name):
    client.delete_collection(collection_name)
client.create_collection(
    collection_name=collection_name,
    vectors_config=VectorParams(size=384, distance=Distance.COSINE),
)

# 3. Создаём локальные эмбеддинги.
embeddings = HuggingFaceEmbeddings(
    model_name="intfloat/multilingual-e5-small",
    model_kwargs={'device': 'cpu'},
    encode_kwargs={'normalize_embeddings': True}
)
# 4. Создаём векторное хранилище и добавляем документы
vector_store = QdrantVectorStore(
    client=client,
    collection_name=collection_name,
    embedding=embeddings,
)

docs = [
    Document(page_content="Задержки общественного транспорта могут возникать из-за дорожной обстановки, поломок, ДТП, погодных условий и плановых работ.", metadata={"type": "faq", "topic": "причины задержек"}),
    Document(page_content="Если транспорт задерживается, проверьте актуальную информацию о маршруте в официальном реестре и следуйте указаниям перевозчика.", metadata={"type": "faq", "topic": "что делать при задержке"}),
    Document(page_content="Чтобы получать уведомления о задержках, подпишитесь на нужный маршрут в настройках бота. Для прекращения уведомлений удалите подписку.", metadata={"type": "faq", "topic": "подписка на уведомления"}),
    Document(page_content="Плановые работы на дорогах или путях могут временно изменить движение и увеличить время поездки. Сроки и маршруты уточняйте в официальных сообщениях.", metadata={"type": "faq", "topic": "плановые работы"}),
    Document(page_content="Сильный дождь, снегопад, гололёд и другие неблагоприятные погодные условия могут замедлить движение транспорта.", metadata={"type": "faq", "topic": "погодные условия"}),
    Document(page_content="Техническая неисправность транспортного средства или инфраструктуры может привести к задержке или временному изменению движения.", metadata={"type": "faq", "topic": "технические неисправности"}),
    Document(page_content="Дорожно-транспортное происшествие может ограничить проезд общественного транспорта и вызвать задержки на маршрутах поблизости.", metadata={"type": "faq", "topic": "ДТП"}),
    Document(page_content="Чтобы пожаловаться на работу общественного транспорта, укажите маршрут, время и место происшествия и обратитесь к оператору через доступный канал поддержки.", metadata={"type": "faq", "topic": "как пожаловаться"}),
    Document(page_content="Расписание маршрутов уточняйте в официальных источниках перевозчика или в расписании, предоставляемом транспортным ботом.", metadata={"type": "faq", "topic": "расписание"}),
    Document(page_content="Активная задержка — это подтверждённое и ещё не завершённое нарушение движения, которое находится в официальном реестре.", metadata={"type": "faq", "topic": "активная задержка"}),
]
vector_store.add_documents(docs)
print("Данные загружены в Qdrant.")