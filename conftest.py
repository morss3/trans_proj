import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    """Каждый тест работает с чистой временной БД, боевой файл data/mut.db не трогаем."""
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
