# Оценка качества агента

## Запуск

Из корня проекта в активном виртуальном окружении:

```powershell
python eval/run_eval.py --limit 3 --no-judge
python eval/run_eval.py --limit 3
python eval/report.py
```

`--limit N` оценивает первые N эталонных вопросов. `--no-judge` пропускает отдельные вызовы LLM-судьи, но сам агент по-прежнему отвечает на каждый вопрос. Полный прогон без `--limit` запускайте только после короткой проверки.

Результаты сохраняются в JSON и CSV. Итоговый Markdown-отчёт создаётся командой `python eval/report.py` в `eval/report.md`.

## Метрики

- **Relevance** — насколько ответ соответствует вопросу и ожидаемому intent.
- **Factuality** — оценка судьи с верхней границей по доле найденных в ответе `expected_facts`. Если ожидаемых фактов нет, проверяется честное сообщение об отсутствии данных.
- **Tone** — вежливость, отсутствие выдуманных сведений и честное обозначение ограничений.
- **Overall** — среднее трёх оценок, округлённое до двух знаков.
- **Escalation rate** — доля ответов, где агент создал тикет эскалации.
- **Avg latency** — среднее время ответа `core.ask`, без времени работы LLM-судьи.
- **Honest refusal rate** — доля ответов с сообщением об отсутствии сведений или невозможности ответить.
- **Intent accuracy** — совпадение intent узла классификации графа с эталонным intent.

Ориентир для `overall`: меньше 0.7 — проблема; 0.7–0.85 — нормально; выше 0.85 — хорошо.

## Бенчмарк

Запуск (по умолчанию считает оба набора: бота и админку):

```powershell
python eval/benchmark.py --limit 5 --runs 1
python eval/benchmark.py --suite bot --limit 5 --runs 3
python eval/benchmark.py --suite admin --limit 5 --runs 1
```

`--suite bot` считает набор бота из `eval/golden_set.json`: Task success, Tool calling, Latency (p50, p95), Token usage (input/output/cached), Cost efficiency, Argument accuracy. Файлы: `eval/benchmark_<время>.json` и `.csv`.

`--suite admin` считает набор LLM админки из `eval/admin_golden_set.json` (разбор событий диспетчера, разбор сообщений пассажиров, поиск дубликатов и сводка за день): Task success, Field accuracy, Latency (p50, p95), Token usage, Cost efficiency. Файлы: `eval/benchmark_admin_<время>.json` и `.csv`.

## Golden set

Добавьте объект в `golden_set.json` с уникальным `id`, реалистичным вопросом, ожидаемым intent (`incident`, `schedule`, `faq`, `off_topic`, `subscribe`, `unsubscribe`, `show_subscriptions`, `show_journeys`, `remove_journeys`, `user_report`, `show_report_status`), `expected_route`, `expected_transport`, 2–4 ключевыми `expected_facts`, `should_escalate` и короткими `notes`. Если для корректного ответа нет фактов, задайте `expected_facts` пустым списком: оценщик проверит честное обозначение отсутствия данных. Не записывайте полный правильный ответ вместо фактов.

Задачи админки лежат в `admin_golden_set.json`. Поля: `id`, `kind` (`event_parser`, `proposal_extract`, `proposal_fields`, `review`, `summarize`), `input` (или `day` и `stats` для сводки), `expected` (ожидаемые значения полей), `expected_facts` (подстроки в результате), `min_len` (минимальная длина поля), `expect_raises` (имя ожидаемого исключения) и `notes`.

## Ограничения

Метрики приблизительные: LLM-judge тоже может ошибаться, а факты проверяются простым поиском ожидаемых ключевых подстрок в ответе. Финальная проверка качества — ручная выборка вопросов, ответов и reasoning судьи.
