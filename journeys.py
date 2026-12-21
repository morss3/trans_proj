"""Сохранённые поездки и проверка объездов по направленным рейсам SQLite."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from itertools import groupby

import db
from contract import Incident
from incidents import LABELS
from subscription_days import describe

COMMANDS = ("trip", "trips", "trip_remove")
HORIZON = timedelta(hours=2)
TRANSFER = timedelta(minutes=5)
DAY = timedelta(days=1)
HELP = (
    "Сохрани ежедневную поездку по расписанию. Формат:\n"
    "/trip автобус 74 | Дворец водных видов спорта | Улица Четаева | 13:55\n\n"
    "Укажи вид транспорта, номер, две остановки и время отправления по Москве. "
    "Посмотреть поездки — /trips. Удалить поездку — /trip_remove номер."
)


class SegmentError(ValueError):
    pass


class JourneyError(ValueError):
    pass


def stop_key(name):
    normalized = name.casefold().replace("ё", "е").translate(str.maketrans("", "", "\"«»“”"))
    return " ".join(normalized.split()).replace(". ", ".")


@dataclass(frozen=True)
class Leg:
    transport: str
    route: int
    run: tuple
    origin: str
    destination: str
    departure: datetime
    arrival: datetime


def _timetable(connection, route=None, transport=None):
    query = "SELECT route,transport,start_time,seq,stop,time FROM schedules WHERE start_time<>''"
    args = ()
    if route is not None:
        query += " AND route=? AND transport=?"
        args = (route, transport)
    rows = connection.execute(query + " ORDER BY transport,route,start_time,seq", args)
    return {
        run: [(row["stop"], time.fromisoformat(row["time"])) for row in group]
        for run, group in groupby(rows, key=lambda row: (row["transport"], row["route"], row["start_time"]))
    }


def _segment(block_from, block_to):
    return stop_key(block_from or ""), stop_key(block_to or "")


def _edges(stops):
    return zip(stops, stops[1:])


def _span(stops, block_from, block_to):
    """Соседние пары остановок, которые входят в участок от block_from до block_to."""
    names = [stop_key(name) for name, _ in stops]
    start_key, end_key = _segment(block_from, block_to)
    try:
        start = names.index(start_key)
        end = names.index(end_key, start + 1)
    except ValueError:
        return []
    return list(zip(names[start:end], names[start + 1:end + 1]))


def scheduled_segments():
    with db.get_conn() as connection:
        timetable = _timetable(connection)
    segments = defaultdict(dict)
    for (transport, route, _), stops in timetable.items():
        for (origin, _), (destination, _) in _edges(stops):
            key = _segment(origin, destination)
            if key[0] != key[1]:
                segments[transport, route][key] = (origin, destination)
    return {route: list(edges.values()) for route, edges in segments.items()}


def scheduled_paths():
    """Все направленные пары остановок одного рейса, включая участки с промежуточными остановками."""
    with db.get_conn() as connection:
        timetable = _timetable(connection)
    paths = defaultdict(dict)
    for (transport, route, _), stops in timetable.items():
        for index, (origin, _) in enumerate(stops[:-1]):
            for destination, _ in stops[index + 1:]:
                key = _segment(origin, destination)
                if key[0] != key[1]:
                    paths[transport, route][key] = (origin, destination)
    return {route: list(pairs.values()) for route, pairs in paths.items()}


def _canonical(stops, block_from, block_to):
    names = {stop_key(name): name for name, _ in stops}
    start_key, end_key = _segment(block_from, block_to)
    return names[start_key], names[end_key]


def validate_segment(connection, transport, route, block_from, block_to):
    segment = _segment(block_from, block_to)
    if not all(segment) or segment[0] == segment[1]:
        raise SegmentError("Укажите две разные остановки в направлении перекрытия.")
    for stops in _timetable(connection, route, transport).values():
        if _span(stops, block_from, block_to):
            return _canonical(stops, block_from, block_to)
    raise SegmentError("В расписании выбранного маршрута этот участок не найден. Проверьте остановки и направление.")


def segments_overlap(connection, transport, route, first_from, first_to, second_from, second_to):
    """Проверяет, есть ли у двух участков общая соседняя пара в рейсах маршрута."""
    for stops in _timetable(connection, route, transport).values():
        first = set(_span(stops, first_from, first_to))
        second = set(_span(stops, second_from, second_to))
        if first & second:
            return True
    return False


def segment_routes(item):
    with db.get_conn() as connection:
        timetable = _timetable(connection)
    return sorted({
        (transport, route)
        for (transport, route, _), stops in timetable.items()
        if _span(stops, item.block_from, item.block_to)
    })


def _runs(timetable, days):
    for day in days:
        for run, stops in timetable.items():
            ordered = []
            offset = 0
            previous = time.min
            for name, departure in stops:
                if departure < previous:
                    offset += 1
                ordered.append((name, datetime.combine(day + offset * DAY, departure)))
                previous = departure
            yield (*run, day), ordered


def _blocked(run, origin, destination, departures, arrivals, incidents, stops=None):
    transport, route = run[:2]
    segment = _segment(origin, destination)
    for item in incidents:
        if arrivals <= item.start_time or (item.expected_end_time and departures >= item.expected_end_time):
            continue
        if item.block_from:
            if stops is not None:
                if segment in _span(stops, item.block_from, item.block_to):
                    return True
            elif segment == _segment(item.block_from, item.block_to):
                return True
        elif (transport, route) == (item.transport, item.route):
            return True
    return False


def _legs(runs, origins, earliest, latest, incidents=(), *, service=None, destinations=None, depart_by=None):
    depart_by = latest if depart_by is None else depart_by
    for run, stops in runs:
        transport, route = run[:2]
        if service and (transport, route) != service:
            continue
        for index, (name, departure) in enumerate(stops[:-1]):
            if stop_key(name) not in origins or not earliest <= departure <= depart_by:
                continue
            previous, at = name, departure
            for stop, arrival in stops[index + 1:]:
                if arrival > latest or _blocked(run, previous, stop, at, arrival, incidents, stops):
                    break
                if destinations is None or stop_key(stop) in destinations:
                    yield Leg(transport, route, run, name, stop, departure, arrival)
                    if destinations is not None:
                        break
                previous, at = stop, arrival


def _find_trip(runs, origins, destinations, earliest, latest, incidents=(), *, service=None, depart_by=None):
    best = None
    best_key = None
    for first in _legs(runs, origins, earliest, latest, incidents, service=service, depart_by=depart_by):
        if first.arrival > first.departure + HORIZON:
            continue
        if stop_key(first.origin) != stop_key(first.destination) and stop_key(first.destination) in destinations:
            candidates = ((first,),)
        else:
            candidates = (
                (first, second)
                for second in _legs(runs, {stop_key(first.destination)}, first.arrival + TRANSFER,
                                    min(latest, first.departure + HORIZON), incidents, destinations=destinations)
                if second.run != first.run and stop_key(second.destination) != stop_key(first.origin)
            )
        for trip in candidates:
            key = (trip[-1].arrival, len(trip), latest - trip[0].departure)
            if best_key is None or key < best_key:
                best_key, best = key, trip
    return best


def plan_commute(origins, destinations, time_from, time_to, *, day: date, excluded=(), service=None):
    """Ищет поездку с отправлением в заданном окне и максимум одной пересадкой."""
    with db.get_conn() as connection:
        timetable = _timetable(connection)
    allowed = {run: stops for run, stops in timetable.items() if run[0] not in excluded}
    earliest = datetime.combine(day, time.fromisoformat(time_from) if time_from else time.min)
    latest_departure = datetime.combine(day, time.fromisoformat(time_to) if time_to else time.max)
    if latest_departure < earliest:
        latest_departure += DAY
    runs = list(_runs(allowed, [day - DAY, day, day + DAY]))
    return _find_trip(runs, set(map(stop_key, origins)), set(map(stop_key, destinations)),
                      earliest, latest_departure + HORIZON, service=service, depart_by=latest_departure)


def _affected(runs, trip, item):
    for run, stops in runs:
        if run != trip.run:
            continue
        for (a, dep), (b, arr) in _edges(stops):
            if trip.departure <= dep < trip.arrival and _blocked(run, a, b, dep, arr, [item], stops):
                return True
    return False


def describe_legs(legs):
    lines = []
    for index, leg in enumerate(legs):
        if index:
            wait = int((leg.departure - legs[index - 1].arrival).total_seconds() // 60)
            lines.append(f"Пересадка на остановке «{leg.origin}» · {wait} мин.")
        lines.append(
            f"{LABELS[leg.transport]} №{leg.route}: "
            f"{leg.departure:%H:%M} {leg.origin} → {leg.arrival:%H:%M} {leg.destination}"
        )
    return "\n".join(lines)


def _message(journey, trip, alternative, item):
    text = (
        f"⚠️ Сбой затронет твою поездку {trip.departure:%d.%m %H:%M} МСК.\n"
        f"{journey['origin']} → {journey['destination']} · "
        f"{LABELS[journey['transport']]} №{journey['route']}\n"
        f"Перекрыт участок {item.block_from} → {item.block_to}. {item.reason}"
    )
    if not alternative:
        return text + "\n\nПо загруженному расписанию объезд с одной пересадкой или без неё не найден."
    arrival = alternative[-1].arrival
    duration = int((arrival - alternative[0].departure).total_seconds() // 60)
    change = int((arrival - trip.arrival).total_seconds() // 60)
    arrival_note = f" Прибытие на {abs(change)} мин {'позже' if change > 0 else 'раньше'} обычного." if change else ""
    return (
        text + "\n\n🧭 Объезд по загруженному расписанию (МСК)\n" + describe_legs(alternative)
        + f"\nВ пути {duration} мин.{arrival_note}"
    )


def record_impacts(connection, item: Incident, now: datetime):
    """Фиксирует оценку вместе с подтверждением инцидента."""
    end = min(item.expected_end_time or max(now, item.start_time) + HORIZON, now + DAY)
    if end <= now or item.start_time >= end:
        return
    timetable = _timetable(connection)
    days = [now.date() - DAY, now.date(), now.date() + DAY, now.date() + 2 * DAY]
    runs = list(_runs(timetable, days))
    active = [db._row_to_incident(row) for row in connection.execute(
        "SELECT * FROM incidents WHERE status='active'"
    )]
    for entry in connection.execute("SELECT * FROM passenger_journeys ORDER BY id"):
        departure = time.fromisoformat(entry["departure"])
        origin, destination = _segment(entry["origin"], entry["destination"])
        for day in days[1:3]:
            if not entry["days_mask"] & (1 << day.weekday()):
                continue
            usual = datetime.combine(day, departure)
            trial = _legs(runs, {origin}, usual, usual + HORIZON, service=(entry["transport"], entry["route"]),
                          destinations={destination})
            trip = min(trial, key=lambda leg: (leg.departure, leg.arrival), default=None)
            if not trip or not now <= trip.departure < end or not _affected(runs, trip, item):
                continue
            alternative = _find_trip(runs, {origin}, {destination}, max(usual, now), max(usual, now) + HORIZON, active)
            connection.execute(
                "INSERT INTO journey_impacts (incident_id,journey_id,departure,platform,user_id,message,has_alternative) "
                "VALUES (?,?,?,?,?,?,?)",
                (item.id, entry["id"], trip.departure.isoformat(), entry["platform"], entry["user_id"],
                 _message(entry, trip, alternative, item), bool(alternative)),
            )


def save_journey(user_id, platform, transport, route, origin, destination, departure):
    with db.get_conn() as connection:
        origin, destination = store_journey(connection, user_id, platform, transport, route, origin,
                                            destination, departure)
    return f"Поездка сохранена · {departure} МСК\n{origin} → {destination}.\nМои поездки — /trips."


def store_journey(connection, user_id, platform, transport, route, origin, destination, departure,
                  *, days_mask=127, exact_departure=False):
    """Записывает поездку в текущей транзакции после проверки расписания."""
    transport = db.normalize_transport(transport)
    try:
        valid_time = len(departure) == 5 and time.fromisoformat(departure).strftime("%H:%M") == departure
    except ValueError:
        valid_time = False
    if not valid_time:
        raise JourneyError("Укажи время в формате ЧЧ:ММ.")
    keys = _segment(origin, destination)
    if not all(keys) or keys[0] == keys[1]:
        raise JourneyError("Укажи две разные остановки.")
    if not 0 < route <= 2147483647:
        raise JourneyError("Укажи номер маршрута.")
    for stops in _timetable(connection, route, transport).values():
        seen = None
        for name, scheduled_at in stops:
            if stop_key(name) == keys[0] and (not exact_departure or scheduled_at.strftime("%H:%M") == departure):
                seen = name
            if seen and stop_key(name) == keys[1]:
                connection.execute(
                    "INSERT INTO passenger_journeys "
                    "(user_id,platform,transport,route,origin,destination,departure,days_mask) VALUES (?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(user_id,platform,transport,route,origin,destination,departure) "
                    "DO UPDATE SET days_mask=excluded.days_mask",
                    (str(user_id), platform, transport, route, seen, name, departure, db._validate_days_mask(days_mask)),
                )
                return seen, name
    raise JourneyError("Этот маршрут не проходит через указанные остановки в таком порядке по загруженному расписанию.")


def reply_to_command(user_id, platform, text):
    parts = text.strip().split(maxsplit=1)
    if not parts:
        return None
    command, *args = parts
    command = command.partition("@")[0].casefold()
    argument = args[0] if args else ""
    if command == "/trip":
        if not argument:
            return HELP
        try:
            service, origin, destination, departure = [part.strip() for part in argument.split("|")]
            transport, route = service.split()
            if len(route) > 10:
                return HELP
            return save_journey(user_id, platform, transport, int(route), origin, destination, departure)
        except JourneyError as exc:
            return f"{exc}\n\n{HELP}"
        except ValueError:
            return HELP
    if command == "/trips":
        with db.get_conn() as connection:
            entries = connection.execute(
                "SELECT * FROM passenger_journeys WHERE user_id=? AND platform=? ORDER BY id DESC LIMIT 10",
                (str(user_id), platform),
            ).fetchall()
        if not entries:
            return "Сохранённых поездок пока нет. Добавить поездку — /trip."
        lines = [
            f"№{row['id']} · {row['departure']} МСК · {describe(row['route'], row['transport'], row['days_mask'], [])}\n"
            f"{row['origin']} → {row['destination']}"
            for row in entries
        ]
        return "Мои поездки\n\n" + "\n\n".join(lines) + "\n\nУдалить поездку — /trip_remove номер."
    if command == "/trip_remove":
        if not argument.isdecimal() or len(argument) > 18:
            return "Укажи номер поездки: /trip_remove номер. Посмотреть номера — /trips."
        with db.get_conn() as connection:
            deleted = connection.execute(
                "DELETE FROM passenger_journeys WHERE id=? AND user_id=? AND platform=?",
                (int(argument), str(user_id), platform),
            ).rowcount
        return "Поездка удалена." if deleted else "Поездка с таким номером не найдена."
    return None


def notifications(item):
    """В одно сообщение собираются все затронутые поездки пассажира."""
    with db.get_conn() as connection:
        rows = connection.execute(
            "SELECT platform,user_id,message FROM journey_impacts WHERE incident_id=? "
            "AND notified=0 ORDER BY departure,journey_id", (item.id,),
        ).fetchall()
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["platform"], row["user_id"]].append(row["message"])
    return {key: "\n\n".join(dict.fromkeys(messages)) for key, messages in grouped.items()}


def claim_recovery_notifications(item):
    """Резервирует по одному уведомлению о восстановлении для каждого получателя."""
    with db.get_conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        recipients = connection.execute(
            "SELECT DISTINCT platform,user_id FROM journey_impacts WHERE incident_id=? "
            "AND notified=1 AND recovery_claimed=0",
            (item.id,),
        ).fetchall()
        connection.execute(
            "UPDATE journey_impacts SET recovery_claimed=1 WHERE incident_id=? AND notified=1", (item.id,),
        )
    message = f"✅ Движение на участке {item.block_from} → {item.block_to} восстановлено."
    return {(row["platform"], row["user_id"]): message for row in recipients}


def mark_notified(incident_id, recipients):
    with db.get_conn() as connection:
        connection.executemany(
            "UPDATE journey_impacts SET notified=1 WHERE incident_id=? AND platform=? AND user_id=?",
            [(incident_id, *recipient) for recipient in recipients],
        )
        return connection.execute("SELECT status FROM incidents WHERE id=?", (incident_id,)).fetchone()[0]


def impact_summary(incident_id):
    with db.get_conn() as connection:
        people = connection.execute(
            "SELECT COUNT(*),COALESCE(SUM(alternative),0),COALESCE(SUM(notified),0) FROM "
            "(SELECT MAX(has_alternative) AS alternative,MAX(notified) AS notified FROM journey_impacts "
            "WHERE incident_id=? GROUP BY platform,user_id)", (incident_id,),
        ).fetchone()
        trips = connection.execute(
            "SELECT COUNT(*),COALESCE(SUM(has_alternative),0) FROM journey_impacts WHERE incident_id=?",
            (incident_id,),
        ).fetchone()
    return dict(passengers=people[0], passengers_with_detour=people[1], notified=people[2],
                trips=trips[0], trips_with_detour=trips[1])
