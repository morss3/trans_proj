# llm_judge.py — LLM-as-judge: проверяем, не выдумал ли бот факты
# Запуск:  python llm_judge.py --limit 20
# Берёт последние диалоги из таблицы dialogs, показывает судье вопрос, ответ и факты
# (активные инциденты из SQLite + найденное в Qdrant) и просит вердикт.
# Результат пишется в judge_report.csv

import argparse
import csv
import json
import re

try:
    from settings import create_opencode_model as create_model   # Алина: DeepSeek
except ImportError:                                               # старая версия проекта
    from core.settings import create_openrouter_model as create_model
from db import get_all_active_incidents, get_dialogs
from rag import rag_search

PROMPT = """Ты проверяешь ответ бота пассажирам транспорта.
Факты, которыми располагал бот:
АКТИВНЫЕ ИНЦИДЕНТЫ:
{incidents}

БАЗА ЗНАНИЙ:
{kb}

ВОПРОС ПАССАЖИРА: {question}
ОТВЕТ БОТА: {answer}

Оцени ответ. verdict:
- "ok": ответ опирается на факты выше или честно говорит, что данных нет;
- "hallucination": бот назвал маршрут, причину или время, которых нет в фактах;
- "off_topic": вопрос не про транспорт, а бот ответил по существу.
Верни только JSON: {{"verdict": "...", "reason": "одно предложение"}}"""


def judge_one(llm, d: dict, incidents_text: str) -> dict:
    kb = "\n".join(f"- {r['text']}" for r in rag_search(d["question"], top_k=3))
    prompt = PROMPT.format(incidents=incidents_text, kb=kb,
                           question=d["question"], answer=d["answer"])
    raw = llm.invoke(prompt).content
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        return json.loads(m.group(0))
    except Exception:
        return {"verdict": "unclear", "reason": raw[:200]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=20)
    args = ap.parse_args()

    dialogs = get_dialogs(args.limit)
    if not dialogs:
        print("В таблице dialogs пока пусто. Диалоги пишет бот через db.log_dialog().")
        return

    llm = create_model()
    incidents = get_all_active_incidents()
    incidents_text = "\n".join(f"- маршрут {i.route} ({i.transport}): {i.reason}"
                               for i in incidents) or "нет активных инцидентов"

    rows, stats = [], {}
    for d in dialogs:
        res = judge_one(llm, d, incidents_text)
        stats[res["verdict"]] = stats.get(res["verdict"], 0) + 1
        rows.append({"id": d["id"], "question": d["question"], "answer": d["answer"],
                     "rating": d["rating"], "verdict": res["verdict"], "reason": res.get("reason", "")})

    with open("judge_report.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print("Итог:", stats, "— подробности в judge_report.csv")
    print("Примечание: судья сверяет ответ с ТЕКУЩИМ состоянием реестра, а не с тем, что было в момент диалога.")


if __name__ == "__main__":
    main()
