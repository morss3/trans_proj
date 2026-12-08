# load_test.py — нагрузочный тест: N одновременных запросов
# Запуск:
#   python load_test.py --users 10 --mode db      (только SQLite + Qdrant, без LLM, токены не тратятся)
#   python load_test.py --users 10 --mode agent   (полный агент, тратит токены, берёт минуты)

import argparse
import statistics
import time
from concurrent.futures import ThreadPoolExecutor

QUESTIONS = [
    "Почему трамвай 5 стоит на Ленина?",
    "Что с автобусом 10?",
    "Какие сейчас задержки?",
    "Как подписаться на маршрут?",
    "Троллейбус 12 опаздывает",
]


def run_db(q: str) -> None:
    from db import get_all_active_incidents
    from rag import rag_search
    get_all_active_incidents()
    rag_search(q, top_k=2)


def run_agent(q: str) -> None:
    from agent import agent
    agent.invoke({"messages": [("user", q)]})


def timed(fn, q):
    t = time.perf_counter()
    try:
        fn(q)
        return time.perf_counter() - t, None
    except Exception as e:  # noqa: BLE001
        return time.perf_counter() - t, f"{type(e).__name__}: {e}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", type=int, default=10)
    ap.add_argument("--mode", choices=["db", "agent"], default="db")
    args = ap.parse_args()
    fn = run_db if args.mode == "db" else run_agent

    if args.mode == "db":
        run_db(QUESTIONS[0])  # прогрев: загрузка модели эмбеддингов не должна попасть в замер

    questions = [QUESTIONS[i % len(QUESTIONS)] for i in range(args.users)]
    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.users) as pool:
        results = list(pool.map(lambda q: timed(fn, q), questions))
    total = time.perf_counter() - start

    times = [t for t, err in results if err is None]
    errors = [err for _, err in results if err]
    print(f"Запросов: {args.users}, успешно: {len(times)}, ошибок: {len(errors)}, всего {total:.1f} с")
    if times:
        print(f"Время ответа: среднее {statistics.mean(times):.2f} с, максимум {max(times):.2f} с")
    for e in errors[:3]:
        print("  ошибка:", e)


if __name__ == "__main__":
    main()
