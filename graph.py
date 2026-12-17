"""Явный LangGraph-граф обработки обращений пассажиров."""

import re
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langgraph.graph import END, StateGraph
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field

from agent_logger import logger
from db import create_ticket, get_schedule
from settings import create_opencode_model
from tools import (
    find_routes_serving_stop,
    get_active_incidents,
    get_all_active_incidents,
    list_schedule_routes,
    search_incidents,
)
Intent = Literal["incident", "schedule", "faq", "off_topic"]

SYSTEM_PROMPT = """Ты — диспетчер транспортной системы.
Отвечай только на основе данных из инструментов.
Не выдумывай маршруты и причины. Не давай советов вне транспортной темы.
Будь краток и вежлив.

Правила выбора источника:
1. Для конкретного маршрута используй оперативный реестр активных инцидентов.
2. Для общих причин задержек и FAQ используй базу знаний.
3. Реестр активных инцидентов — официальный источник истины о текущем статусе.
4. База знаний содержит FAQ и общие причины задержек. Для расписания используй только остановки и время из расписания маршрута.
5. Отвечай по фактам из tool_result. Не выдумывай сведения.
6. Не утверждай, что создаёшь обращение оператору: приложение делает это только
    при явной просьбе пользователя или явном недовольстве.
7. Если данных нет, честно сообщи об этом с учётом вопроса.
8. Верни только ответ на основе tool_result, не добавляй неподтверждённые сведения.
9. Ответ верни только JSON-объектом с одним строковым полем `answer`.

Неправильно: «...можно уточнить у оператора — могу организовать эскалацию»,
если пользователь не недоволен.
Правильно: «Трамвай 5 стоит на проспекте Ленина из-за ДТП. Данные оперативного
реестра.»
"""

_EMPTY_INCIDENT_MARKERS = (
    "активных задержек нет",
    "нет активных задержек",
    "нет информации",
    "ничего не найдено",
)
_ROUTE_MAP_PATTERN = re.compile(r"\b(?:карт\w*|схем\w*)\b", re.IGNORECASE)


class AgentState(TypedDict):
    """Состояние обращения, передаваемое между узлами графа."""

    messages: Annotated[list, add_messages]
    user_id: str
    platform: str
    intent: Intent
    route: int | None
    transport: str | None
    destination: str | None
    tool_result: str | None
    response: str | None
    escalated: bool
    ticket_id: int | None
    confidence: float
    wants_operator: bool
    dissatisfied: bool
    classification_error: bool


class IntentClassification(BaseModel):
    """Структурированный результат классификации обращения."""

    intent: Intent = Field(description="Тип обращения пассажира")
    route: int | None = Field(default=None, description="Номер маршрута, если указан")
    transport: Literal["bus", "tram", "trolleybus"] | None = Field(
        default=None, description="Вид транспорта, если указан"
    )
    destination: str | None = Field(
        default=None,
        description="Явно названная остановка или место назначения, иначе null",
    )
    confidence: float = Field(ge=0, le=1, description="Уверенность от 0 до 1")
    wants_operator: bool = Field(
        description="Пользователь явно просит связать его с оператором"
    )
    dissatisfied: bool = Field(
        description="Пользователь явно выражает недовольство текущим сервисом или ответом"
    )


class FormulateResult(BaseModel):
    """Структурированный ответ и решение о необходимости эскалации."""

    answer: str = Field(description="Краткий ответ на основе фактов из инструмента")


def _last_user_text(state: AgentState) -> str:
    """Возвращает текст последнего пользовательского сообщения."""
    for message in reversed(state["messages"]):
        if isinstance(message, tuple):
            role, content = message
            if role in ("user", "human"):
                return str(content)
        elif isinstance(message, HumanMessage):
            return str(message.content)
        elif isinstance(message, BaseMessage) and message.type == "human":
            return str(message.content)
    return ""


def classify_intent(state: AgentState) -> dict:
    """Классифицирует обращение пассажира структурированным ответом LLM."""
    text = _last_user_text(state)
    try:
        instructions = (
            "Классифицируй сообщение пассажира. Возможны опечатки, ошибки "
            "распознавания речи и сленг. Верни intent из incident (текущая "
            "ситуация или задержка), schedule (расписание, прибытие или поездка), "
            "faq (общий вопрос о транспорте) или off_topic. Извлеки только явно "
            "указанные route, transport и destination; неизвестные значения "
            "верни как null. destination — название остановки или места назначения, "
            "нормализованное к форме, близкой к названию в расписании. wants_operator=True "
            "только при явной просьбе связать с оператором. dissatisfied=True только "
            "при явном недовольстве услугой или ответом. Нейтральный вопрос о том, "
            "как подать жалобу, сам по себе не является недовольством и не требует "
            "оператора. confidence от 0 до 1. Запрос «расписание каких маршрутов "
            "доступно?» — это schedule. Вопрос «на каком транспорте можно доехать "
            "до стадиона?» тоже schedule. Для «на чём добраться на Пушкина?» "
            "верни destination «Пушкина», route=null, transport=null. Не принимай "
            "вопросительные слова «на чём» или «на каком» за destination и не "
            "угадывай остановку."
        )
        human_message = HumanMessage(content=text)
        try:
            classifier = create_opencode_model().with_structured_output(
                IntentClassification,
                method="json_mode",
            )
            result: IntentClassification = classifier.invoke(
                [
                    SystemMessage(
                        content=(
                            f"{instructions} Верни только JSON-объект с полями "
                            "intent, route, transport, destination, confidence, "
                            "wants_operator и dissatisfied."
                        )
                    ),
                    human_message,
                ]
            )
        except OutputParserException:
            logger.warning("GRAPH_CLASSIFY_PARSE_RETRY | method=function_calling")
            classifier = create_opencode_model().with_structured_output(
                IntentClassification,
                method="function_calling",
            )
            result = classifier.invoke(
                [
                    SystemMessage(
                        content=(
                            f"{instructions} Заполни поля structured output через "
                            "function calling, не возвращай свободный текст."
                        )
                    ),
                    human_message,
                ]
            )
    except Exception as error:
        logger.warning("GRAPH_CLASSIFY_ERROR | %s", type(error).__name__)
        return {
            "intent": "off_topic",
            "route": None,
            "transport": None,
            "destination": None,
            "confidence": 0.0,
            "wants_operator": False,
            "dissatisfied": False,
            "classification_error": True,
            "response": "Извините, не удалось обработать запрос. Попробуйте ещё раз позже.",
        }

    logger.info(
        "GRAPH_CLASSIFY | intent=%s | route=%s | transport=%s | confidence=%.2f | wants_operator=%s | dissatisfied=%s",
        result.intent,
        result.route,
        result.transport,
        result.confidence,
        result.wants_operator,
        result.dissatisfied,
    )
    return {
        "intent": result.intent,
        "route": result.route,
        "transport": result.transport,
        "destination": result.destination,
        "confidence": result.confidence,
        "wants_operator": result.wants_operator,
        "dissatisfied": result.dissatisfied,
        "classification_error": False,
    }


def route_by_intent(state: AgentState) -> str:
    """Выбирает начальный обработчик по классифицированному намерению."""
    if state.get("classification_error", False):
        return "classification_error"
    if state.get("wants_operator", False) or state.get("dissatisfied", False):
        return "escalate"
    return state["intent"]


def classification_error(state: AgentState) -> dict:
    """Возвращает вежливый ответ при недоступности классификатора."""
    return {"escalated": False, "ticket_id": None}


def _invoke_tool(tool: Any, **kwargs: object) -> str:
    """Вызывает LangChain-инструмент с аргументами и нормализует его ответ."""
    result = tool.invoke(kwargs)
    if result is None or result == []:
        return ""
    return str(result)


def handle_incident(state: AgentState) -> dict:
    """Получает актуальные инциденты из реестра."""
    route = state["route"]
    transport = state["transport"]
    if route is not None and transport is not None:
        result = _invoke_tool(
            get_active_incidents, route=route, transport=transport
        )
    else:
        result = _invoke_tool(get_all_active_incidents)
    logger.info("GRAPH_INCIDENT | %s", result[:1000])
    return {"tool_result": result}


def route_after_incident(state: AgentState) -> Literal["faq", "formulate"]:
    """Переключает пустой ответ реестра на поиск общих сведений."""
    result = (state["tool_result"] or "").lower()
    if not result.strip() or any(
        marker in result for marker in _EMPTY_INCIDENT_MARKERS
    ):
        return "faq"
    return "formulate"


def handle_faq(state: AgentState) -> dict:
    """Ищет общий ответ в базе знаний Qdrant."""
    query = _last_user_text(state)
    result = _invoke_tool(search_incidents, query=query)
    if state["intent"] == "incident" and state["tool_result"]:
        result = f"Оперативный реестр: {state['tool_result']}\nСправочно: {result}"
    logger.info("GRAPH_FAQ | %s", result[:1000])
    return {"tool_result": result}


def handle_schedule(state: AgentState) -> dict:
    """Запрашивает расписание, если маршрут и вид транспорта известны."""
    route = state["route"]
    transport = state["transport"]
    text = _last_user_text(state)
    destination = state.get("destination")
    if destination:
        result = _invoke_tool(
            find_routes_serving_stop,
            stop_name=destination,
        )
        logger.info(
            "GRAPH_STOP_ROUTES | stop=%s | %s",
            destination,
            result,
        )
        return {"tool_result": result, "response": result}
    if route is None and re.search(r"\b(?:каких|какие|доступн\w*|список)\b", text, re.I):
        result = _invoke_tool(list_schedule_routes, transport=transport)
        logger.info("GRAPH_SCHEDULE_ROUTES | transport=%s | %s", transport, result)
        return {"tool_result": result, "response": result}
    if route is None:
        if transport is None:
            result = "Укажите номер маршрута и вид транспорта для проверки расписания."
            return {
                "tool_result": result,
                "response": result,
            }
        transport_label = {
            "bus": "автобуса",
            "tram": "трамвая",
            "trolleybus": "троллейбуса",
        }[transport]
        result = (
            f"Распознал {transport_label}, но не номер маршрута. "
            f"Укажите номер {transport_label}, чтобы проверить расписание."
        )
        return {"tool_result": result, "response": result}
    if transport is None:
        result = (
            f"Укажите вид транспорта для маршрута №{route}, "
            "чтобы проверить расписание."
        )
        return {"tool_result": result, "response": result}

    schedule = get_schedule(route, transport)
    is_map_request = bool(_ROUTE_MAP_PATTERN.search(text))
    if schedule:
        schedule_text = "\n".join(
            f"{stop['stop']} — {stop['time']}" for stop in schedule
        )
        result = (
            "Географической карты маршрута в базе нет. Доступно только расписание "
            f"остановок и времени маршрута {transport} №{route}:\n{schedule_text}"
            if is_map_request
            else schedule_text
        )
    elif is_map_request:
        result = (
            f"Географической карты маршрута {transport} №{route} нет, "
            "и расписание этого маршрута не загружено."
        )
    else:
        result = "Расписание временно недоступно."
    logger.info("GRAPH_SCHEDULE | route=%s | transport=%s | %s", route, transport, result)
    response = result
    if schedule and not is_map_request:
        transport_label = {
            "bus": "автобуса",
            "tram": "трамвая",
            "trolleybus": "троллейбуса",
        }[transport]
        response = f"Расписание {transport_label} №{route}:\n{result}"
    return {"tool_result": result, "response": response}


def handle_off_topic(state: AgentState) -> dict:
    """Отвечает вне LLM на обращение не о транспорте."""
    return {
        "response": (
            "Я помогаю только с вопросами о транспорте: задержки, расписание, "
            "причины. По другим вопросам обратитесь в поддержку."
        ),
        "escalated": False,
    }


def formulate_answer(state: AgentState) -> dict:
    """Формулирует ответ на основе пользовательской истории и результата инструмента."""
    tool_result = state["tool_result"] or ""
    system_message = SystemMessage(
        content=f"{SYSTEM_PROMPT}\nРезультат инструмента:\n{tool_result}"
    )
    result: FormulateResult = create_opencode_model().with_structured_output(
        FormulateResult, method="json_mode"
    ).invoke(
        [system_message, *state["messages"]]
    )
    answer = result.answer
    logger.info("GRAPH_FORMULATE | %s", answer[:1000])
    return {"response": answer, "escalated": False}


def route_after_formulate(state: AgentState) -> Literal["escalate", "end"]:
    """Определяет, требуется ли передать обращение оператору."""
    return "escalate" if state.get("wants_operator") or state.get("dissatisfied") else "end"


def escalate(state: AgentState) -> dict:
    """Создаёт тикет и сообщает пассажиру о передаче обращения."""
    ticket_id = create_ticket(
        state["user_id"], state["platform"], _last_user_text(state)
    )
    logger.info("GRAPH_ESCALATE | ticket_id=%s", ticket_id)
    return {
        "ticket_id": ticket_id,
        "escalated": True,
        "response": "Передаю оператору, он свяжется с вами.",
    }


def build_graph():
    """Собирает и компилирует граф обработки обращений."""
    builder = StateGraph(AgentState)
    builder.add_node("classify", classify_intent)
    builder.add_node("incident", handle_incident)
    builder.add_node("faq", handle_faq)
    builder.add_node("schedule", handle_schedule)
    builder.add_node("off_topic", handle_off_topic)
    builder.add_node("formulate", formulate_answer)
    builder.add_node("classification_error", classification_error)
    builder.add_node("escalate", escalate)

    builder.set_entry_point("classify")
    builder.add_conditional_edges(
        "classify",
        route_by_intent,
        {
            "incident": "incident",
            "faq": "faq",
            "schedule": "schedule",
            "off_topic": "off_topic",
            "escalate": "escalate",
            "classification_error": "classification_error",
        },
    )
    builder.add_conditional_edges(
        "incident",
        route_after_incident,
        {"faq": "faq", "formulate": "formulate"},
    )
    builder.add_edge("faq", "formulate")
    builder.add_edge("schedule", END)
    builder.add_conditional_edges(
        "off_topic",
        lambda state: "off_topic",
        {"off_topic": END},
    )
    builder.add_conditional_edges(
        "formulate",
        route_after_formulate,
        {"escalate": "escalate", "end": END},
    )
    builder.add_edge("escalate", END)
    builder.add_edge("classification_error", END)
    return builder.compile()


graph = build_graph()


if __name__ == "__main__":
    print(graph.get_graph().draw_mermaid())
