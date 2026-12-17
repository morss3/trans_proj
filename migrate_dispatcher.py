"""Однократный импорт из прежней локальной панели, без рассылок."""
import sqlite3
from contextlib import closing
from pathlib import Path

import db


def migrate(source: Path) -> int:
    if source.resolve() == db.db_path().resolve():
        raise ValueError("Источник и приёмник совпадают")
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as old:
        old.row_factory = sqlite3.Row
        rows = old.execute("SELECT * FROM incidents ORDER BY id").fetchall()
    count = 0
    with db.get_conn() as dest:
        dest.execute("BEGIN IMMEDIATE")
        for row in rows:
            token = row["request_id"] or f"legacy:{row['id']}:{row['start_time']}"
            if dest.execute("SELECT 1 FROM incidents WHERE request_id=?", (token,)).fetchone():
                continue
            occupied = dest.execute("SELECT 1 FROM incidents WHERE id=?", (row["id"],)).fetchone()
            dest.execute("""INSERT INTO incidents
                (id,route,transport,reason,status,start_time,expected_end_time,
                 dispatcher_id,request_id,resolved_at,resolved_by)
                VALUES (:id,:route,:transport,:reason,:status,:start_time,:expected_end_time,
                        :dispatcher_id,:request_id,:resolved_at,:resolved_by)""",
                dict(row) | {"id": None if occupied else row["id"], "request_id": token})
            count += 1
    return count


if __name__ == "__main__":
    print("Импортировано:", migrate(db.ROOT / "incidents.db"))
