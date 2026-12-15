"""刊期结构补齐在旧结构、部分已补和完整 ORM 库上的兼容性。"""
from datetime import date
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

from app.models import Issue, PublicationSchedule, ReportRevision, TempPrintDetail, User


@pytest.fixture
def env(monkeypatch):
    versions = ScriptDirectory(str(Path(__file__).parents[1] / "alembic"))
    migration = versions.get_revision("92fa84d6cb31").module
    assert migration.down_revision == "f2a4b6c8d0e3"
    with sa.create_engine("sqlite://").begin() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
        yield migration, connection


@pytest.mark.parametrize("existing", [None, ReportRevision, TempPrintDetail])
def test_repairs_legacy_schema_and_resumes_partial_ddl(env, existing):
    migration, connection = env
    connection.exec_driver_sql("CREATE TABLE users (id INTEGER PRIMARY KEY)")
    connection.exec_driver_sql("INSERT INTO users VALUES (1)")
    connection.exec_driver_sql("""
        CREATE TABLE issues (
          id INTEGER PRIMARY KEY, issue_number INTEGER NOT NULL UNIQUE,
          publish_date DATE NOT NULL, status TEXT NOT NULL, notes TEXT, created_at DATETIME, updated_at DATETIME)
    """)
    connection.exec_driver_sql("""
        INSERT INTO issues (id, issue_number, publish_date, status, notes)
        VALUES (1, 101, '2026-01-05', 'confirmed', '原记录')
    """)
    connection.exec_driver_sql("""
        CREATE TABLE publication_schedule (
          id INTEGER PRIMARY KEY, year INTEGER NOT NULL, issue_number INTEGER NOT NULL,
          publish_date DATE NOT NULL, is_suspended BOOLEAN NOT NULL, page_count INTEGER,
          UNIQUE(year, issue_number))
    """)
    connection.exec_driver_sql("INSERT INTO publication_schedule VALUES (1, 2026, 101, '2026-01-05', 0, 32)")
    if existing:
        existing.__table__.create(connection)

    migration.upgrade()
    inspector = sa.inspect(connection)
    for model in (Issue, PublicationSchedule, ReportRevision, TempPrintDetail):
        table = model.__table__
        columns = {column["name"]: column for column in inspector.get_columns(table.name)}
        assert columns.keys() == set(table.columns.keys())
        for column in table.columns:
            if not column.primary_key:
                assert columns[column.name]["nullable"] == column.nullable
    assert connection.execute(sa.select(Issue.page_count, Issue.notes)).one() == (24, "原记录")
    assert connection.execute(sa.select(PublicationSchedule.issue_number, PublicationSchedule.page_count)).one() == (101, 32)
    assert ["year", "issue_number"] in [
        key["column_names"] for key in inspector.get_unique_constraints("publication_schedule")
    ]
    assert {key["referred_table"] for key in inspector.get_foreign_keys("report_revisions")} == {"users", "issues"}
    temp_key, = inspector.get_foreign_keys("temp_print_details")
    assert temp_key["referred_table"] == "issues" and temp_key["options"]["ondelete"] == "CASCADE"

    connection.execute(sa.insert(PublicationSchedule), [
        dict(year=2026, issue_number=None, publish_date=date(2026, 1, day), is_suspended=True)
        for day in (12, 19)
    ])
    connection.execute(sa.insert(Issue).values(issue_number=102, publish_date=date(2026, 1, 26), page_count=40))
    connection.execute(sa.insert(ReportRevision).values(issue_id=1, operator_id=1, changes_json={"old": 8}))
    connection.execute(sa.insert(TempPrintDetail).values(issue_id=1, department="合成部门", quantity=6, self_quantity=2))

    migration.upgrade()
    migration.downgrade()
    assert connection.scalars(sa.select(Issue.page_count).order_by(Issue.id)).all() == [24, 40]
    assert connection.scalars(sa.select(PublicationSchedule.issue_number).order_by(PublicationSchedule.id)).all() == [
        101, None, None,
    ]
    assert connection.execute(sa.select(TempPrintDetail.quantity, TempPrintDetail.self_quantity)).one() == (6, 2)
    assert connection.scalar(sa.select(ReportRevision.changes_json)) == {"old": 8}
    assert connection.scalar(sa.select(ReportRevision.revoked_at)) is not None
    migration.upgrade()
    assert connection.scalar(sa.select(ReportRevision.revision_number)) == 1


def test_complete_orm_schema_is_read_only_during_upgrade_and_downgrade(env):
    migration, connection = env
    for model in (User, Issue, PublicationSchedule, ReportRevision, TempPrintDetail):
        model.__table__.create(connection)
    connection.execute(sa.insert(Issue).values(issue_number=103, publish_date=date(2026, 2, 2), page_count=48))
    statements = []
    sa.event.listen(connection, "before_cursor_execute", lambda *args: statements.append(args[2]))
    migration.upgrade()
    migration.downgrade()
    assert statements and all(sql.startswith(("PRAGMA", "SELECT")) for sql in statements)
    assert connection.scalar(sa.select(Issue.page_count)) == 48
    assert ["year", "publish_date"] in [
        key["column_names"] for key in sa.inspect(connection).get_unique_constraints("publication_schedule")
    ]
