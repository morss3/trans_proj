from datetime import date, datetime
import sqlite3
from pathlib import Path
from uuid import uuid4, UUID

from fastapi import APIRouter, Request, UploadFile, Form
from fastapi.responses import RedirectResponse, JSONResponse, HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

import db
import incidents
import journeys
import report_clusters
from contract import Incident
from event_parser import ParserUnavailable, SuspiciousInput, check_input
from . import intelligence as ai
from . import segment_hints
from transport_utils import known_route, DirectoryError
from . import speech
from .schemas import IncidentForm, form_values

BASE = Path(__file__).parent
router = APIRouter(prefix="/admin", default_response_class=HTMLResponse)
templates = Jinja2Templates(directory=BASE / "templates")
DISPATCHER = "dispatcher_1"
TRANSPORT = incidents.LABELS
templates.env.globals["levels"] = ai.LEVELS
templates.env.globals["types"] = TRANSPORT


NOTICES = {"existing": "уже зарегистрирован", "partial": "сохранён. Не все уведомления доставлены",
           "created": "создан", "updated": "изменён", "resolved": "закрыт",
           "resolved_partial": "закрыт. Не все уведомления о восстановлении доставлены"}
DB_ERROR = "База инцидентов недоступна. Повторите попытку позже."


def success(path, action, incident_id):
    response = RedirectResponse(path, 303)
    response.set_cookie("incident_notice", f"{action}-{incident_id}", max_age=60,
                        path="/admin", httponly=True, samesite="lax")
    return response


def page(request, name, code=200, **context):
    action, _, number = request.cookies.get("incident_notice", "").partition("-")
    if action in NOTICES and number.isdecimal():
        context["notice"] = f"Инцидент №{number} {NOTICES[action]}."
    keys = ["group_created", "group_existing", "group_partial"]
    counts = [request.cookies.get(key, "") for key in keys]
    if all(n.isdecimal() for n in counts):
        context["notice"] = (f"Создано: {int(counts[0][:2]) + int(counts[2][:2])}. "
                             f"Уже зарегистрировано: {counts[1]}. С ошибками доставки: {counts[2]}.")
    response = templates.TemplateResponse(request=request, name=name + ".html",
                                          context=context, status_code=code)
    if "notice" in context:
        response.delete_cookie("incident_notice", path="/admin")
        for key in keys:
            response.delete_cookie(key, path="/admin")
    return response


async def database_error(request, exc):
    return page(request, "error", 503, error=DB_ERROR)


@router.get("/")
@router.get("/incidents")
def dashboard(request: Request, route: str = "", transport: str = "", status: str = ""):
    history = request.url.path.endswith("/incidents")
    if (route and (not route.isdecimal() or len(route) > 10 or int(route) < 1)
            or transport and transport not in TRANSPORT or status not in ("", "active", "resolved")):
        return page(request, "error", 422, error="Проверьте параметры фильтра.")
    rows = incidents.search(int(route) if route else None, transport or None,
                            (status or None) if history else "active")
    if not history:
        priority = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        rows.sort(key=lambda row: priority.get(row.severity, 4))
    return page(request, "dashboard", rows=rows, history=history, route=route,
                transport=transport, status=status, proposal_count=db.count_pending_proposals())


def _unique_pairs(*groups):
    """Объединяет списки пар остановок без повторов."""
    found, seen = [], set()
    for group in groups:
        for pair in group:
            key = tuple(pair)
            if key not in seen:
                seen.add(key)
                found.append(pair)
    return found


def _proposal_segment(row, segments, paths):
    """Берёт участок из LLM-разбора сообщения, иначе ищет по тексту и расписанию."""
    routes = [(item["transport"], item["route"]) for item in row["affected_routes"]]
    text = row["corrected"] or row["raw_text"]
    origin = (row.get("block_from") or "").strip()
    destination = (row.get("block_to") or "").strip()
    if origin and destination:
        return {"origin": origin, "destination": destination, "nearby": [], "inferred": True}
    suggested, nearby = segment_hints.hints(text, routes, segments, paths)
    if origin:
        nearby = _unique_pairs(nearby, segment_hints.neighbors(origin, routes, segments))
        return {"origin": origin, "destination": destination, "nearby": nearby,
                "inferred": bool(suggested)}
    if suggested:
        return {"origin": suggested[0], "destination": suggested[1], "nearby": [], "inferred": True}
    return {"origin": "", "destination": "", "nearby": nearby, "inferred": False}


def proposals_page(request: Request, code: int = 200, **context):
    rows = db.list_proposals()
    segments = journeys.scheduled_segments() if rows else {}
    paths = journeys.scheduled_paths() if rows else {}
    hints = {row["id"]: _proposal_segment(row, segments, paths) for row in rows}
    return page(request, "proposals", code, proposals=rows,
                matches=report_clusters.suggestions(rows), segment_hints=hints,
                stops=_schedule_stops(), **context)


@router.get("/proposals")
def proposals(request: Request, reviewed: str = ""):
    """Показывает сообщения пассажиров, ожидающие модерации."""
    notices = {"approved": "Предложение подтверждено.", "rejected": "Предложение отклонено."}
    return proposals_page(request, review_notice=notices.get(reviewed))


@router.post("/proposals/{proposal_id:int}/approve")
def approve_proposal(
    request: Request, proposal_id: int, selected: list[str] = Form([]),
    transport: str = Form(""), route: str = Form(""),
    related: list[int] = Form([]), block_from: str = Form("", max_length=160),
    block_to: str = Form("", max_length=160), start_time: str = Form(""), expected_end_time: str = Form(""),
):
    """Подтверждает только выбранные диспетчером маршруты."""
    try:
        pairs = [value.split(":", 1) for value in selected]
        if route.strip() or transport:
            number = route.strip()
            if not transport or not (number.isascii() and number.isdecimal()):
                raise report_clusters.ReviewError("Укажите вид транспорта и номер маршрута.")
            pairs.append([transport, number])
        chosen = [{"transport": kind, "route": int(number)} for kind, number in pairs]
        if any(item["transport"] not in TRANSPORT or not known_route(item["transport"], item["route"])
               for item in chosen):
            raise ValueError("Проверьте выбранные маршруты.")
        end = datetime.fromisoformat(expected_end_time) if expected_end_time else None
        start = datetime.fromisoformat(start_time) if start_time else None
        item = db.approve_proposal(proposal_id, DISPATCHER, routes=chosen, related_ids=related,
                                   block_from=block_from.strip() or None, block_to=block_to.strip() or None,
                                   start_time=start, expected_end_time=end)
    except DirectoryError:
        return proposals_page(request, 503, error="Проверьте настройки справочника маршрутов.")
    except (report_clusters.ReviewError, journeys.SegmentError) as exc:
        return proposals_page(request, 422, error=str(exc))
    except ValueError:
        return proposals_page(request, 422, error="Проверьте маршруты и статус предложения.")
    if item.block_from or related:
        return RedirectResponse(f"/admin/incidents/{item.id}", 303)
    return RedirectResponse("/admin/proposals?reviewed=approved", 303)


@router.post("/proposals/{proposal_id:int}/reject")
def reject_proposal(request: Request, proposal_id: int):
    """Отклоняет предложение без создания инцидента и рассылки."""
    if not db.reject_proposal(proposal_id, DISPATCHER):
        return proposals_page(request, 409, error="Предложение уже рассмотрено или отсутствует.")
    return RedirectResponse("/admin/proposals?reviewed=rejected", 303)


def _schedule_stops():
    try:
        return db.list_schedule_stops()
    except sqlite3.Error:
        return []


def editor(request, **context):
    context.setdefault("data", {"start_time": incidents.now().isoformat(timespec="minutes")})
    context.setdefault("token", str(uuid4()))
    context.setdefault("stops", _schedule_stops())
    return page(request, "form", **context)


@router.get("/incidents/new")
def new(request: Request):
    return editor(request)


@router.get("/api/street_routes", response_class=JSONResponse)
def street_routes(street: str = "") -> dict:
    """Возвращает подсказку улицы и её маршрутов для ручного ввода."""
    name, routes = db.lookup_street(street) if len(street) <= 120 else (None, [])
    return {"street": name, "routes": routes}


def parse(raw_text):
    from event_parser import process_event
    return process_event(raw_text, DISPATCHER)


def preview_page(request, data, routes, *, event=None, token=None, raw=""):
    active = ai.candidates(routes)
    warnings = [event.warning] if event and event.warning else []
    corrected = event.corrected if event else ""
    duplicates = []
    if active or not event:
        try:
            result = ai.review(data, routes, active)
            duplicates = [item for item in active if item.id in result.duplicates]
            if not event:
                corrected = result.corrected
                data["severity"] = data.get("severity") or result.severity
                data["notification"] = result.notification or data.get("notification")
        except ParserUnavailable:
            warnings.append("DeepSeek недоступен. Проверьте поля вручную и сравните активные записи.")
            duplicates = active
    for item in active:
        if item.reason.casefold() == data.get("reason", "").casefold() and item not in duplicates:
            duplicates.append(item)
    if corrected and not event and 3 <= len(corrected) <= 500:
        check_input(corrected)
    if not data.get("notification"):
        data["notification"] = data.get("reason", "")
    context = {"selected": set(), "geo_suggestions": True} if event and event.street_inferred else {}
    event_from = getattr(event, "block_from", None) if event else None
    event_to = getattr(event, "block_to", None) if event else None
    if event and (event_from or event_to):
        data["block_from"] = event_from or ""
        data["block_to"] = event_to or ""
        nearby = []
        if raw and not (event_from and event_to):
            segments = journeys.scheduled_segments()
            _, nearby = segment_hints.hints(
                corrected or raw, routes, segments, journeys.scheduled_paths()
            )
            for stop in (event_from, event_to):
                if stop:
                    nearby = _unique_pairs(nearby, segment_hints.neighbors(stop, routes, segments))
        context.update(segment_inferred=bool(event_from and event_to), nearby_segments=nearby)
    elif raw and not (data.get("block_from") or data.get("block_to")):
        suggested, nearby = segment_hints.hints(
            corrected or raw, routes, journeys.scheduled_segments(), journeys.scheduled_paths()
        )
        context.update(segment_inferred=bool(suggested), nearby_segments=nearby)
        if suggested:
            data["block_from"], data["block_to"] = suggested
    return editor(request, data=data, raw=raw, confidence=event.confidence if event else None,
                  corrected=corrected, duplicates=duplicates, routes=routes,
                  warning=" ".join(warnings), preview=True, token=token or str(uuid4()), **context)


@router.post("/incidents/parse")
def parse_message(request: Request, raw_text: str = Form("")):
    if not 1 <= len(raw_text.strip()) <= 2000:
        return editor(request, code=422, error="Введите сообщение до 2000 символов.", raw=raw_text)
    try:
        event = parse(raw_text.strip())
        routes = event.affected_routes or [(event.transport, event.route)]
        return preview_page(request, form_values(event), routes, event=event, raw=raw_text)
    except DirectoryError:
        return editor(request, code=503, raw=raw_text, error="Проверьте настройки справочника маршрутов.")
    except ValueError as exc:
        return editor(request, code=422, raw=raw_text, error=str(exc))
    except sqlite3.Error:
        return editor(request, code=503, raw=raw_text, error=DB_ERROR)
    except Exception:
        return editor(request, code=503, raw=raw_text,
                      error="Сервис разбора недоступен. Повторите позже или заполните поля вручную.")


@router.post("/incidents/preview")
@router.post("/incidents/confirm")
@router.post("/incidents/{incident_id:int}/edit")
async def save(request: Request):
    form = await request.form()
    return await run_in_threadpool(save_form, request, form)


def save_form(request, form):
    incident_id = request.path_params.get("incident_id")
    data = dict(form)
    data["expected_end_time"] = data.get("expected_end_time") or None
    data["severity"] = data.get("severity") or None
    for field in ("block_from", "block_to"):
        data[field] = (data.get(field) or "").strip() or None
    preview = request.url.path.endswith("/preview")
    token = data.get("token", "")
    pairs = list(zip(form.getlist("transport"), form.getlist("route")))
    selected = set(form.getlist("selected"))
    batch = "batch" in form

    def retry(error, code=422):
        return editor(request, data=data, routes=pairs, selected=selected, code=code, error=error,
                      token=token, incident_id=incident_id, preview=not preview and incident_id is None)

    try:
        token = str(UUID(token))
        if (len(form.getlist("transport")) != len(form.getlist("route"))
                or not 1 <= len(pairs) <= 20 or (len(pairs) > 1 and (incident_id or not batch))):
            return retry("Требуется от 1 до 20 маршрутов.")
        for field in ("reason", "notification", "street"):
            check_input(data.get(field, ""))
        if data.get("street") and len(data["street"]) <= 120:
            name, _ = db.lookup_street(data["street"])
            data["street"] = name or data["street"]
        events = []
        for index, (transport, route) in enumerate(pairs):
            if batch and str(index) not in selected:
                continue
            fields = IncidentForm.model_validate(dict(data, transport=transport, route=route))
            if not known_route(fields.transport, fields.route):
                return retry("Маршрут не найден в справочнике. Проверьте номер и транспорт.")
            events.append(Incident(**fields.model_dump(), dispatcher_id=DISPATCHER))
        if not events:
            return retry("Выберите хотя бы один маршрут.")
        if len({(e.transport, e.route) for e in events}) != len(events):
            return retry("Маршрут повторяется. Снимите лишнюю отметку.")
        if any(e.block_from or e.block_to for e in events):
            with db.get_conn() as connection:
                journeys.split_segment(connection, events)
        if preview:
            shown = next((e for e in events if e.block_from or e.block_to), events[0])
            return preview_page(request, form_values(shown), [(e.transport, e.route) for e in events],
                                token=token)
        if incident_id is not None:
            if not incidents.update(incident_id, events[0]):
                return conflict(request, incident_id)
            return success(f"/admin/incidents/{incident_id}", "updated", incident_id)
        results = incidents.confirm_group(events, token)
        if len(results) == 1:
            item, outcome = results[0]
            return success(f"/admin/incidents/{item.id}", outcome, item.id)
        response = RedirectResponse("/admin/", 303)
        for state in ("created", "existing", "partial"):
            count = sum(outcome == state for _, outcome in results)
            response.set_cookie(f"group_{state}", str(count), max_age=60, path="/admin", httponly=True)
        return response
    except (SuspiciousInput, journeys.SegmentError) as exc:
        return retry(str(exc))
    except ValidationError as exc:
        messages = {"route": "Укажите положительный номер маршрута.", "transport": "Выберите транспорт.",
                    "reason": "Причина должна содержать от 3 до 500 символов.",
                    "severity": "Проверьте критичность.", "notification": "Уведомление до 600 символов.",
                    "street": "Название улицы должно содержать до 120 символов.",
                    "start_time": "Укажите начало.", "expected_end_time": "Проверьте время окончания."}
        key = next(iter(exc.errors()[0]["loc"]), None)
        return retry(messages.get(key, "Окончание должно быть позже начала."))
    except (ValueError, AttributeError):
        return retry("Проверьте поля и откройте форму заново.")
    except DirectoryError:
        return retry("Проверьте настройки справочника маршрутов.", 503)
    except sqlite3.Error:
        return retry(DB_ERROR, 503)


@router.get("/analytics")
@router.post("/analytics")
def analytics(request: Request, day: date | None = None):
    day = day or incidents.now().date()
    if day > incidents.now().date() or day.year < 1900:
        return page(request, "error", 422, error="Выберите прошедшую дату или сегодня.")
    stats = ai.statistics(day)
    report = error = None
    if request.method == "POST" and (stats["total"] or stats["closed"]):
        try:
            report = ai.summarize(day, stats)
        except ParserUnavailable:
            error = "Сводка DeepSeek временно недоступна. Данные реестра приведены ниже."
    return page(request, "analytics", stats=stats, day=day, today=incidents.now().date(),
                report=report, error=error)


def conflict(request, incident_id):
    if not incidents.get(incident_id):
        return page(request, "error", 404, error="Инцидент не найден.")
    return page(request, "error", 409, error="Инцидент уже закрыт.")


@router.get("/incidents/{incident_id:int}")
@router.get("/incidents/{incident_id:int}/edit")
def detail(request: Request, incident_id: int):
    item = incidents.get(incident_id)
    if not item:
        return conflict(request, incident_id)
    if request.url.path.endswith("/edit"):
        if item.status != "active":
            return conflict(request, incident_id)
        return editor(request, incident_id=incident_id, data=form_values(item))
    return page(request, "detail", item=item, review=report_clusters.review_summary(item),
                impact=journeys.impact_summary(item.id) if item.block_from else None,
                segment_routes=journeys.segment_routes(item) if item.block_from else [])


@router.post("/incidents/{incident_id:int}/resolve")
def resolve(request: Request, incident_id: int, source: str = Form("")):
    try:
        _, delivered = incidents.resolve(incident_id, DISPATCHER)
    except ValueError:
        return conflict(request, incident_id)
    outcome = "resolved" if delivered else "resolved_partial"
    if source in ("dashboard", "history"):
        path = "/admin/" if source == "dashboard" else "/admin/incidents"
        query = str(request.query_params)
        return success(f"{path}?{query}" if query else path, outcome, incident_id)
    return success(f"/admin/incidents/{incident_id}", outcome, incident_id)


@router.post("/audio/transcribe", response_class=JSONResponse)
async def transcribe(audio: UploadFile):
    limit = 10 * 1024 * 1024
    data = await audio.read(limit + 1)
    if len(data) > limit:
        return JSONResponse({"error": "Максимум 10 МБ."}, 413)
    try:
        return {"text": await run_in_threadpool(speech.transcribe_audio, data)}
    except speech.InvalidAudio as exc:
        return JSONResponse({"error": str(exc)}, 422)
    except Exception:
        return JSONResponse({"error": "Модель речи недоступна. Введите текст вручную."}, 503)
