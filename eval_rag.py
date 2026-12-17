# eval_rag.py — метрики качества поиска (RAG) на data/rag_testset.json
# Запуск:  python eval_rag.py          (Qdrant должен быть запущен и загружен seed_qdrant.py)
#
# recall@k — доля вопросов, где нужный документ попал в первые k результатов
# MRR      — средняя величина 1/позиция первого правильного документа (чем ближе к 1, тем лучше)

import json
from pathlib import Path

from rag import rag_search

ROOT = Path(__file__).resolve().parent
KS = (1, 2, 5)


def main() -> None:
    tests = json.loads((ROOT / "data" / "rag_testset.json").read_text(encoding="utf-8"))
    hits = {k: 0 for k in KS}
    rr_sum = 0.0
    misses = []

    for t in tests:
        found = [r["metadata"].get("doc_id") for r in rag_search(t["question"], top_k=max(KS))]
        expected = set(t["expected_ids"])
        rank = next((i + 1 for i, d in enumerate(found) if d in expected), None)
        for k in KS:
            if rank is not None and rank <= k:
                hits[k] += 1
        rr_sum += 1 / rank if rank else 0
        if rank is None or rank > 2:
            misses.append((t["question"], t["expected_ids"], found[:3]))

    n = len(tests)
    print(f"Вопросов: {n}")
    for k in KS:
        print(f"recall@{k}: {hits[k] / n:.2f}")
    print(f"MRR: {rr_sum / n:.2f}")
    if misses:
        print("\nПроблемные вопросы (нужный документ не в топ-2):")
        for q, exp, got in misses:
            print(f"  - {q}\n      ждали {exp}, нашли {got}")


if __name__ == "__main__":
    main()
