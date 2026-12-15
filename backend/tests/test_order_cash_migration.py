"""历史收退款原始金额与新流水的版本约束。"""
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError


def test_cash_adjustment_migration_preserves_original_receipts(monkeypatch: pytest.MonkeyPatch) -> None:
    migration = ScriptDirectory(str(Path(__file__).parents[1] / "alembic")).get_revision("d47e2b3c4f03").module
    with create_engine("sqlite://").begin() as db:
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(db)))
        for table in ("payment_collections", "refunds"):
            db.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, order_id INTEGER, amount NUMERIC)"))
            db.execute(text(f"INSERT INTO {table} VALUES (1, 1, 10), (2, 1, 12)"))
        migration.upgrade()
        db.execute(text("UPDATE payment_collections SET request_id='test' WHERE id=1"))
        with pytest.raises(IntegrityError):
            db.execute(text("UPDATE payment_collections SET request_id='test' WHERE id=2"))
        insert = text(
            "INSERT INTO order_cash_adjustments (payment_id, refund_id, version, amount_before, amount_after, reason, operator_id)"
            " VALUES (1, :refund_id, 1, 10, 9, '测试更正', 1)"
        )
        with pytest.raises(IntegrityError):
            db.execute(insert, {"refund_id": 2})
        db.execute(insert, {"refund_id": None})
        with pytest.raises(IntegrityError):
            db.execute(insert, {"refund_id": None})
        migration.downgrade()
        assert not inspect(db).has_table("order_cash_adjustments")
        for table in ("payment_collections", "refunds"):
            assert db.scalar(text(f"SELECT sum(amount) FROM {table}")) == 22
            assert {col["name"] for col in inspect(db).get_columns(table)} == {"id", "order_id", "amount"}
