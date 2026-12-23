"""Бенчмарк агента MUT Transport Bot и LLM админ-панели.

Запуск:
    python eval/benchmark.py --suite all --limit 5 --runs 1
    python eval/benchmark.py --suite bot --limit 5 --runs 3
    python eval/benchmark.py --suite admin --limit 5 --runs 1

Набор задач бота (eval/golden_set.json) даёт метрики:
    - Task success (процент успешного выполнения)
    - Tool calling (процент корректных вызовов)
    - Latency (p50, p95)
    - Token usage (input, output, cached)
    - Cost efficiency (стоимость успешной задачи)
    - Argument accuracy (процент корректной передачи аргументов)

Набор задач админки (eval/admin_golden_set.json) даёт метрики:
    - Task success (все ожидаемые поля, факты и исключения верны)
    - Field accuracy (доля верных полей, фактов и проверок)
    - Latency (p50, p95), Token usage, Cost efficiency
"""

import argparse
import csv
import json
import math
import os
import sys
import time
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from langchain_core.callbacks import get_usage_metadata_callback

import admin.intelligence as intelligence
import core
import event_parser
import graph
import proposal_parser
from contract import AgentResponse
from journeys import reply_to_command as reply_to_journey_command
from passenger_reports import reply_to_report_command

EVAL_DIR = Path(__file__).resolve().parent
GOLDEN_SET_PATH = EVAL_DIR / "golden_set.json"
ADMIN_GOLDEN_SET_PATH = EVAL_DIR / "admin_golden_set.json"

INTENT_TO_TOOL = {
    "incident": "incident",
    "schedule": "schedule",
    "faq": "faq",
    "off_topic": "off_topic",
    "subscribe": "subscribe",
    "unsubscribe": "unsubscribe",
    "show_subscriptions": "show_subscriptions",
    "show_journeys": "show_journeys",
    "remove_journeys": "remove_journeys",
    "user_report": "user_report",
    "show_report_status": "show_report_status",
}

_REFUSAL_MARKERS = (
    "нет данных",
    "данных нет",
    "нет информации",
    "активных задержек нет",
    "временно недоступно",
    "не могу помочь",
    "не располагаю",
)

_INITIAL_STATE_KEYS = [
    "messages", "user_id", "platform", "intent", "route", "transport",
    "destination", "tool_result", "response", "escalated", "ticket_id",
    "confidence", "user_dissatisfied", "wants_operator", "trips",
    "incident_found", "subscription_action", "journey_action", "journey_filter",
    "origin_stop", "destination_stop", "street", "report_stop", "report_reason",
    "report_draft", "report_id", "block_from", "block_to", "corrected",
    "report_all_routes",
]


def _initial_state(user_id: str, platform: str, text: str) -> dict[str, Any]:
    return {
        "messages": [("user", text)],
        "user_id": user_id,
        "platform": platform,
        "intent": "faq",
        "route": None,
        "transport": None,
        "destination": None,
        "tool_result": None,
        "response": None,
        "escalated": False,
        "ticket_id": None,
        "confidence": 0.0,
        "user_dissatisfied": False,
        "wants_operator": False,
        "trips": [],
        "incident_found": False,
        "subscription_action": None,
        "journey_action": None,
        "journey_filter": None,
        "origin_stop": None,
        "destination_stop": None,
        "street": None,
        "report_stop": None,
        "report_reason": None,
        "report_draft": None,
        "report_id": None,
        "block_from": None,
        "block_to": None,
        "corrected": "",
        "report_all_routes": False,
    }


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (p / 100.0)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[low]
    frac = rank - low
    return ordered[low] + (ordered[high] - ordered[low]) * frac


def _sum_usage(usage: dict[str, Any]) -> tuple[int, int, int]:
    input_tokens = 0
    output_tokens = 0
    cached_tokens = 0
    for model_usage in (usage or {}).values():
        if not isinstance(model_usage, dict):
            continue
        input_tokens += int(model_usage.get("input_tokens", 0) or 0)
        output_tokens += int(model_usage.get("output_tokens", 0) or 0)
        details = model_usage.get("input_token_details") or {}
        cached_tokens += int(details.get("cache_read", 0) or 0)
    return input_tokens, output_tokens, cached_tokens


def _execute_task(text: str) -> tuple[AgentResponse | None, list[str], dict[str, Any], str | None, bool]:
    """Выполняет одну задачу и возвращает ответ, список узлов и состояние."""
    user_id = "benchmark_user"
    platform = "telegram"

    reply = reply_to_journey_command(user_id, platform, text)
    if reply is None:
        reply = reply_to_report_command(user_id, platform, text)
    if reply is not None:
        return AgentResponse(text=reply), ["journey_or_report_command"], {}, None, True

    state = _initial_state(user_id, platform, text)
    nodes: list[str] = []
    final_state: dict[str, Any] = dict(state)
    try:
        for chunk in graph.graph.stream(state, stream_mode="updates"):
            for node_name, update in chunk.items():
                nodes.append(node_name)
                if isinstance(update, dict):
                    final_state.update(update)
    except Exception as exc:  # noqa: BLE001
        return None, nodes, final_state, f"{type(exc).__name__}: {exc}", False

    response = AgentResponse(
        text=final_state.get("response") or "",
        escalated=bool(final_state.get("escalated", False)),
        ticket_id=final_state.get("ticket_id"),
    )
    return response, nodes, final_state, None, False


def _task_success(task: dict[str, Any], response: AgentResponse | None, final_state: dict[str, Any], error: str | None) -> bool:
    if error is not None or response is None:
        return False
    answer = response.text or ""
    facts = task.get("expected_facts") or []
    if facts:
        coverage = sum(1 for fact in facts if str(fact).casefold() in answer.casefold()) / len(facts)
        fact_ok = coverage >= 0.5
    else:
        fact_ok = bool(answer.strip())
    escalation_ok = bool(response.escalated) == bool(task.get("should_escalate", False))
    return fact_ok and escalation_ok


def _argument_accuracy(task: dict[str, Any], response: AgentResponse | None, final_state: dict[str, Any]) -> float | None:
    expected: dict[str, Any] = {}
    if "expected_route" in task:
        expected["route"] = task.get("expected_route")
    if "expected_transport" in task:
        expected["transport"] = task.get("expected_transport")
    if "expected_escalated" in task:
        expected["escalated"] = bool(task.get("expected_escalated"))
    else:
        expected["escalated"] = bool(task.get("should_escalate", False))
    expected.update(task.get("expected_args") or {})

    if not expected:
        return None

    final_state = final_state or {}
    actual: dict[str, Any] = {}
    for key in expected:
        if key == "escalated":
            actual[key] = bool(getattr(response, "escalated", False)) if response is not None else None
        else:
            actual[key] = final_state.get(key)

    matches = sum(1 for key in expected if actual.get(key) == expected.get(key))
    return matches / len(expected)


def _filter_tasks(tasks: list[dict[str, Any]], limit: int | None, ids: list[str] | None) -> list[dict[str, Any]]:
    if ids:
        wanted = set(ids)
        tasks = [task for task in tasks if task["id"] in wanted]
    if limit is not None:
        if limit < 1:
            raise ValueError("--limit должен быть не меньше 1.")
        tasks = tasks[:limit]
    return tasks


def run_benchmark(
    limit: int | None = None,
    runs: int = 1,
    output_dir: Path = EVAL_DIR,
    ids: list[str] | None = None,
) -> dict[str, Any]:
    tasks = _filter_tasks(
        json.loads(GOLDEN_SET_PATH.read_text(encoding="utf-8")), limit, ids
    )
    if runs < 1:
        raise ValueError("--runs должен быть не меньше 1.")

    input_price = float(os.getenv("BENCHMARK_INPUT_PRICE_PER_1M", "0.14"))
    output_price = float(os.getenv("BENCHMARK_OUTPUT_PRICE_PER_1M", "0.28"))
    cached_price = float(os.getenv("BENCHMARK_CACHED_PRICE_PER_1M", "0.014"))

    results: list[dict[str, Any]] = []
    latencies: list[float] = []
    total_input = 0
    total_output = 0
    total_cached = 0
    total_cost = 0.0
    success_count = 0
    tool_count = 0
    tool_total = 0
    arg_scores: list[float] = []
    run_count = 0

    for run_index in range(runs):
        for task in tasks:
            run_count += 1
            started = time.perf_counter()
            usage: dict[str, Any] = {}
            try:
                with get_usage_metadata_callback() as cb:
                    response, nodes, final_state, error, via_command = _execute_task(task["question"])
                usage = cb.usage_metadata or {}
            except Exception as exc:  # noqa: BLE001
                response, nodes, final_state, error, via_command = None, [], {}, f"{type(exc).__name__}: {exc}", False
                usage = {}
            latency = time.perf_counter() - started

            task_success = _task_success(task, response, final_state, error)
            expected_tool = INTENT_TO_TOOL.get(task.get("intent"))
            if via_command:
                tool_ok = True
            elif expected_tool and expected_tool in nodes:
                tool_ok = True
            elif task.get("should_escalate") and "escalate" in nodes:
                tool_ok = True
            else:
                tool_ok = expected_tool is None
            arg_score = _argument_accuracy(task, response, final_state)

            input_tokens, output_tokens, cached_tokens = _sum_usage(usage)
            cost = (
                (input_tokens - cached_tokens) * input_price / 1_000_000
                + cached_tokens * cached_price / 1_000_000
                + output_tokens * output_price / 1_000_000
            )

            latencies.append(latency)
            total_input += input_tokens
            total_output += output_tokens
            total_cached += cached_tokens
            total_cost += cost
            if task_success:
                success_count += 1
            tool_total += 1
            if tool_ok:
                tool_count += 1
            if arg_score is not None:
                arg_scores.append(arg_score)

            results.append(
                {
                    "id": task["id"],
                    "run": run_index + 1,
                    "question": task["question"],
                    "intent": task.get("intent"),
                    "via_command": via_command,
            "actual_intent": (final_state or {}).get("intent"),
                    "nodes": nodes,
                    "expected_tool": expected_tool,
                    "tool_ok": tool_ok,
                    "task_success": task_success,
                    "argument_accuracy": arg_score,
                    "latency_seconds": round(latency, 3),
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "cached_tokens": cached_tokens,
                    "cost_usd": round(cost, 6),
                    "error": error,
                    "response": getattr(response, "text", None) if response is not None else None,
                    "escalated": getattr(response, "escalated", None) if response is not None else None,
                    "should_escalate": task.get("should_escalate", False),
                }
            )
            print(
                f"[{task['id']} run {run_index + 1}] "
                f"success={task_success} tool_ok={tool_ok} "
                f"latency={latency:.2f}s tokens={input_tokens}+{output_tokens}"
            )

    summary = {
        "tasks": len(tasks),
        "runs": runs,
        "total_runs": run_count,
        "task_success_count": success_count,
        "task_success_rate": round(success_count / run_count, 4) if run_count else 0.0,
        "tool_calling_count": tool_count,
        "tool_calling_rate": round(tool_count / tool_total, 4) if tool_total else 0.0,
        "argument_accuracy": round(sum(arg_scores) / len(arg_scores), 4) if arg_scores else None,
        "latency_p50_seconds": _percentile(latencies, 50),
        "latency_p95_seconds": _percentile(latencies, 95),
        "avg_latency_seconds": round(sum(latencies) / len(latencies), 3) if latencies else None,
        "input_tokens": total_input,
        "output_tokens": total_output,
        "cached_tokens": total_cached,
        "total_tokens": total_input + total_output,
        "total_cost_usd": round(total_cost, 6),
        "cost_per_successful_task_usd": round(total_cost / success_count, 6) if success_count else None,
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"benchmark_{timestamp}.json"
    csv_path = output_dir / f"benchmark_{timestamp}.csv"
    payload = {"created_at": timestamp, "summary": summary, "results": results}
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    columns = [
        "id", "run", "question", "intent", "actual_intent", "nodes",
        "expected_tool", "tool_ok", "task_success", "argument_accuracy",
        "latency_seconds", "input_tokens", "output_tokens", "cached_tokens",
        "cost_usd", "error", "escalated", "should_escalate",
    ]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(results)

    print("\n=== BENCHMARK RESULTS ===")
    print(f"Tasks: {summary['tasks']}, runs: {summary['runs']}, total runs: {summary['total_runs']}")
    print(f"Task success: {summary['task_success_rate']:.1%} ({summary['task_success_count']}/{summary['total_runs']})")
    print(f"Tool calling: {summary['tool_calling_rate']:.1%} ({summary['tool_calling_count']}/{tool_total})")
    if summary["argument_accuracy"] is not None:
        print(f"Argument accuracy: {summary['argument_accuracy']:.1%}")
    p50 = summary["latency_p50_seconds"]
    p95 = summary["latency_p95_seconds"]
    print(f"Latency p50: {('N/A' if p50 is None else f'{p50:.2f}s')}, p95: {('N/A' if p95 is None else f'{p95:.2f}s')}")
    print(f"Tokens: input={total_input}, output={total_output}, cached={total_cached}")
    print(f"Total cost: ${total_cost:.4f}")
    if summary["cost_per_successful_task_usd"] is not None:
        print(f"Cost per successful task: ${summary['cost_per_successful_task_usd']:.4f}")
    print(f"JSON: {json_path}")
    print(f"CSV: {csv_path}")

    return {"summary": summary, "results": results, "json_path": json_path, "csv_path": csv_path}


_admin_usage: dict[str, int] = {"input": 0, "output": 0, "cached": 0}


def _install_admin_usage_proxy() -> None:
    """Оборачивает клиента LLM, чтобы считать токены в complete_json."""
    original = event_parser.create_opencode_model

    class _Completions:
        def __init__(self, client):
            self._client = client

        def create(self, **kwargs):
            result = self._client.chat.completions.create(**kwargs)
            usage = getattr(result, "usage", None)
            if usage is not None:
                _admin_usage["input"] += int(getattr(usage, "prompt_tokens", 0) or 0)
                _admin_usage["output"] += int(getattr(usage, "completion_tokens", 0) or 0)
                details = getattr(usage, "prompt_tokens_details", None)
                cached = getattr(usage, "prompt_cache_hit_tokens", 0) or (
                    getattr(details, "cached_tokens", 0) if details else 0
                )
                _admin_usage["cached"] += int(cached or 0)
            return result

    class _Client:
        def __init__(self, inner):
            self._inner = inner

        def with_options(self, **kwargs):
            client = self._inner.with_options(**kwargs)
            return SimpleNamespace(
                chat=SimpleNamespace(completions=_Completions(client))
            )

    def factory():
        model = original()
        return SimpleNamespace(
            model_name=model.model_name,
            root_client=_Client(model.root_client),
        )

    event_parser.create_opencode_model = factory


def _execute_admin_task(task: dict[str, Any]) -> tuple[Any, str | None]:
    _admin_usage.update(input=0, output=0, cached=0)
    kind = task["kind"]
    payload = task.get("input")
    try:
        if kind == "event_parser":
            result = event_parser.process_event(payload, "benchmark_dispatcher")
        elif kind == "proposal_extract":
            result = proposal_parser.extract(payload)
        elif kind == "proposal_fields":
            result = proposal_parser.fields(payload)
        elif kind == "review":
            active = [
                SimpleNamespace(
                    id=item["id"],
                    transport=item["transport"],
                    route=item["route"],
                    reason=item["reason"],
                    start_time=datetime.fromisoformat(item["start_time"]),
                )
                for item in task.get("active", [])
            ]
            routes = [tuple(item) for item in task.get("routes", [])]
            result = intelligence.review(payload or {}, routes, active)
        elif kind == "summarize":
            result = intelligence.summarize(date.fromisoformat(task["day"]), task["stats"])
        else:
            return None, f"ValueError: неизвестный тип задачи {kind}"
    except Exception as exc:  # noqa: BLE001
        return None, type(exc).__name__
    return result, None


def _admin_field(result: Any, key: str) -> Any:
    if isinstance(result, str) and key == "report":
        return result
    if isinstance(result, dict):
        return result.get(key)
    if hasattr(result, "model_dump"):
        return result.model_dump().get(key)
    if hasattr(result, key):
        return getattr(result, key)
    return None


def _normalize_admin_value(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        items = []
        for item in value:
            if isinstance(item, dict):
                items.append((item.get("transport"), item.get("route")))
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                items.append((item[0], item[1]))
            else:
                items.append(item)
        try:
            return sorted(items, key=lambda entry: str(entry))
        except TypeError:
            return items
    if isinstance(value, datetime):
        return value.strftime("%H:%M")
    if isinstance(value, str):
        return " ".join(value.split()).casefold()
    return value


def _admin_blob(result: Any) -> str:
    if isinstance(result, str):
        return result.casefold()
    if hasattr(result, "model_dump"):
        data = result.model_dump(mode="json")
        return json.dumps(data, ensure_ascii=False, default=str).casefold()
    if hasattr(result, "__dict__"):
        return json.dumps(result.__dict__, ensure_ascii=False, default=str).casefold()
    return str(result).casefold()


def _admin_check(task: dict[str, Any], result: Any, error: str | None) -> tuple[bool, float]:
    expected_raises = task.get("expect_raises")
    if expected_raises:
        ok = error == expected_raises
        return ok, 1.0 if ok else 0.0
    if error is not None or result is None:
        return False, 0.0

    expected = task.get("expected") or {}
    facts = task.get("expected_facts") or []
    min_len = task.get("min_len") or {}
    checks = 0
    matches = 0

    for key, value in expected.items():
        checks += 1
        if key == "route_in_routes":
            routes = _normalize_admin_value(_admin_field(result, "routes"))
            if tuple(value) in routes:
                matches += 1
        elif key == "duration_between":
            start = _admin_field(result, "start_time")
            end = _admin_field(result, "expected_end_time")
            if isinstance(start, datetime) and isinstance(end, datetime):
                if int((end - start).total_seconds() // 60) == int(value):
                    matches += 1
        elif _normalize_admin_value(_admin_field(result, key)) == _normalize_admin_value(value):
            matches += 1

    for key, value in min_len.items():
        checks += 1
        if len(str(_admin_field(result, key) or "")) >= int(value):
            matches += 1

    blob = _admin_blob(result)
    for fact in facts:
        checks += 1
        if str(fact).casefold() in blob:
            matches += 1

    accuracy = matches / checks if checks else 1.0
    return matches == checks, accuracy


def run_admin_benchmark(
    limit: int | None = None,
    runs: int = 1,
    output_dir: Path = EVAL_DIR,
    ids: list[str] | None = None,
) -> dict[str, Any]:
    tasks = _filter_tasks(
        json.loads(ADMIN_GOLDEN_SET_PATH.read_text(encoding="utf-8")), limit, ids
    )
    if runs < 1:
        raise ValueError("--runs должен быть не меньше 1.")

    input_price = float(os.getenv("BENCHMARK_INPUT_PRICE_PER_1M", "0.14"))
    output_price = float(os.getenv("BENCHMARK_OUTPUT_PRICE_PER_1M", "0.28"))
    cached_price = float(os.getenv("BENCHMARK_CACHED_PRICE_PER_1M", "0.014"))

    _install_admin_usage_proxy()

    results: list[dict[str, Any]] = []
    latencies: list[float] = []
    total_input = 0
    total_output = 0
    total_cached = 0
    total_cost = 0.0
    success_count = 0
    field_scores: list[float] = []
    run_count = 0

    for run_index in range(runs):
        for task in tasks:
            run_count += 1
            started = time.perf_counter()
            result, error = _execute_admin_task(task)
            latency = time.perf_counter() - started
            input_tokens = _admin_usage["input"]
            output_tokens = _admin_usage["output"]
            cached_tokens = _admin_usage["cached"]
            cost = (
                (input_tokens - cached_tokens) * input_price / 1_000_000
                + cached_tokens * cached_price / 1_000_000
                + output_tokens * output_price / 1_000_000
            )
            task_success, field_accuracy = _admin_check(task, result, error)

            latencies.append(latency)
            total_input += input_tokens
            total_output += output_tokens
            total_cached += cached_tokens
            total_cost += cost
            if task_success:
                success_count += 1
            field_scores.append(field_accuracy)

            results.append(
                {
                    "id": task["id"],
                    "run": run_index + 1,
                    "kind": task["kind"],
                    "input": task.get("input"),
                    "task_success": task_success,
                    "field_accuracy": round(field_accuracy, 4),
                    "latency_seconds": round(latency, 3),
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "cached_tokens": cached_tokens,
                    "cost_usd": round(cost, 6),
                    "error": error,
                    "output": result if isinstance(result, dict) else (
                        _admin_blob(result) if result is not None else None
                    ),
                }
            )
            print(
                f"[admin {task['id']} run {run_index + 1}] "
                f"success={task_success} fields={field_accuracy:.2f} "
                f"latency={latency:.2f}s tokens={input_tokens}+{output_tokens}"
            )

    summary = {
        "tasks": len(tasks),
        "runs": runs,
        "total_runs": run_count,
        "task_success_count": success_count,
        "task_success_rate": round(success_count / run_count, 4) if run_count else 0.0,
        "field_accuracy": round(sum(field_scores) / len(field_scores), 4) if field_scores else None,
        "latency_p50_seconds": _percentile(latencies, 50),
        "latency_p95_seconds": _percentile(latencies, 95),
        "avg_latency_seconds": round(sum(latencies) / len(latencies), 3) if latencies else None,
        "input_tokens": total_input,
        "output_tokens": total_output,
        "cached_tokens": total_cached,
        "total_tokens": total_input + total_output,
        "total_cost_usd": round(total_cost, 6),
        "cost_per_successful_task_usd": round(total_cost / success_count, 6) if success_count else None,
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"benchmark_admin_{timestamp}.json"
    csv_path = output_dir / f"benchmark_admin_{timestamp}.csv"
    payload = {"created_at": timestamp, "suite": "admin", "summary": summary, "results": results}
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    columns = [
        "id", "run", "kind", "input", "task_success", "field_accuracy",
        "latency_seconds", "input_tokens", "output_tokens", "cached_tokens",
        "cost_usd", "error",
    ]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(results)

    print("\n=== ADMIN BENCHMARK RESULTS ===")
    print(f"Tasks: {summary['tasks']}, runs: {summary['runs']}, total runs: {summary['total_runs']}")
    print(f"Task success: {summary['task_success_rate']:.1%} ({summary['task_success_count']}/{summary['total_runs']})")
    if summary["field_accuracy"] is not None:
        print(f"Field accuracy: {summary['field_accuracy']:.1%}")
    p50 = summary["latency_p50_seconds"]
    p95 = summary["latency_p95_seconds"]
    print(f"Latency p50: {('N/A' if p50 is None else f'{p50:.2f}s')}, p95: {('N/A' if p95 is None else f'{p95:.2f}s')}")
    print(f"Tokens: input={total_input}, output={total_output}, cached={total_cached}")
    print(f"Total cost: ${total_cost:.4f}")
    if summary["cost_per_successful_task_usd"] is not None:
        print(f"Cost per successful task: ${summary['cost_per_successful_task_usd']:.4f}")
    print(f"JSON: {json_path}")
    print(f"CSV: {csv_path}")

    return {"summary": summary, "results": results, "json_path": json_path, "csv_path": csv_path}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("bot", "admin", "all"), default="all",
                        help="Какой набор считать: bot, admin или оба")
    parser.add_argument("--limit", type=int, help="Оценить только первые N задач")
    parser.add_argument("--ids", help="Список id задач через запятую")
    parser.add_argument("--runs", type=int, default=1, help="Число прогонов каждой задачи")
    args = parser.parse_args(argv)
    ids = [item.strip() for item in args.ids.split(",") if item.strip()] if args.ids else None
    if args.suite in ("bot", "all"):
        run_benchmark(limit=args.limit, runs=args.runs, ids=ids)
    if args.suite in ("admin", "all"):
        run_admin_benchmark(limit=args.limit, runs=args.runs, ids=ids)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
