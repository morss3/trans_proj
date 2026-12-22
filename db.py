# db.py — реальная SQLite вместо mocks.py (контракты 3 и 5 из contract.py)
#
# Как пользоваться:
#     from db import get_active_incidents, confirm_incident, ...
# Файл базы создаётся сам при первом обращении (data/mut.db).
# Путь можно поменять переменной окружения DB_PATH (в тестах и в Docker).

import json
import logging
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Optional
from uuid import uuid4

from dotenv import load_dotenv
from contract import Incident, ParsedEvent, Subscription
from rapidfuzz import fuzz, process

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

VALID_TRANSPORT = {"bus", "tram", "trolleybus"}
TRANSPORT_MAP = {
    "трамвай": "tram", "трамваи": "tram",
    "автобус": "bus", "автобусы": "bus",
    "троллейбус": "trolleybus", "троллейбусы": "trolleybus",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    route             INTEGER NOT NULL,
    transport         TEXT    NOT NULL,
    reason            TEXT    NOT NULL,
    status            TEXT    NOT NULL DEFAULT 'active',
    start_time        TEXT    NOT NULL,
    expected_end_time TEXT,
    dispatcher_id     TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_incidents_route
    ON incidents (route, transport, status);

CREATE TABLE IF NOT EXISTS subscriptions (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id   TEXT    NOT NULL,
    platform  TEXT    NOT NULL,
    route     INTEGER NOT NULL,
    transport TEXT    NOT NULL,
    days_mask INTEGER NOT NULL DEFAULT 127,
    dates     TEXT    NOT NULL DEFAULT '',
    time_from TEXT,
    time_to   TEXT,
    UNIQUE (user_id, platform, route, transport)
);
CREATE INDEX IF NOT EXISTS idx_subs_route ON subscriptions (route, transport);

CREATE TABLE IF NOT EXISTS tickets (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    TEXT NOT NULL,
    platform   TEXT NOT NULL,
    text       TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dialogs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    TEXT NOT NULL,
    platform   TEXT NOT NULL,
    question   TEXT NOT NULL,
    answer     TEXT NOT NULL,
    escalated  INTEGER NOT NULL DEFAULT 0,
    rating     INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schedules (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    route      INTEGER NOT NULL,
    transport  TEXT    NOT NULL,
    start_time TEXT    NOT NULL DEFAULT '',
    seq        INTEGER NOT NULL,
    stop       TEXT    NOT NULL,
    time       TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS streets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    street_name TEXT NOT NULL,
    stop_name TEXT NOT NULL,
    route INTEGER NOT NULL,
    transport TEXT NOT NULL,
    UNIQUE (street_name, stop_name, route, transport)
);

CREATE TABLE IF NOT EXISTS incident_proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    street TEXT,
    reason TEXT,
    affected_routes TEXT NOT NULL DEFAULT '[]',
    block_from TEXT,
    block_to TEXT,
    corrected TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reviewed_by TEXT,
    reviewed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_incident_proposals_status ON incident_proposals(status, id);
CREATE INDEX IF NOT EXISTS idx_incident_proposals_passenger ON incident_proposals(user_id, platform, id);

CREATE TABLE IF NOT EXISTS passenger_journeys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    transport TEXT NOT NULL,
    route INTEGER NOT NULL,
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    departure TEXT NOT NULL,
    days_mask INTEGER NOT NULL DEFAULT 127,
    UNIQUE (user_id, platform, transport, route, origin, destination, departure)
);

CREATE TABLE IF NOT EXISTS journey_impacts (
    incident_id INTEGER NOT NULL,
    journey_id INTEGER NOT NULL,
    departure TEXT NOT NULL,
    platform TEXT NOT NULL,
    user_id TEXT NOT NULL,
    message TEXT NOT NULL,
    has_alternative INTEGER NOT NULL,
    notified INTEGER NOT NULL DEFAULT 0,
    recovery_claimed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (incident_id, journey_id, departure)
);

CREATE TABLE IF NOT EXISTS passenger_report_drafts (
    user_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    token TEXT NOT NULL,
    details TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (user_id, platform)
);
"""

# Для каких файлов БД схема уже создана (чтобы не гонять CREATE TABLE на каждый запрос)
_initialized: set[str] = set()
_schema_lock = Lock()


# ---------------------------------------------------------------- служебное

def db_path() -> Path:
    """Путь к файлу БД. Читается при каждом вызове, поэтому в тестах его можно подменить."""
    return ROOT / (os.getenv("DB_PATH") or "data/mut.db")


@contextmanager
def get_conn():
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with _schema_lock:
            if str(path) not in _initialized:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript(SCHEMA)
                conn.execute("BEGIN IMMEDIATE")
                columns = {row[1] for row in conn.execute("PRAGMA table_info(incidents)")}
                for name in ("request_id", "resolved_at", "resolved_by", "severity", "notification",
                             "group_id", "street", "block_from", "block_to"):
                    if name not in columns:
                        conn.execute(f"ALTER TABLE incidents ADD COLUMN {name} TEXT")
                proposal_columns = {row[1] for row in conn.execute("PRAGMA table_info(incident_proposals)")}
                for name in ("incident_id", "block_from", "block_to", "corrected"):
                    if name not in proposal_columns:
                        conn.execute(f"ALTER TABLE incident_proposals ADD COLUMN {name} TEXT")
                subscription_columns = {
                    row[1] for row in conn.execute("PRAGMA table_info(subscriptions)")
                }
                if "days_mask" not in subscription_columns:
                    conn.execute(
                        "ALTER TABLE subscriptions ADD COLUMN days_mask INTEGER NOT NULL DEFAULT 127"
                    )
                if "dates" not in subscription_columns:
                    conn.execute(
                        "ALTER TABLE subscriptions ADD COLUMN dates TEXT NOT NULL DEFAULT ''"
                    )
                for name in ("time_from", "time_to"):
                    if name not in subscription_columns:
                        conn.execute(f"ALTER TABLE subscriptions ADD COLUMN {name} TEXT")
                journey_columns = {row[1] for row in conn.execute("PRAGMA table_info(passenger_journeys)")}
                if "days_mask" not in journey_columns:
                    conn.execute(
                        "ALTER TABLE passenger_journeys ADD COLUMN days_mask INTEGER NOT NULL DEFAULT 127"
                    )
                schedule_columns = {
                    row[1] for row in conn.execute("PRAGMA table_info(schedules)")
                }
                if "start_time" not in schedule_columns:
                    conn.execute(
                        "ALTER TABLE schedules ADD COLUMN start_time TEXT NOT NULL DEFAULT ''"
                    )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_schedules_trip ON schedules (route, transport, start_time, seq)"
                )
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_request ON incidents(request_id)")
                conn.commit()
                _initialized.add(str(path))
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Явно создать БД и таблицы (на всякий случай, обычно не нужно)."""
    with get_conn():
        pass


def seed_streets(entries: list[dict]) -> None:
    """Загружает подтверждённые связки улицы, остановки и маршрута без дублей."""
    rows = [
        (entry["street"], stop, item["route"], _check_transport(item["transport"]))
        for entry in entries
        for item in entry["routes"]
        for stop in item.get("stops", entry["stops"])
    ]
    with get_conn() as connection:
        connection.executemany(
            "INSERT OR IGNORE INTO streets (street_name, stop_name, route, transport) "
            "VALUES (?, ?, ?, ?)",
            rows,
        )


def _street_key(text: str) -> str:
    text = text.casefold().replace("ё", "е")
    text = re.sub(r"\b(?:ул(?:ица|ице|ицы|ицу)?|пр-т|пр(?:оспект(?:е|а|у)?)?)\b\.?", " ", text)
    text = re.sub(r"^\s*(?:на|по)\s+", "", text)
    text = re.sub(r"(?<=ск)(?:ой|ую)\b", "ая", text)
    return " ".join(text.strip(" .,:«»\"").split())


def lookup_street(street_query: str) -> tuple[str | None, list[dict]]:
    """Находит название улицы и пары транспорт–маршрут из справочника."""
    query = _street_key(street_query)
    if len(query) < 3:
        return None, []
    with get_conn() as connection:
        names = connection.execute("SELECT DISTINCT street_name FROM streets ORDER BY street_name")
        choices = {_street_key(row[0]): row[0] for row in names}
        match = process.extractOne(query, choices.keys(), scorer=fuzz.ratio, score_cutoff=80)
        if match is None:
            return None, []
        street = choices[match[0]]
        rows = connection.execute(
            "SELECT DISTINCT route, transport FROM streets WHERE street_name=? ORDER BY transport, route",
            (street,),
        )
        return street, [dict(row) for row in rows]


def find_routes_by_street(street_query: str) -> list[dict]:
    """Возвращает маршруты по точному или нечёткому названию улицы."""
    return lookup_street(street_query)[1]


def get_street_stops(street_query: str) -> tuple[str | None, list[str]]:
    street, _ = lookup_street(street_query)
    if not street:
        return None, []
    with get_conn() as connection:
        rows = connection.execute(
            "SELECT DISTINCT stop_name FROM streets WHERE street_name=? ORDER BY stop_name", (street,),
        )
        return street, [row["stop_name"] for row in rows]


def lookup_directory_stop(stop_name: str) -> tuple[str | None, list[dict]]:
    """Ищет точно названную остановку в справочнике улиц."""
    stop_key = _street_key(stop_name)
    with get_conn() as connection:
        rows = [row for row in connection.execute("SELECT stop_name, street_name, route, transport FROM streets")
                if _street_key(row["stop_name"]) == stop_key]
    streets = {row["street_name"] for row in rows}
    routes = sorted({(row["transport"], row["route"]) for row in rows})
    return (next(iter(streets)) if len(streets) == 1 else None,
            [{"route": number, "transport": kind} for kind, number in routes])


def normalize_transport(transport: str) -> str:
    """'Трамвай' -> 'tram'. Пустое значение -> 'bus' (как в mocks.py)."""
    if not transport:
        return "bus"
    key = transport.strip().lower()
    return TRANSPORT_MAP.get(key, key)


def _check_transport(transport: str) -> str:
    t = normalize_transport(transport)
    if t not in VALID_TRANSPORT:
        raise ValueError(f"Неизвестный тип транспорта: {transport!r}")
    return t


def _dt(value: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(value) if value else None


def _row_to_incident(row: sqlite3.Row) -> Incident:
    return Incident(
        id=row["id"],
        route=row["route"],
        transport=row["transport"],
        reason=row["reason"],
        status=row["status"],
        start_time=_dt(row["start_time"]),
        expected_end_time=_dt(row["expected_end_time"]),
        dispatcher_id=row["dispatcher_id"],
        severity=row["severity"], notification=row["notification"] or "", group_id=row["group_id"],
        street=row["street"],
        resolved_at=_dt(row["resolved_at"]),
        block_from=row["block_from"], block_to=row["block_to"],
    )


def _now() -> str:
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Europe/Moscow")).replace(tzinfo=None).isoformat(timespec="seconds")


# ---------------------------------------------------------------- инциденты (контракт 2 и 3)

def get_active_incidents(route: int, transport: str) -> list[Incident]:
    transport = normalize_transport(transport)
    with get_conn() as c:
        rows = c.execute(
            "SELECT * FROM incidents WHERE route=? AND transport=? AND status='active' "
            "ORDER BY start_time DESC",
            (route, transport),
        ).fetchall()
    return [_row_to_incident(r) for r in rows]


def get_all_active_incidents() -> list[Incident]:
    """Все активные инциденты в городе (нужно агенту, в contract.py такой функции нет)."""
    with get_conn() as c:
        rows = c.execute(
            "SELECT * FROM incidents WHERE status='active' ORDER BY start_time DESC"
        ).fetchall()
    return [_row_to_incident(r) for r in rows]


def confirm_incident(event: ParsedEvent, dispatcher_id: str,
                     expected_minutes: Optional[int] = 20) -> Incident:
    """Возвращает новый или уже подтверждённый активный инцидент."""
    incident, _ = save_incident(event, dispatcher_id, expected_minutes)
    return incident


def save_incident(
    event: ParsedEvent | Incident, dispatcher_id: str, expected_minutes: Optional[int] = 20,
    *, request_id: str | None = None
) -> tuple[Incident, bool]:
    """Атомарно сохраняет инцидент и сообщает, был ли он создан."""
    if isinstance(event, ParsedEvent) and event.affected_routes:
        raise ValueError("Подтвердите группу в панели диспетчера.")
    with get_conn() as c:
        c.execute("BEGIN IMMEDIATE")
        saved = _insert_incident(c, event, dispatcher_id, expected_minutes, request_id)
        _record_journey_impacts(c, [saved])
        return saved


def save_group(events: list[Incident], token: str) -> list[tuple[Incident, bool]]:
    """Одна транзакция для выбранных маршрутов. Рассылка только после commit."""
    if not events:
        return []
    with get_conn() as c:
        c.execute("BEGIN IMMEDIATE")
        from journeys import split_segment

        split_segment(c, events)
        results = []
        for event in events:
            if len(events) > 1:
                event.group_id = token
            key = f"{token}:{event.transport}:{event.route}" if event.group_id else token
            results.append(_insert_incident(c, event, event.dispatcher_id, None, key))
        _record_journey_impacts(c, results)
        return results


def _record_journey_impacts(connection, saved):
    for item, created in saved:
        if not (item.block_from and created):
            continue
        from journeys import record_impacts

        try:
            record_impacts(connection, item, datetime.fromisoformat(_now()))
        except Exception as error:
            logging.getLogger(__name__).warning(
                "Не удалось оценить последствия для поездок по инциденту №%s (%s)",
                item.id, type(error).__name__,
            )


def _insert_incident(c, event, dispatcher_id, expected_minutes, request_id):
    transport = _check_transport(event.transport)
    if not event.transport or event.route <= 0:
        raise ValueError("Уточните номер и вид транспорта")
    now = event.start_time or datetime.fromisoformat(_now())
    end = event.expected_end_time
    if not event.start_time and not end and expected_minutes:
        end = now + timedelta(minutes=expected_minutes)
    if request_id:
        dup = c.execute("SELECT * FROM incidents WHERE request_id=?", (request_id,)).fetchone()
        if dup:
            return _row_to_incident(dup), False
    block_from, block_to = getattr(event, "block_from", None), getattr(event, "block_to", None)
    if block_from or block_to:
        from journeys import SegmentError, _segment, segments_overlap, validate_segment

        block_from, block_to = validate_segment(c, transport, event.route, block_from, block_to)
        if end and end <= now:
            raise SegmentError("Окончание должно быть позже начала.")
    dup = c.execute(
        "SELECT * FROM incidents WHERE route=? AND transport=? AND reason=? AND street IS ? "
        "AND block_from IS ? AND block_to IS ? AND status='active'",
        (event.route, transport, event.reason, event.street, block_from, block_to),
    ).fetchone()
    if dup:
        return _row_to_incident(dup), False
    group_id = getattr(event, "group_id", None)
    if block_from:
        for existing in c.execute("SELECT * FROM incidents WHERE status='active' AND block_from IS NOT NULL"):
            same_transport = existing["transport"] == transport
            same_pair = same_transport and _segment(existing["block_from"], existing["block_to"]) == _segment(block_from, block_to)
            same_route = same_transport and int(existing["route"]) == int(event.route)
            same_group = bool(group_id) and existing["group_id"] == group_id
            if not same_group and (same_pair or (same_route and segments_overlap(
                    c, transport, event.route, existing["block_from"], existing["block_to"], block_from, block_to))):
                raise SegmentError(f"Этот участок уже перекрыт в активном инциденте №{existing['id']}.")
    cur = c.execute(
        "INSERT INTO incidents (route, transport, reason, status, start_time, "
        "expected_end_time, dispatcher_id, request_id, severity, notification, group_id, street, block_from, block_to) "
        "VALUES (?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (event.route, transport, event.reason,
         now.isoformat(timespec="seconds"),
         end.isoformat(timespec="seconds") if end else None,
         dispatcher_id, request_id, event.severity, event.notification, getattr(event, "group_id", None),
         event.street, block_from, block_to),
    )
    row = c.execute("SELECT * FROM incidents WHERE id=?", (cur.lastrowid,)).fetchone()
    return _row_to_incident(row), True


def _proposal_routes(routes: list[dict]) -> list[dict]:
    pairs = set()
    result = []
    if len(routes) > 20:
        raise ValueError("Выберите не более 20 маршрутов.")
    for item in routes:
        route = item.get("route")
        transport = item.get("transport")
        if type(route) is not int or not 1 <= route <= 2147483647 or transport not in VALID_TRANSPORT:
            raise ValueError("Проверьте номер и вид транспорта.")
        if (transport, route) not in pairs:
            pairs.add((transport, route))
            result.append({"route": route, "transport": transport})
    return result


class StaleReportDraft(ValueError):
    """Черновик уже обработан, отменён или просрочен."""


def get_report_draft(user_id: str, platform: str) -> dict | None:
    """Возвращает только действующий черновик этого пассажира."""
    with get_conn() as connection:
        row = connection.execute(
            "SELECT token, details FROM passenger_report_drafts "
            "WHERE user_id=? AND platform=? AND expires_at>?",
            (str(user_id), platform, _now()),
        ).fetchone()
    return {"token": row["token"], "details": json.loads(row["details"])} if row else None


def save_report_draft(
    user_id: str, platform: str, details: dict, *, draft_token: str | None = None,
) -> None:
    """Сохраняет уточняемое сообщение на 30 минут и защищает от устаревших ответов."""
    now = datetime.fromisoformat(_now())
    expires_at = (now + timedelta(minutes=30)).isoformat(timespec="seconds")
    values = (uuid4().hex, json.dumps(details, ensure_ascii=False), expires_at)
    key = (str(user_id), platform)
    with get_conn() as connection:
        connection.execute("DELETE FROM passenger_report_drafts WHERE expires_at<=?", (now.isoformat(),))
        if draft_token is None:
            connection.execute(
                "INSERT INTO passenger_report_drafts (user_id, platform, token, details, expires_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(user_id, platform) DO UPDATE SET "
                "token=excluded.token, details=excluded.details, expires_at=excluded.expires_at",
                (*key, *values),
            )
        elif not connection.execute(
            "UPDATE passenger_report_drafts SET token=?, details=?, expires_at=? "
            "WHERE user_id=? AND platform=? AND token=?",
            (*values, *key, draft_token),
        ).rowcount:
            raise StaleReportDraft


def cancel_report_draft(user_id: str, platform: str) -> bool:
    """Отменяет незавершённое сообщение этого пассажира."""
    with get_conn() as connection:
        return connection.execute(
            "DELETE FROM passenger_report_drafts WHERE user_id=? AND platform=?",
            (str(user_id), platform),
        ).rowcount == 1


_GENERIC_REPORT_WORDS = {
    "остановка", "остановке", "остановки", "остановку", "улица", "улице", "улицы",
    "сообщение", "сообщения", "проверке", "подтвержденное", "отклоненное",
    "хочу", "сообщить", "дополнить", "уточнение", "произошло", "случилось",
}


def _report_words(text: str) -> set[str]:
    words = re.findall(r"[a-zа-яё0-9]+", text.casefold().replace("ё", "е"))
    return {word for word in words if len(word) >= 4 and word not in _GENERIC_REPORT_WORDS}


def _pending_duplicate(connection, user_id, platform, raw_text, street):
    """Ищет свежее необработанное предложение того же пассажира о том же месте."""
    now = datetime.fromisoformat(_now())
    rows = connection.execute(
        "SELECT * FROM incident_proposals WHERE user_id=? AND platform=? AND status='pending'",
        (str(user_id), platform),
    ).fetchall()
    new_words = _report_words(raw_text)
    for row in rows:
        try:
            elapsed = abs(now - datetime.fromisoformat(row["created_at"]))
        except (TypeError, ValueError):
            continue
        if elapsed > timedelta(minutes=60):
            continue
        if street and row["street"] and _street_key(street) == _street_key(row["street"]):
            return row
        old_text = row["raw_text"] or ""
        shared = len(new_words & _report_words(old_text))
        if shared >= 2 and fuzz.token_set_ratio(old_text.casefold(), raw_text.casefold()) >= 75:
            return row
    return None


def create_proposal(
    user_id: str, platform: str, raw_text: str, street: str | None = None,
    reason: str | None = None, affected_routes: list[dict] | None = None,
    *, draft_token: str | None = None,
    block_from: str | None = None, block_to: str | None = None,
    corrected: str | None = None,
) -> int:
    """Сохраняет сообщение пассажира или дополняет свежее предложение о том же месте."""
    routes = _proposal_routes(affected_routes or [])
    with get_conn() as connection:
        if draft_token is not None and not connection.execute(
            "DELETE FROM passenger_report_drafts "
            "WHERE user_id=? AND platform=? AND token=? AND expires_at>?",
            (str(user_id), platform, draft_token, _now()),
        ).rowcount:
            raise StaleReportDraft
        duplicate = _pending_duplicate(connection, user_id, platform, raw_text, street)
        if duplicate:
            merged_text = duplicate["raw_text"] or ""
            if raw_text.casefold() not in merged_text.casefold():
                merged_text = f"{merged_text}\nДополнение: {raw_text}".strip()
            merged_reason = duplicate["reason"] or reason
            if reason and len(reason) > len(merged_reason or ""):
                merged_reason = reason
            merged_routes = _proposal_routes(
                json.loads(duplicate["affected_routes"]) + routes
            )
            merged_corrected = duplicate["corrected"]
            if corrected and len(corrected) > len(merged_corrected or ""):
                merged_corrected = corrected
            connection.execute(
                "UPDATE incident_proposals SET raw_text=?, street=?, reason=?, "
                "affected_routes=?, block_from=?, block_to=?, corrected=? WHERE id=?",
                (
                    merged_text, duplicate["street"] or street, merged_reason,
                    json.dumps(merged_routes),
                    duplicate["block_from"] or block_from,
                    duplicate["block_to"] or block_to,
                    merged_corrected,
                    duplicate["id"],
                ),
            )
            return duplicate["id"]
        cursor = connection.execute(
            "INSERT INTO incident_proposals "
            "(user_id, platform, raw_text, street, reason, affected_routes, "
            "block_from, block_to, corrected, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (str(user_id), platform, raw_text, street, reason, json.dumps(routes),
             block_from, block_to, corrected, _now()),
        )
        return cursor.lastrowid


def list_proposals(status: str = "pending") -> list[dict]:
    """Возвращает предложения с расшифрованным списком маршрутов."""
    with get_conn() as connection:
        rows = connection.execute(
            "SELECT * FROM incident_proposals WHERE status=? ORDER BY id DESC", (status,),
        ).fetchall()
    return [dict(row) | {"affected_routes": json.loads(row["affected_routes"])} for row in rows]


def list_passenger_proposals(user_id: str, platform: str, proposal_id: int | None = None) -> list[dict]:
    """Показывает статус только владельцу и только в мессенджере подачи."""
    query = "SELECT id, status, street FROM incident_proposals WHERE user_id=? AND platform=?"
    params: tuple[object, ...] = (str(user_id), platform)
    if proposal_id is not None:
        query += " AND id=?"
        params += (proposal_id,)
    with get_conn() as connection:
        return [dict(row) for row in connection.execute(query + " ORDER BY id DESC LIMIT 5", params)]


def count_pending_proposals() -> int:
    """Считает сообщения, ожидающие проверки диспетчером."""
    with get_conn() as connection:
        return connection.execute("SELECT COUNT(*) FROM incident_proposals WHERE status='pending'").fetchone()[0]


def approve_proposal(
    proposal_id: int, dispatcher_id: str, *, routes: list[dict] | None = None,
    related_ids: list[int] | tuple[int, ...] = (), block_from: str | None = None, block_to: str | None = None,
    start_time: datetime | None = None, expected_end_time: datetime | None = None,
) -> Incident:
    """Подтверждает выбранные маршруты атомарно и после записи запускает доставку."""
    from journeys import SegmentError
    from report_clusters import ReviewError, selected_reports

    with get_conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM incident_proposals WHERE id=? AND status='pending'", (proposal_id,),
        ).fetchone()
        if not row:
            raise ReviewError("Предложение уже рассмотрено или отсутствует.")
        selections = _proposal_routes(json.loads(row["affected_routes"]) if routes is None else routes)
        if not selections:
            raise ReviewError("Выберите хотя бы один подтверждённый маршрут.")
        reports = selected_reports(connection, row, related_ids)
        reason = row["reason"] or row["raw_text"][:500]
        start = start_time or datetime.fromisoformat(_now())
        if start.tzinfo is not None or (
            expected_end_time and (expected_end_time.tzinfo is not None or expected_end_time <= start)
        ):
            raise ReviewError("Укажите время по Москве. Окончание должно быть позже начала.")
        key = f"proposal:{proposal_id}"
        events = [
            Incident(
                route=item["route"], transport=item["transport"], reason=reason,
                street=row["street"], start_time=start,
                block_from=block_from, block_to=block_to, expected_end_time=expected_end_time,
                group_id=key if len(selections) > 1 else None,
                dispatcher_id=dispatcher_id,
            )
            for item in selections
        ]
        from journeys import split_segment

        split_segment(connection, events)
        saved = [
            _insert_incident(connection, event, dispatcher_id, None,
                             f"{key}:{event.transport}:{event.route}")
            for event in events
        ]
        _record_journey_impacts(connection, saved)
        reviewed_at = _now()
        connection.executemany(
            "UPDATE incident_proposals SET status='approved', reviewed_by=?, reviewed_at=?, incident_id=? WHERE id=?",
            [(dispatcher_id, reviewed_at, saved[0][0].id, report_id) for report_id in reports],
        )
    from incidents import deliver

    for item, created in saved:
        deliver(item, created)
    return saved[0][0]


def reject_proposal(proposal_id: int, dispatcher_id: str) -> bool:
    """Отклоняет ожидающее предложение, сохраняя отметку проверки."""
    with get_conn() as connection:
        return connection.execute(
            "UPDATE incident_proposals SET status='rejected', reviewed_by=?, reviewed_at=? "
            "WHERE id=? AND status='pending'", (dispatcher_id, _now(), proposal_id),
        ).rowcount == 1


def resolve_with_route_status(incident_id: int, dispatcher_id: str) -> tuple[Incident, bool]:
    """Закрывает инцидент и атомарно проверяет, остались ли задержки на маршруте."""
    with get_conn() as c:
        cur = c.execute(
            "UPDATE incidents SET status='resolved', resolved_at=?, resolved_by=? "
            "WHERE id=? AND status='active'", (_now(), dispatcher_id, incident_id)
        )
        if cur.rowcount == 0:
            raise ValueError(f"Инцидент {incident_id} не найден")
        row = c.execute("SELECT * FROM incidents WHERE id=?", (incident_id,)).fetchone()
        remaining = c.execute(
            "SELECT 1 FROM incidents WHERE route=? AND transport=? AND status='active' AND block_from IS NULL LIMIT 1",
            (row["route"], row["transport"]),
        ).fetchone()
    return _row_to_incident(row), remaining is None


def resolve_incident(incident_id: int, dispatcher_id: str) -> Incident:
    """Закрывает запись реестра без вызова сервисов мессенджеров."""
    return resolve_with_route_status(incident_id, dispatcher_id)[0]


# ---------------------------------------------------------------- расписание и тикеты

def get_schedule(route: int, transport: str, *, start_time: str | None = None) -> list[dict]:
    """Возвращает остановки одного рейса или все рейсы маршрута."""
    transport = normalize_transport(transport)
    query = "SELECT start_time, stop, time FROM schedules WHERE route=? AND transport=?"
    values: tuple[object, ...] = (route, transport)
    if start_time is not None:
        query += " AND start_time=?"
        values += (start_time,)
    with get_conn() as c:
        rows = c.execute(query + " ORDER BY start_time, seq", values).fetchall()
    return [{"start_time": r["start_time"], "stop": r["stop"], "time": r["time"]} for r in rows]


def get_departures(route: int, transport: str) -> list[str]:
    """Список времён отправления (start_time) для маршрута."""
    transport = normalize_transport(transport)
    with get_conn() as c:
        rows = c.execute(
            "SELECT DISTINCT start_time FROM schedules "
            "WHERE route=? AND transport=? AND start_time != '' ORDER BY start_time",
            (route, transport),
        ).fetchall()
    return [r["start_time"] for r in rows]


_STOP_SERVICE_WORDS = {"остановка", "остановки", "проспект", "пр"}


def _stop_tokens(text: str) -> list[str]:
    words = re.findall(r"[a-zа-я0-9]+", text.casefold().replace("ё", "е"))
    return [word for word in words if word not in _STOP_SERVICE_WORDS]


def _token_ratio(first: str, second: str) -> float:
    if first == second:
        return 100.0
    if min(len(first), len(second)) >= 4:
        common = 0
        for left, right in zip(first, second):
            if left != right:
                break
            common += 1
        if common >= min(len(first), len(second)) - 2:
            return 90.0
    return float(fuzz.ratio(first, second))


def _token_score(query: list[str], candidate: list[str]) -> float:
    if not query or not candidate:
        return 0.0
    total = 0.0
    for word in query:
        best = max(_token_ratio(word, other) for other in candidate)
        if best < 75:
            return 0.0
        total += best
    return total - 2 * max(0, len(candidate) - len(query))


_STOP_DESCRIPTOR_WORDS = _STOP_SERVICE_WORDS | {
    "станция", "метро", "г", "д", "им",
}


def list_schedule_stops() -> list[str]:
    """Все остановки из расписания для подсказок в форме."""
    with get_conn() as c:
        return [row["stop"] for row in c.execute("SELECT DISTINCT stop FROM schedules ORDER BY stop")]


def find_schedule_stops(stop_name: str) -> list[str]:
    """Находит все остановки расписания по значимым словам запроса."""
    normalized_query = " ".join(stop_name.casefold().replace("ё", "е").split())
    query_numbers = tuple(re.findall(r"\d+", normalized_query))
    with get_conn() as c:
        rows = c.execute("SELECT DISTINCT stop FROM schedules").fetchall()
    candidates = [
        row["stop"]
        for row in rows
        if tuple(
            re.findall(r"\d+", row["stop"].casefold().replace("ё", "е"))
        )
        == query_numbers
    ]
    query_tokens = _stop_tokens(stop_name)
    key_tokens = [
        word for word in query_tokens if word not in _STOP_DESCRIPTOR_WORDS
    ] or query_tokens
    if not key_tokens:
        return []
    scored = []
    for choice in candidates:
        tokens = _stop_tokens(choice)
        if not tokens:
            continue
        if not all(
            max(_token_ratio(word, other) for other in tokens) >= 75
            for word in key_tokens
        ):
            continue
        score = _token_score(query_tokens, tokens)
        ratio = fuzz.WRatio(
            normalized_query,
            " ".join(choice.casefold().replace("ё", "е").split()),
        )
        scored.append((score, ratio, choice))
    scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return [choice for _, _, choice in scored]


_DESCRIPTOR_WORDS = {"площадь", "станция", "метро", "ск", "г", "д", "им", "трк", "театр"}
_GENERIC_CORE_WORDS = {"улица", "улицы", "улице", "улицу", "улицей", "ул"}


def _soft_find_schedule_stop(stop_name: str, candidates: list[str]) -> str | None:
    """Мягкое сопоставление: различает площадь/улицу и игнорирует несовпавшие имена/инициалы."""
    query_tokens = _stop_tokens(stop_name)
    if not query_tokens or not candidates:
        return None
    query_desc = {word for word in query_tokens if word in _DESCRIPTOR_WORDS}
    query_core = [word for word in query_tokens if word not in _DESCRIPTOR_WORDS]
    best_name = None
    best_score = -1
    for choice in candidates:
        cand_tokens = _stop_tokens(choice)
        cand_desc = {word for word in cand_tokens if word in _DESCRIPTOR_WORDS}
        cand_core = [word for word in cand_tokens if word not in _DESCRIPTOR_WORDS]
        if query_desc and not (query_desc & cand_desc):
            continue
        matched_core = 0
        for query_word in query_core:
            if any(_token_ratio(query_word, cand_word) >= 75 for cand_word in cand_core):
                matched_core += 1
        if query_core and matched_core == 0:
            continue
        query_non_generic = [word for word in query_core if word not in _GENERIC_CORE_WORDS]
        cand_non_generic = [word for word in cand_core if word not in _GENERIC_CORE_WORDS]
        if query_non_generic:
            matched_non_generic = sum(
                1
                for query_word in query_non_generic
                if any(_token_ratio(query_word, cand_word) >= 75 for cand_word in cand_non_generic)
            )
            if matched_non_generic == 0:
                continue
        score = matched_core * 100
        if query_desc and cand_desc and (query_desc & cand_desc):
            score += 50
        score -= 2 * max(0, len(cand_tokens) - len(query_tokens))
        if score > best_score:
            best_score = score
            best_name = choice
    return best_name


def find_schedule_stop(stop_name: str) -> str | None:
    """Находит точное имя остановки из расписания по нечёткому запросу."""
    normalized_query = " ".join(stop_name.casefold().replace("ё", "е").split())
    query_numbers = tuple(re.findall(r"\d+", normalized_query))
    with get_conn() as c:
        rows = c.execute("SELECT DISTINCT stop FROM schedules").fetchall()
    candidates = [
        row["stop"]
        for row in rows
        if tuple(
            re.findall(r"\d+", row["stop"].casefold().replace("ё", "е"))
        )
        == query_numbers
    ]
    if not candidates:
        return None
    normalized_choices = {
        " ".join(choice.casefold().replace("ё", "е").split()): choice
        for choice in candidates
    }
    query_tokens = _stop_tokens(stop_name)
    # Точное совпадение после нормализации.
    if normalized_query in normalized_choices:
        return normalized_choices[normalized_query]
    best_name, best_score = None, 0.0
    for choice in candidates:
        score = _token_score(query_tokens, _stop_tokens(choice))
        if score > best_score:
            best_name, best_score = choice, score
    if best_name is not None and best_score > 0:
        return best_name
    return _soft_find_schedule_stop(stop_name, candidates)


def list_routes_serving_stop(stop_name: str) -> list[dict]:
    """Ищет ближайшее имя остановки, сохраняя точное совпадение номеров."""
    matched_stop = find_schedule_stop(stop_name)
    if matched_stop is None:
        return []
    with get_conn() as c:
        matches = c.execute(
            "SELECT route, transport, stop, time FROM schedules "
            "WHERE stop=? ORDER BY route, transport, seq",
            (matched_stop,),
        ).fetchall()
    return [dict(row) for row in matches]


def list_schedule_routes(transport: str, *, limit: int = 9) -> list[int]:
    """Номера маршрутов, для которых есть расписание."""
    with get_conn() as c:
        rows = c.execute(
            "SELECT DISTINCT route FROM schedules WHERE transport=? ORDER BY route LIMIT ?",
            (normalize_transport(transport), limit),
        ).fetchall()
    return [row["route"] for row in rows]


def replace_schedule(route: int, transport: str, stops: list[dict],
                     start_time: str = "") -> None:
    """Полностью заменяет расписание маршрута (или одного рейса, если start_time задан)."""
    transport = _check_transport(transport)
    with get_conn() as c:
        if start_time:
            c.execute(
                "DELETE FROM schedules WHERE route=? AND transport=? AND start_time=?",
                (route, transport, start_time),
            )
        else:
            c.execute("DELETE FROM schedules WHERE route=? AND transport=?", (route, transport))
        c.executemany(
            "INSERT INTO schedules (route, transport, start_time, seq, stop, time) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [(route, transport, start_time, i, s["stop"], s["time"]) for i, s in enumerate(stops)],
        )


def import_schedules(entries: list[dict], *, retired_demo: dict | None = None) -> int:
    """Атомарно заменяет все рейсы загружаемых маршрутов и удаляет известное старое демо."""
    routes = set()
    rows = []
    count = 0
    for entry in entries:
        key = (entry["route"], _check_transport(entry["transport"]))
        if key in routes:
            raise ValueError(f"Маршрут {key} повторяется в расписании.")
        routes.add(key)
        departures = entry.get("departures")
        if departures is None:
            departures = [{"start_time": "", "stops": entry["stops"]}]
        if not departures:
            raise ValueError(f"В расписании маршрута {key} нет рейсов.")
        seen_times = set()
        for departure in departures:
            start = departure["start_time"]
            stops = departure["stops"]
            if start in seen_times or not stops:
                raise ValueError(f"Пустой или повторный рейс {start!r} у маршрута {key}.")
            if start and not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", start):
                raise ValueError(f"Некорректное время отправления {start!r} у маршрута {key}.")
            seen_times.add(start)
            rows.extend((*key, start, seq, stop["stop"], stop["time"]) for seq, stop in enumerate(stops))
            count += 1

    if not rows:
        raise ValueError("Файл расписания пуст.")
    with get_conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.executemany("DELETE FROM schedules WHERE route=? AND transport=?", sorted(routes))
        connection.executemany(
            "INSERT INTO schedules (route, transport, start_time, seq, stop, time) VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
        if retired_demo:
            key = (retired_demo["route"], retired_demo["transport"])
            if key not in routes:
                where = "WHERE route=? AND transport=? AND start_time=''"
                legacy = connection.execute(f"SELECT stop, time FROM schedules {where} ORDER BY seq", key)
                if [dict(row) for row in legacy] == retired_demo["stops"]:
                    connection.execute(f"DELETE FROM schedules {where}", key)
    return count


def create_ticket(user_id: str, platform: str, text: str) -> int:
    with get_conn() as c:
        cur = c.execute(
            "INSERT INTO tickets (user_id, platform, text, status, created_at) "
            "VALUES (?, ?, ?, 'open', ?)",
            (str(user_id), platform, text, _now()),
        )
        return cur.lastrowid


def list_open_tickets() -> list[dict]:
    with get_conn() as c:
        rows = c.execute(
            "SELECT * FROM tickets WHERE status='open' ORDER BY created_at"
        ).fetchall()
    return [dict(r) for r in rows]


def close_ticket(ticket_id: int) -> bool:
    with get_conn() as c:
        cur = c.execute("UPDATE tickets SET status='closed' WHERE id=?", (ticket_id,))
        return cur.rowcount > 0


# ---------------------------------------------------------------- подписки (контракт 5)

def add_subscription(
    user_id: str, platform: str, route: int, transport: str,
    days_mask: int = 127, dates: Optional[list[str]] = None,
    *, time_from: str | None = None, time_to: str | None = None,
) -> bool:
    transport = _check_transport(transport)
    days_mask = _validate_days_mask(days_mask)
    normalized_dates = ",".join(sorted(set(dates or [])))
    time_from, time_to = validate_time_window(time_from, time_to)
    with get_conn() as c:
        cur = c.execute(
            "INSERT OR IGNORE INTO subscriptions "
            "(user_id, platform, route, transport, days_mask, dates, time_from, time_to) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (str(user_id), platform, route, transport, days_mask, normalized_dates, time_from, time_to),
        )
        if cur.rowcount == 0:
            c.execute(
                "UPDATE subscriptions SET days_mask=?, dates=?, time_from=?, time_to=? "
                "WHERE user_id=? AND platform=? AND route=? AND transport=?",
                (days_mask, normalized_dates, time_from, time_to, str(user_id), platform, route, transport),
            )
        return cur.rowcount == 1


def _validate_days_mask(days_mask: int) -> int:
    """Проверяет маску семи дней недели."""
    if not 0 <= days_mask <= 127:
        raise ValueError("Маска дней должна быть от 0 до 127")
    return days_mask


def validate_time_window(time_from: str | None, time_to: str | None) -> tuple[str | None, str | None]:
    """Проверяет границы окна поездки в формате ЧЧ:ММ."""
    if time_from is None and time_to is None:
        return None, None
    clock = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
    if not time_from or not time_to or not clock.fullmatch(time_from) or not clock.fullmatch(time_to):
        raise ValueError("Укажите начало и конец окна в формате ЧЧ:ММ.")
    if time_from == time_to:
        raise ValueError("Начало и конец окна поездки должны различаться.")
    return time_from, time_to


def set_subscription_days(
    user_id: str,
    platform: str,
    route: int,
    transport: str,
    days_mask: int,
    *, time_from: str | None = None, time_to: str | None = None,
) -> None:
    """Создаёт подписку или обновляет её дни после подтверждения пассажиром."""
    update_subscription_days(user_id, platform, [(route, transport, days_mask, time_from, time_to)])


def update_subscription_days(
    user_id: str, platform: str, entries: list[tuple[int, str, int, str | None, str | None]],
) -> None:
    """Записывает все подтверждённые настройки подписок одной транзакцией."""
    with get_conn() as connection:
        write_subscription_days(connection, user_id, platform, entries)


def write_subscription_days(
    connection: sqlite3.Connection, user_id: str, platform: str,
    entries: list[tuple[int, str, int, str | None, str | None]],
) -> None:
    values = [
        (str(user_id), platform, route, _check_transport(transport), _validate_days_mask(days_mask),
         *validate_time_window(time_from, time_to))
        for route, transport, days_mask, time_from, time_to in entries
    ]
    connection.executemany(
        "INSERT INTO subscriptions "
        "(user_id, platform, route, transport, days_mask, time_from, time_to) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(user_id, platform, route, transport) "
        "DO UPDATE SET days_mask=excluded.days_mask, "
        "time_from=COALESCE(excluded.time_from, subscriptions.time_from), "
        "time_to=COALESCE(excluded.time_to, subscriptions.time_to)",
        values,
    )


def remove_subscription(
    user_id: str, platform: str, route: int, *, transport: str | None = None
) -> bool:
    query = "DELETE FROM subscriptions WHERE user_id=? AND platform=? AND route=?"
    params = (str(user_id), platform, route)
    if transport is not None:
        query += " AND transport=?"
        params += (_check_transport(transport),)
    with get_conn() as c:
        return c.execute(query, params).rowcount > 0


def remove_all_subscriptions(user_id: str, platform: str) -> int:
    with get_conn() as c:
        cursor = c.execute(
            "DELETE FROM subscriptions WHERE user_id=? AND platform=?",
            (str(user_id), platform),
        )
        return cursor.rowcount


def replace_subscriptions(
    user_id: str, platform: str, subscriptions: list[dict]
) -> None:
    if not subscriptions:
        raise ValueError("Нельзя заменить подписки пустым списком")
    values = []
    for subscription in subscriptions:
        route = subscription["route"]
        if not isinstance(route, int) or route <= 0:
            raise ValueError("Номер маршрута должен быть положительным")
        transport = _check_transport(subscription["transport"])
        days_mask = subscription["days_mask"]
        if not 0 <= days_mask <= 127:
            raise ValueError("Маска дней должна быть от 0 до 127")
        dates = sorted({datetime.fromisoformat(value).date().isoformat()
                        for value in subscription["dates"]})
        if not days_mask and not dates:
            raise ValueError("Подписка должна содержать дни недели или будущие даты")
        time_from, time_to = validate_time_window(subscription.get("time_from"), subscription.get("time_to"))
        values.append((str(user_id), platform, route, transport, days_mask, ",".join(dates), time_from, time_to))

    with get_conn() as c:
        c.execute(
            "DELETE FROM subscriptions WHERE user_id=? AND platform=?",
            (str(user_id), platform),
        )
        c.executemany(
            "INSERT INTO subscriptions "
            "(user_id, platform, route, transport, days_mask, dates, time_from, time_to) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            values,
        )


def list_subscriptions(user_id: str, platform: str) -> list[Subscription]:
    with get_conn() as c:
        rows = c.execute(
            "SELECT * FROM subscriptions WHERE user_id=? AND platform=? ORDER BY route, transport",
            (str(user_id), platform),
        ).fetchall()
    return [_row_to_subscription(row) for row in rows]


def get_subscribers_for_route(
    route: int, transport: str, weekday: int | None = None
) -> list[Subscription]:
    """Все подписчики маршрута. Нужна для notifier.py (Человек 3)."""
    transport = normalize_transport(transport)
    query = "SELECT * FROM subscriptions WHERE route=? AND transport=?"
    params: tuple[object, ...] = (route, transport)
    if weekday is not None:
        if not 0 <= weekday <= 6:
            raise ValueError("День недели должен быть в диапазоне 0..6.")
        query += " AND (days_mask & ?) != 0"
        params += (1 << weekday,)
    with get_conn() as c:
        rows = c.execute(query, params).fetchall()
    return [_row_to_subscription(row) for row in rows]


def _row_to_subscription(row: sqlite3.Row) -> Subscription:
    return Subscription(
        user_id=row["user_id"], platform=row["platform"], route=row["route"],
        transport=row["transport"], days_mask=row["days_mask"],
        dates=[value for value in row["dates"].split(",") if value],
        time_from=row["time_from"], time_to=row["time_to"],
    )


# ---------------------------------------------------------------- логи диалогов (для оценки качества)

def log_dialog(user_id: str, platform: str, question: str, answer: str,
               escalated: bool = False) -> int:
    with get_conn() as c:
        cur = c.execute(
            "INSERT INTO dialogs (user_id, platform, question, answer, escalated, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (str(user_id), platform, question, answer, int(escalated), _now()),
        )
        return cur.lastrowid


def set_rating(
    dialog_id: int, rating: int, *, passenger: tuple[str, str] | None = None
) -> bool:
    if not 1 <= rating <= 5:
        raise ValueError("Оценка должна быть от 1 до 5")
    query = "UPDATE dialogs SET rating=? WHERE id=?"
    params: tuple[int | str, ...] = (rating, dialog_id)
    if passenger is not None:
        query += " AND user_id=? AND platform=?"
        params += passenger
    with get_conn() as c:
        return c.execute(query, params).rowcount > 0


def get_dialogs(limit: int = 100) -> list[dict]:
    with get_conn() as c:
        rows = c.execute(
            "SELECT * FROM dialogs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]
