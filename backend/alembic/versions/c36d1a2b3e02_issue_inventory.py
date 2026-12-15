"""新增经营报逐期手工库存流水。"""

from alembic import op
import sqlalchemy as sa

revision = "c36d1a2b3e02"
down_revision = "c36d1a2b3e01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "issue_inventory_movements",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("issue_id", sa.Integer(), sa.ForeignKey("issues.id"), nullable=False),
        sa.Column("warehouse", sa.String(16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("balance_before", sa.BigInteger(), nullable=False),
        sa.Column("delta", sa.BigInteger(), nullable=False),
        sa.Column("correction_of", sa.Integer(), sa.ForeignKey("issue_inventory_movements.id")),
        sa.Column("reference", sa.String(80)),
        sa.Column("destination", sa.String(100)),
        sa.Column("reason", sa.String(255), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("issue_id", "warehouse", "version", name="uq_issue_inventory_version"),
        sa.UniqueConstraint("issue_id", "warehouse", "reference", name="uq_issue_inventory_reference"),
        sa.UniqueConstraint("correction_of", name="uq_issue_inventory_correction"),
    )


def downgrade() -> None:
    op.drop_table("issue_inventory_movements")
