import pytest

from rollcall.storage import Store


@pytest.fixture(autouse=True)
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "data" / "rollcall.db"
    monkeypatch.setenv("ROLLCALL_DB", str(path))
    return path


@pytest.fixture
def store(db_path):
    return Store(db_path)
