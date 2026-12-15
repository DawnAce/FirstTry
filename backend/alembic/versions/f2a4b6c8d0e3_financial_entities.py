"""我方财务主体与历史归属快照。"""

import sqlalchemy as sa
from alembic import op

revision = "f2a4b6c8d0e3"
down_revision = "e1f3a5b7c9d2"
branch_labels = None
depends_on = None

TABLES = ("partners", "contracts", "channel_settlements", "channel_return_receipts", "orders")


def upgrade() -> None:
    entities = op.create_table(
        "financial_entities",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(16), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("tax_no", sa.String(64)),
        sa.Column("registered_address", sa.String(255)),
        sa.Column("phone", sa.String(64)),
        sa.Column("bank_name", sa.String(128)),
        sa.Column("bank_account", sa.String(64)),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.bulk_insert(entities, [
        {"code": "press", "name": "《中国经营报》社有限公司"},
        {"code": "media", "name": "北京营报传媒文化发展有限责任公司"},
    ])
    for table in TABLES:
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("entity_code", sa.String(16)))
            batch.create_foreign_key(f"fk_{table}_entity", "financial_entities", ["entity_code"], ["code"])
            if table == "orders":
                batch.add_column(sa.Column("entity_confirmed", sa.Boolean(), nullable=False, server_default="0"))

    # 先沿用已核对的机构身份（含已改名档案），再按历史全称精确匹配。
    op.execute("""
        UPDATE partners SET entity_code = CASE
          WHEN id IN (SELECT partner_id FROM channel_demand_profiles WHERE category = 'postal') THEN 'press'
          WHEN id IN (SELECT partner_id FROM channel_demand_profiles
                      WHERE category IN ('retail','chengdu','guangzhou')) THEN 'media'
          WHEN TRIM(name) IN ('北京市报刊发行局','北京报刊发行局','北京邮发',
                              '中国邮政集团有限公司北京市报刊发行局',
                              '中通','中通物流','中通快递','中通物流公司','中通快递股份有限公司') THEN 'press'
          WHEN TRIM(name) IN ('北京报刊零售局','北京市报刊零售公司','北京报零',
                              '北京报刊零售','北京市报刊零售有限公司',
                              '成都邮征天下','成都邮征天下（成都杂志铺）','成都邮征天下信息技术有限公司',
                              '成都杂志铺','广州日报','广州日报报业经营有限公司') THEN 'media'
          ELSE NULL END
    """)
    for table in ("contracts", "channel_settlements", "channel_return_receipts"):
        op.execute(f"""
            UPDATE {table} SET entity_code =
              (SELECT p.entity_code FROM partners p WHERE p.id = {table}.partner_id)
        """)
    # 历史上对公方式可能仅记在分次收款流水中，不能按来源直接认定主体。
    op.execute("""
        UPDATE orders SET entity_code = CASE
          WHEN payment_method = 'corporate_transfer'
            OR id IN (SELECT order_id FROM payment_collections
                      WHERE TRIM(method) IN ('对公转账','对公打款','对公汇款','对公','corporate_transfer'))
            THEN NULL
          WHEN TRIM(source_platform) IN ('微信小程序','CBJ小程序','CBJ+小程序','CBJ+')
            AND COALESCE(TRIM(source_store),'') IN ('','CBJ+') THEN 'press'
          ELSE 'media' END
    """)


def downgrade() -> None:
    for table in reversed(TABLES):
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(f"fk_{table}_entity", type_="foreignkey")
            if table == "orders":
                batch.drop_column("entity_confirmed")
            batch.drop_column("entity_code")
    op.drop_table("financial_entities")
