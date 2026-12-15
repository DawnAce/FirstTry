"""补齐既有刊期版数、休刊、作废历史与临时加印结构。"""

from alembic import op
import sqlalchemy as sa

revision = "92fa84d6cb31"
down_revision = "f2a4b6c8d0e3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 部分旧库已由早期建表流程生成这些结构。按项检查也允许 MySQL DDL 中断后重试。
    inspector = sa.inspect(op.get_bind())
    if not any(column["name"] == "page_count" for column in inspector.get_columns("issues")):
        op.add_column("issues", sa.Column("page_count", sa.Integer(), nullable=False, server_default="24"))

    schedule = {column["name"]: column for column in inspector.get_columns("publication_schedule")}
    number = schedule["issue_number"]
    if not number["nullable"]:
        with op.batch_alter_table("publication_schedule") as batch:
            batch.alter_column(
                "issue_number", existing_type=number["type"], existing_nullable=False,
                existing_server_default=number["default"], existing_comment=number.get("comment"),
                nullable=True,
            )

    if not inspector.has_table("report_revisions"):
        op.create_table(
            "report_revisions",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("issue_id", sa.Integer(), sa.ForeignKey("issues.id"), nullable=False),
            sa.Column("revision_number", sa.Integer(), nullable=False),
            sa.Column("operator_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("reason", sa.Text()),
            sa.Column("changes_json", sa.JSON()),
            sa.Column("confirmed_at", sa.DateTime()),
            sa.Column("revoked_at", sa.DateTime(), server_default=sa.func.now()),
        )

    if not inspector.has_table("temp_print_details"):
        op.create_table(
            "temp_print_details",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("issue_id", sa.Integer(), sa.ForeignKey("issues.id", ondelete="CASCADE"), nullable=False),
            sa.Column("department", sa.String(50), nullable=False),
            sa.Column("custom_name", sa.String(100)),
            sa.Column("quantity", sa.Integer()),
            sa.Column("self_quantity", sa.Integer()),
        )


def downgrade() -> None:
    # 旧版应用也依赖这些结构。删除列或表将损失版数、作废审计和加印明细，
    # 恢复非空限制会使已有休刊记录失效。仅回退 Alembic 版本号，保留全部数据。
    pass
