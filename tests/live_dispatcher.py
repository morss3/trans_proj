"""Manual DeepSeek check. Run from project root with PYTHONPATH=. """
import os
from event_parser import process_event, ParserUnavailable

os.environ["DISPATCHER_ROUTES"] = '{"tram":[5,12],"bus":[10],"trolleybus":[7]}'
for text in [
    "ДТП на Ленина, трамвай 5 стоит с 14:30 до 15:10",
    "Маршрут 5 стоит из-за аварии",
    "Трамвай 999 стоит из-за ДТП",
    "Автобус 10 сломался с 23:50 на полчаса",
    "Трамваи 5 и 12 задерживаются из-за ремонта",
    "Сегодня хорошая погода",
    "Троллейбус стоит из-за обрыва провода, движение восстановят через 20 минут",
]:
    print(text, flush=True)
    try:
        print(process_event(text, "test"), flush=True)
    except ValueError as exc:
        print(str(exc), flush=True)
    except ParserUnavailable as exc:
        print(str(exc), type(exc.__cause__).__name__, getattr(exc.__cause__, "status_code", None))
        break
