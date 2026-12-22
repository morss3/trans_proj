"""Обрат совместимости для вызова транспортного агента."""

from typing import Any

from langchain_core.messages import AIMessage, BaseMessage

from agent_logger import logger
from graph import SYSTEM_PROMPT, graph
from tools import (
    get_active_incidents,
    get_all_active_incidents,
    search_incidents,
)

tools = [search_incidents, get_active_incidents, get_all_active_incidents]


class _AgentAdapter:
    """Сохраняет прежний интерфейс `.invoke()` для потребителей агента."""

    def __init__(self, compiled_graph: Any) -> None:
        self._graph = compiled_graph

    def invoke(
        self, inputs: dict[str, Any], config: dict[str, Any] | None = None
    ) -> dict[str, list[AIMessage]]:
        """Вызывает граф и возвращает ответ в формате LangChain messages."""
        messages = inputs["messages"]
        last_message = messages[-1]
        if isinstance(last_message, tuple):
            user_text = str(last_message[1])
        elif isinstance(last_message, BaseMessage):
            user_text = str(last_message.content)
        else:
            user_text = str(last_message)

        state = self._graph.invoke(
            {
                "messages": [("user", user_text)],
                "user_id": inputs.get("user_id", "unknown"),
                "platform": inputs.get("platform", "telegram"),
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
            },
            config=config,
        )
        return {"messages": [AIMessage(content=state["response"] or "")]}


agent = _AgentAdapter(graph)


if __name__ == "__main__":
    query = "Где пятый трамвай?"
    logger.info("USER_QUERY | %s", query)
    print(f"Вопрос: {query}")
    result = agent.invoke({"messages": [("user", query)]})
    answer = result["messages"][-1].content
    logger.info("FINAL_ANSWER | %s", answer)
    print("Ответ агента:", answer)
