from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.auth import get_current_user
from app.database import Base, get_db
from app.main import app
from app.models import User, UserRole
from app.services import personal_tasks


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(personal_tasks, "today", lambda: date(2026, 12, 17))
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine, autoflush=False) as db:
        user = User(username="test", password_hash="unused", role=UserRole.admin)
        db.add(user)
        db.commit()
        monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
        monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
        yield TestClient(app)
    engine.dispose()


def payload(**changes):
    return dict(title="测试", publication="general", urgent=False, frequency="once",
                due="2026-12-17", request_id=str(uuid4())) | changes


def test_owner_version_and_retry(client, monkeypatch):
    data = payload()
    result = client.post("/api/tasks", json=data).json()
    assert client.post("/api/tasks", json=data).json() == result
    assert client.post("/api/tasks", json=payload(title=" ")).status_code == 422
    path = f"/api/tasks/{result['id']}"
    data.pop("request_id")
    edit = dict(data, title="新事项", version=result["version"])
    assert client.put(path, json=edit).json()["title"] == "新事项"
    assert client.put(path, json=edit).status_code == 409
    other = User(id=2, role=UserRole.admin)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: other)
    assert client.get("/api/tasks").json()["total"] == 0
    assert client.put(path, json=edit).status_code == 404
    for role in (UserRole.operator, UserRole.viewer):
        other.role = role
        assert client.post("/api/tasks", json=payload()).status_code == 403
        assert client.post("/api/tasks/refresh").status_code == 403


def test_filter_order_and_refresh(client):
    for data in (payload(), payload(urgent=True, due="2026-12-20"),
                 payload(frequency="daily", due="2026-12-15", publication="cbj")):
        assert client.post("/api/tasks", json=data).status_code == 200
    assert client.get("/api/tasks/summary").json()["more"]
    for _ in range(2):
        assert client.post("/api/tasks/refresh").json()["pending"] == 5
    rows = client.get("/api/tasks?page_size=3").json()["rows"]
    assert [row["due"] for row in rows] == ["2026-12-15", "2026-12-16", "2026-12-20"]
    assert client.get("/api/tasks?view=today&publication=cbj").json()["total"] == 3
    assert client.get("/api/tasks?view=recurring").json()["total"] == 1


@pytest.mark.parametrize("year,end", [(2027, 28), (2028, 29)])
def test_print_restore(client, year, end):
    task = client.post("/api/tasks", json=payload(frequency="print", due=f"{year-1}-12-01")).json()
    assert task["publication"] == "bmr" and task["due"].endswith("-12-31")
    for done in (True, False, True):
        task = client.put(f"/api/tasks/{task['id']}/state",
                          json=dict(version=task["version"], done=done)).json()
    result = client.get("/api/tasks").json()
    assert result["total"] == 1 and result["rows"][0]["due"] == f"{year}-02-{end}"
    assert client.get("/api/tasks?view=done").json()["total"] == 1


def test_repeating_task_cannot_create_an_unreadable_successor(client):
    response = client.post("/api/tasks", json=payload(frequency="weekly", due="9998-12-31"))
    task = response.json()
    result = client.put(f"/api/tasks/{task['id']}/state", json={"version": task["version"], "done": True})
    assert result.status_code == 409
    assert client.get("/api/tasks").json()["rows"] == [task]


def test_undated_task_is_visible_without_deadline_or_reminder(client):
    data = payload(due=None)
    response = client.post("/api/tasks", json=data)
    assert response.status_code == 200
    task = response.json()
    assert task["due"] is None
    assert client.post("/api/tasks", json=data).json() == task
    assert client.post("/api/tasks", json=payload(frequency="weekly", due=None)).status_code == 422
    dated = client.post("/api/tasks", json=payload(due="2027-01-01")).json()
    assert client.get("/api/tasks").json()["rows"] == [dated, task]
    for view in ("today", "recurring"):
        assert client.get("/api/tasks", params={"view": view}).json()["total"] == 0
    summary = client.post("/api/tasks/refresh").json()
    assert summary["pending"] == 2 and summary["undated"] == 1 and not summary["more"]
    path = f"/api/tasks/{task['id']}"
    for done in (True, False):
        task = client.put(path + "/state", json=dict(version=task["version"], done=done)).json()
        assert task["due"] is None and task["done"] is done
    data.pop("request_id")
    invalid = dict(data, frequency="monthly", version=task["version"])
    assert client.put(path, json=invalid).status_code == 422
    for due in ("2026-12-17", None):
        task = client.put(path, json=dict(data, due=due, version=task["version"])).json()
        assert task["due"] == due
        assert client.get("/api/tasks?view=today").json()["total"] == int(due is not None)


def test_task_migration(monkeypatch):
    migration = ScriptDirectory(str(Path(__file__).parents[1] / "alembic")).get_revision("f691e5ac2801").module
    with create_engine("sqlite://").begin() as db:
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(db)))
        migration.upgrade()
        assert inspect(db).has_table("personal_tasks")
        migration.downgrade()
        assert not inspect(db).has_table("personal_tasks")


def test_optional_due_migration_preserves_dated_tasks(monkeypatch):
    scripts = ScriptDirectory(str(Path(__file__).parents[1] / "alembic"))
    original = scripts.get_revision("f691e5ac2801").module
    optional = scripts.get_revision("a173c0b68f42").module
    with create_engine("sqlite://").begin() as db:
        ops = Operations(MigrationContext.configure(db))
        for module in (original, optional):
            monkeypatch.setattr(module, "op", ops)
        db.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
        original.upgrade()
        db.execute(text("INSERT INTO personal_tasks VALUES "
                        "(1, 1, 'sample', 'test', 'general', '2026-12-17', 0, 'once', 0, 1)"))
        optional.upgrade()
        assert db.scalar(text("SELECT due FROM personal_tasks")) == "2026-12-17"
        db.execute(text("UPDATE personal_tasks SET due = NULL"))
        with pytest.raises(RuntimeError, match="无截止"):
            optional.downgrade()
        db.execute(text("UPDATE personal_tasks SET due = '2027-01-01'"))
        optional.downgrade()
        assert db.scalar(text("SELECT due FROM personal_tasks")) == "2027-01-01"
        assert not next(c["nullable"] for c in inspect(db).get_columns("personal_tasks") if c["name"] == "due")
