# MUT Transport Bot

Чат-бот для информирования пассажиров о задержках транспорта. Отвечает на вопросы на естественном языке, использует оперативный реестр (SQLite) для точных фактов и векторную базу знаний (Qdrant) для семантического поиска.

---

## Стек

- **Python 3.12** — язык разработки
- **LangChain / LangGraph** — оркестрация агента (граф состояний, middleware)
- **Qdrant** — векторная БД для семантического поиска (RAG, база знаний)
- **HuggingFace Embeddings** (`intfloat/multilingual-e5-small`) — локальные эмбеддинги (размерность 384)
- **DeepSeek** — LLM для классификации и формулировки ответов
- **Docker** — контейнеризация Qdrant
- **SQLite** — инциденты, расписания, подписки и тикеты

---

## Архитектура: две базы — две роли

| | **SQLite (реляционная)** | **Qdrant (векторная)** |
|---|---|---|
| **Что хранит** | Точные факты: `route`, `transport`, `status`, `start_time` | Смысловые эмбеддинги FAQ и общих причин задержек |
| **Зачем** | Ответить на «есть ли **активная** задержка на маршруте 5?» | Ответить на «какие причины задержек?» |
| **Кто заполняет** | Диспетчер через `confirm_incident` | Скрипт `seed_qdrant.py` (один раз) |
| **Когда обновляется** | При каждом новом инциденте | При обновлении базы знаний (редко) |

**Важно:** мы не дублируем каждый инцидент в Qdrant, чтобы избежать рассинхронизации. Агент сначала проверяет SQLite (оперативный реестр), потом Qdrant (база знаний).

---

## Быстрый старт

### 1. Клонировать репозиторий

```bash
git clone https://github.com/morss3/trans_proj.git
cd trans_proj
```

### 2. Установить зависимости

```bash
pip install -r requirements.txt
```

### 3. Настроить `.env` по `.env.example`

```env
DEEPSEEK_API_KEY=твой_ключ_deepseek
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-flash
```

> **Важно:** `.env` не коммитится в git (см. `.gitignore`).

### 4. Запустить Qdrant в Docker

```bash
docker compose up -d
```

Проверка: `docker ps` — контейнер `qdrant` должен быть `Up`.

### 5. Загрузить данные

```bash
python seed_db.py
python seed_qdrant.py
```

`seed_db.py` обновляет расписания из `data/schedules.json`. Чтобы добавить демо-инцидент с трамваем №5, запусти `python seed_db.py --demo`. `seed_qdrant.py` загружает базу знаний из `data/knowledge_base.json` и обновляет её записи при повторном запуске.

### 6. Запустить агента

```bash
python agent.py
```

### 7. Сквозной тест (диспетчер → бот)

```bash
python test_e2e.py
```

Тест использует временную SQLite. Для автоматических тестов выполни `python -m pytest`.

### 8. Запустить Telegram и ВК

Добавь `TELEGRAM_BOT_KEY` и `VK_TOKEN` в `.env`, затем выполни `python main.py`. Для запуска одного бота используй `python tg.py` или `python vk.py` и токен выбранной платформы.

Команды одинаковы в Telegram и ВК. `/subscribe 5 tram` подписывает на трамвай №5, `/subscribe 5` использует тип `bus`, `/my_subscriptions` показывает подписки, `/unsubscribe 5` удаляет подписки на маршрут №5. При подтверждении нового инцидента уведомления получают подписчики соответствующего маршрута и типа транспорта.

---

## Структура проекта

```
├── agent.py              # LangGraph-агент + 3 инструмента (RAG + SQLite)
├── graph.py              # StateGraph с детерминированной маршрутизацией
├── tools.py              # Инструменты и клиент Qdrant
├── core.py               # Реализации контрактных функций
├── agent_logger.py       # Middleware для логирования шагов агента в agent.log
├── event_parser.py       # process_event: парсер текста диспетчера (LLM + Pydantic)
├── db.py                 # SQLite для инцидентов, расписаний, подписок и тикетов
├── seed_db.py            # Загрузка расписаний и демо-инцидента
├── transport_utils.py    # Нормализация названий транспорта (трамвай → tram)
├── seed_qdrant.py        # Загрузка базы знаний в Qdrant
├── settings.py           # Настройки LLM (DeepSeek)
├── contract.py           # Контракты между модулями (сигнатуры функций)
├── test_e2e.py           # Сквозной тест: диспетчер → парсинг → ответ пассажиру
├── test_contracts.py     # Тесты контрактных реализаций
├── docker-compose.yaml   # Qdrant в Docker
├── .env                  # Секреты (не коммитится)
├── .gitignore
└── README.md
```

---

## Контракты и реализации

- Типы и сигнатуры — в `contract.py`. Реализации — в `core.py`. Импортируйте функции из `core.py`.
- `notify_subscribers` доставляет сообщения через адаптеры, `create_ticket` сохраняет обращения в SQLite.
- Контрактные функции синхронные. При вызове из async-кода (aiogram) используйте `asyncio.to_thread`.

---

## Архитектура агента

- Агент реализован как LangGraph `StateGraph` в `graph.py`. Узлы: `classify` → `incident` / `faq` / `schedule` / `off_topic` → `formulate` → `escalate`.
- Детерминированный роутинг: `off_topic` не вызывает LLM, что экономит токены и снижает риск галлюцинаций.
- `agent.py` — тонкий адаптер, сохраняющий обратную совместимость с `core.ask()` и `test_e2e.py`.

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	classify(classify)
	incident(incident)
	faq(faq)
	schedule(schedule)
	off_topic(off_topic)
	formulate(formulate)
	escalate(escalate)
	__end__([<p>__end__</p>]):::last
	__start__ --> classify;
	classify -.-> faq;
	classify -.-> incident;
	classify -.-> off_topic;
	classify -.-> schedule;
	faq --> formulate;
	formulate -. &nbsp;end&nbsp; .-> __end__;
	formulate -.-> escalate;
	incident -.-> faq;
	incident -.-> formulate;
	schedule --> formulate;
	escalate --> __end__;
	off_topic --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

Исходная Mermaid-диаграмма: [`docs/graph.mmd`](./docs/graph.mmd).

---

## Как это работает

### Сценарий 1: пассажир спрашивает про конкретный маршрут

1. Пассажир: «Почему трамвай 5 стоит на Ленина?»
2. Агент вызывает `get_active_incidents(5, "tram")` → SQLite → точный статус.
3. Если нужен общий ответ о причинах задержек — `search_incidents` → FAQ и общие сведения в Qdrant.
4. LLM формулирует ответ на основе данных.

### Сценарий 2: пассажир спрашивает про место (без маршрута)

1. Пассажир: «Что случилось на Ленина?»
2. Агент вызывает `get_all_active_incidents()` → SQLite → все активные инциденты.
3. Если есть инцидент на Ленина — отвечает по нему (актуальные данные).
4. Если нет — сообщает об отсутствии инцидента в официальном реестре. Для общего вопроса о причинах или FAQ использует `search_incidents` → Qdrant.

### Сценарий 3: диспетчер вводит инцидент

1. Диспетчер: «ДТП на Ленина, трамвай 5 стоит».
2. `process_event` (LLM + Pydantic) разбирает текст в `ParsedEvent`.
3. `confirm_incident` сохраняет инцидент в SQLite.
4. Агент видит новый инцидент и отвечает пассажирам.

---

## Инструменты агента

| Инструмент | Когда вызывать | Источник |
|---|---|---|
| `get_active_incidents(route, transport)` | Конкретный маршрут и тип | SQLite |
| `get_all_active_incidents()` | Общая картина, все инциденты | SQLite |
| `search_incidents(query)` | Причина, место, FAQ, общие вопросы | Qdrant |

---

## Статус

- [x] RAG-поиск в Qdrant (Контракт 4)
- [x] Инциденты, расписания и тикеты в SQLite (Контракт 3)
- [x] Парсер текста диспетчера `process_event` (Контракт 2)
- [x] Третий инструмент `get_all_active_incidents` (общая картина)
- [x] Middleware для логирования шагов агента
- [x] Сквозной тест «диспетчер → бот»
- [ ] Админ-панель диспетчера (Человек 2)
- [x] Адаптеры Telegram и ВК
- [x] Подписки в SQLite и рассылка уведомлений при подтверждении инцидента

---

## Примечания

- На Windows с VPN добавлен `NO_PROXY=localhost,127.0.0.1`, чтобы локальные сервисы ходили напрямую.
- Эмбеддинги локальные, не зависят от внешних API.
- Подключение LLM настраивается через `DEEPSEEK_API_KEY`, `DEEPSEEK_MODEL` и `DEEPSEEK_BASE_URL`.
- `recursion_limit=8` ограничивает количество шагов агента (защита от зацикливания).
- Логи агента пишутся в `agent.log` (middleware в `agent_logger.py`).

---

## Лицензия

Учебный проект. Кейс МУТ «Метроэлектротранс».
