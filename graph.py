"""Явный LangGraph-граф обработки обращений пассажиров."""

import re
from typing import Annotated, Any, Literal, TypedDict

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
from transport_utils import normalize_transport

Intent = Literal["incident", "schedule", "faq", "off_topic", "escalate"]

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
6. Не предлагай эскалацию и не упоминай оператора, если пользователь явно не
   просит оператора или явно не выражает недовольство.
7. Если данных нет, честно сообщи об этом с учётом вопроса: нет активных задержек или расписание недоступно.
   Не предлагай оператора.
8. Эскалация определяется приложением только по явной просьбе пользователя
   связаться с оператором или явному недовольству. Не считай отсутствие данных,
   нетранспортную тему или низкую уверенность основанием для эскалации.
9. Не считай упоминание оператора в собственном ответе причиной эскалации.
10. Верни только JSON-объект с полями answer (строка), needs_escalation (boolean)
    и reasoning (строка). Не возвращай JSON Schema.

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
_ROUTE_PATTERN = re.compile(r"\b(\d{1,3})\b")
_ROUTE_MAP_PATTERN = re.compile(r"\b(?:карт\w*|схем\w*)\b", re.IGNORECASE)
_SCHEDULE_AVAILABILITY_PATTERN = re.compile(
    r"\b(?:каких|какие|доступн\w*|список)\b", re.IGNORECASE
)
_STOP_DESTINATION_PATTERN = re.compile(
    r"\bостановк\w*\s+(?:«([^»]+)»|\"([^\"]+)\"|([^?!.;,]+))",
    re.IGNORECASE,
)
_OPERATOR_REQUEST_MARKERS = (
    "поговорить с оператор",
    "поговорить с человеком",
    "пообщаться с оператор",
    "пообщаться с человеком",
    "связаться с оператор",
    "связаться с человеком",
    "дай поговорить с",
    "дайте поговорить с",
    "хочу поговорить с оператор",
    "хочу поговорить с человеком",
    "хочу поговорить с живым человеком",
    "хочу оператора",
    "соедините с оператор",
    "соедините меня с оператор",
    "соедини с оператор",
    "переведи на оператор",
    "переведите на оператор",
    "переведите меня на оператор",
    "переключите на оператор",
    "переключите меня на оператор",
    "переключи на оператор",
    "позовите оператор",
    "позовите человека",
    "вызовите оператор",
)


class AgentState(TypedDict):
    """Состояние обращения, передаваемое между узлами графа."""

    messages: Annotated[list, add_messages]
    user_id: str
    platform: str
    intent: Intent
    route: int | None
    transport: str | None
    tool_result: str | None
    response: str | None
    escalated: bool
    ticket_id: int | None
    confidence: float
    user_dissatisfied: bool


class IntentClassification(BaseModel):
    """Структурированный результат классификации обращения."""

    intent: Intent = Field(description="Тип пользовательского обращения")
    route: int | None = Field(default=None, description="Номер маршрута, если указан")
    transport: Literal["bus", "tram", "trolleybus"] | None = Field(
        default=None, description="Вид транспорта, если указан"
    )
    confidence: float = Field(description="Уверенность классификации от 0 до 1")


class FormulateResult(BaseModel):
    """Структурированный ответ и решение о необходимости эскалации."""

    answer: str = Field(
        description=(
            "Ответ пользователю. НЕ упоминай оператора и эскалацию, "
            "если пользователь не недоволен."
        )
    )
    needs_escalation: bool = Field(
        description=(
            "True ТОЛЬКО если пользователь явно недоволен, угрожает жалобой "
            "или вопрос вне компетенции бота."
        )
    )
    reasoning: str = Field(description="Кратко: почему needs_escalation=True/False")


_DISSATISFACTION_MARKERS = (
    "врёте",
    "врет",
    "обманыва",
    "надоел",
    "надоели",
    "неверную информацию",
    "неверная информация",
    "неправильную информацию",
    "неправильная информация",
    "недоволен",
    "недовольна",
    "недовольны",
    "не устраивает",
    "разочарован",
    "разочарована",
    "ужасный сервис",
    "плохой сервис",
    "пожалуюсь",
    "беспредел",
    "позор",
    "идиот",
    "дурак",
    "где оператор",
    "позовите оператора",
    "передайте оператору",
)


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


def _is_user_dissatisfied(text: str) -> bool:
    """Определяет явное недовольство по тексту обращения пользователя."""
    lowered = text.casefold()
    return any(marker in lowered for marker in _DISSATISFACTION_MARKERS)


def _extract_route_and_transport(text: str) -> tuple[int | None, str | None]:
    """Извлекает номер маршрута и вид транспорта из текста."""
    route_match = _ROUTE_PATTERN.search(text)
    route = int(route_match.group(1)) if route_match else None
    transport = normalize_transport(text)
    return route, transport


def _extract_stop_destination(text: str) -> str | None:
    """Извлекает название остановки из вопроса о поездке к ней."""
    match = _STOP_DESTINATION_PATTERN.search(text)
    if not match:
        return None
    stop_name = next((value for value in match.groups() if value), "").strip()
    stop_name = re.sub(r"\s+пожалуйста$", "", stop_name, flags=re.IGNORECASE)
    return stop_name.strip(' \t\n«»"“”!?.,') or None


def classify_intent(state: AgentState) -> dict:
    """Классифицирует обращение быстрыми правилами и LLM fallback."""
    text = _last_user_text(state)
    lowered = text.lower()
    user_dissatisfied = _is_user_dissatisfied(text)
    route, transport = _extract_route_and_transport(text)
    stop_destination = _extract_stop_destination(text)

    schedule_keywords = ("расписан", "во сколько", "когда приедет", "график")
    incident_keywords = (
        "почему",
        "задержк",
        "стоит",
        "дтп",
        "сломал",
        "не едет",
        "ждать",
    )
    faq_keywords = (
        "как подпис",
        "что делать",
        "жалоб",
        "правила",
        "причин",
    )

    if any(marker in lowered for marker in _OPERATOR_REQUEST_MARKERS):
        intent: Intent = "escalate"
        confidence = 1.0
    elif user_dissatisfied:
        intent = "escalate"
        confidence = 1.0
    elif transport is not None:
        if any(keyword in lowered for keyword in incident_keywords) or (
            route is not None
            and re.search(r"\bгде\b", lowered)
        ) or re.search(r"\bгде\s+(?:щас|сейчас)\b", lowered):
            intent = "incident"
        elif (
            stop_destination
            or any(keyword in lowered for keyword in schedule_keywords)
            or (route is not None and _ROUTE_MAP_PATTERN.search(lowered))
            or re.search(
                r"\b(?:какой|какая|какие|едет|едут|доехать|доеду)\b",
                lowered,
            )
        ):
            intent = "schedule"
        elif any(keyword in lowered for keyword in faq_keywords) or re.search(
            r"\bкак\b", lowered
        ):
            intent = "faq"
        elif route is not None:
            intent = "schedule"
        else:
            intent = "faq"
        confidence = 1.0
    else:
        classifier = create_opencode_model().with_structured_output(
            IntentClassification
        )
        result: IntentClassification = classifier.invoke(
            [
                SystemMessage(
                    content=(
                        "Определи intent, route и transport для сообщения "
                        "пассажира. intent должен быть incident (активная "
                        "задержка), schedule (расписание/поездка), faq (общая "
                        "информация) или off_topic (не транспортная тема). "
                        "Помни, что пользователи используют сленг и опечатки. "
                        "Если не уверен в route или transport — верни None. "
                        "Не используй intent=escalate."
                    )
                ),
                HumanMessage(content=text),
            ]
        )
        intent = result.intent
        confidence = result.confidence
        route = route if route is not None else result.route
        transport = transport or result.transport
        if intent == "escalate":
            intent = "faq"
        elif intent == "off_topic" and confidence <= 0.8:
            intent = "faq"

    logger.info(
        "GRAPH_CLASSIFY | intent=%s | route=%s | transport=%s | confidence=%.2f",
        intent,
        route,
        transport,
        confidence,
    )
    return {
        "intent": intent,
        "route": route,
        "transport": transport,
        "confidence": confidence,
        "user_dissatisfied": user_dissatisfied,
    }


def route_by_intent(state: AgentState) -> str:
    """Выбирает начальный обработчик по классифицированному намерению."""
    return state["intent"]


def route_after_off_topic(state: AgentState) -> Literal["escalate", "off_topic"]:
    """Передаёт недовольного пользователя оператору даже вне транспортной темы."""
    return "escalate" if state.get("user_dissatisfied", False) else "off_topic"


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
    stop_destination = _extract_stop_destination(text)
    if stop_destination:
        result = _invoke_tool(
            find_routes_serving_stop,
            stop_name=stop_destination,
        )
        logger.info(
            "GRAPH_STOP_ROUTES | stop=%s | %s",
            stop_destination,
            result,
        )
        return {"tool_result": result}
    if route is None and _SCHEDULE_AVAILABILITY_PATTERN.search(text):
        result = _invoke_tool(list_schedule_routes, transport=transport)
        logger.info("GRAPH_SCHEDULE_ROUTES | transport=%s | %s", transport, result)
        return {"tool_result": result}
    if route is None:
        if transport is None:
            return {
                "tool_result": (
                    "Укажите номер маршрута и вид транспорта для проверки расписания."
                )
            }
        transport_label = {
            "bus": "автобуса",
            "tram": "трамвая",
            "trolleybus": "троллейбуса",
        }[transport]
        return {
            "tool_result": (
                f"Распознал {transport_label}, но не номер маршрута. "
                f"Укажите номер {transport_label}, чтобы проверить расписание."
            )
        }
    if transport is None:
        return {
            "tool_result": (
                f"Укажите вид транспорта для маршрута №{route}, "
                "чтобы проверить расписание."
            )
        }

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
    return {"tool_result": result}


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
    user_dissatisfied = state.get(
        "user_dissatisfied", _is_user_dissatisfied(_last_user_text(state))
    )
    system_message = SystemMessage(
        content=f"{SYSTEM_PROMPT}\nРезультат инструмента:\n{tool_result}"
    )
    result: FormulateResult = create_opencode_model().with_structured_output(
        FormulateResult, method="json_mode"
    ).invoke(
        [system_message, *state["messages"]]
    )
    answer = result.answer
    escalated = user_dissatisfied
    logger.info("GRAPH_FORMULATE | escalated=%s | %s", escalated, answer[:1000])
    return {"response": answer, "escalated": escalated}


def route_after_formulate(state: AgentState) -> Literal["escalate", "end"]:
    """Определяет, требуется ли передать обращение оператору."""
    return "escalate" if state["escalated"] else "end"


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
        },
    )
    builder.add_conditional_edges(
        "incident",
        route_after_incident,
        {"faq": "faq", "formulate": "formulate"},
    )
    builder.add_edge("faq", "formulate")
    builder.add_edge("schedule", "formulate")
    builder.add_conditional_edges(
        "off_topic",
        route_after_off_topic,
        {"escalate": "escalate", "off_topic": END},
    )
    builder.add_conditional_edges(
        "formulate",
        route_after_formulate,
        {"escalate": "escalate", "end": END},
    )
    builder.add_edge("escalate", END)
    return builder.compile()


graph = build_graph()


if __name__ == "__main__":
    print(graph.get_graph().draw_mermaid())
