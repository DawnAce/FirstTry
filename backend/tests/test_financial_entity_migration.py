"""历史订单、已改名渠道和无映射渠道均可原位升级与回退。"""

from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text


def test_backfill_and_downgrade_preserve_financial_history(monkeypatch):
    migration = ScriptDirectory(str(Path(__file__).parents[1] / "alembic")).get_revision("f2a4b6c8d0e3").module
    with create_engine("sqlite://").begin() as connection:
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
        for statement in (
            "CREATE TABLE partners (id INTEGER PRIMARY KEY, name TEXT)",
            "CREATE TABLE channel_demand_profiles (partner_id INTEGER, category TEXT)",
            "INSERT INTO partners VALUES (1,'渠道已改名'), (2,'中通'), (3,'合成渠道'), (4,'广州日报')",
            "INSERT INTO channel_demand_profiles VALUES (1,'postal')",
            "CREATE TABLE orders (id INTEGER PRIMARY KEY, payment_method TEXT, source_platform TEXT, source_store TEXT)",
            "INSERT INTO orders VALUES (1,NULL,'CBJ小程序',NULL), (2,NULL,'淘宝',NULL),"
            "(3,'corporate_transfer','微信小程序','CBJ+'), (4,NULL,'淘宝',NULL)",
            "CREATE TABLE payment_collections (order_id INTEGER, method TEXT, amount NUMERIC)",
            "INSERT INTO payment_collections VALUES (4,'对公转账',120)",
        ):
            connection.execute(text(statement))
        for table in ("contracts", "channel_settlements", "channel_return_receipts"):
            connection.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, partner_id INTEGER)"))
            connection.execute(text(f"INSERT INTO {table} VALUES (1,1),(2,2),(3,3),(4,4)"))
        migration.upgrade()
        for table in ("partners", "contracts", "channel_settlements", "channel_return_receipts"):
            assert connection.scalars(text(f"SELECT entity_code FROM {table} ORDER BY id")).all() == [
                "press", "press", None, "media",
            ]
        assert connection.execute(text("SELECT entity_code, entity_confirmed FROM orders ORDER BY id")).all() == [
            ("press", 0), ("media", 0), (None, 0), (None, 0),
        ]
        migration.downgrade()
        assert "financial_entities" not in inspect(connection).get_table_names()
        assert "entity_code" not in [c["name"] for c in inspect(connection).get_columns("orders")]
        assert connection.scalar(text("SELECT COUNT(*) FROM orders")) == 4
        assert connection.scalar(text("SELECT amount FROM payment_collections")) == 120
