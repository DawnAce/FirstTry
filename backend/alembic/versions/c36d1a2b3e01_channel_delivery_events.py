"""增加渠道实物交付、退报及补发执行记录。"""
import sqlalchemy as sa
from alembic import op

revision = "c36d1a2b3e01"
down_revision = "92fa84d6cb31"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "channel_delivery_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("issue_id", sa.Integer(), sa.ForeignKey("issues.id"), nullable=False),
        sa.Column("category", sa.String(50), nullable=False),
        sa.Column("sub_category", sa.String(100), nullable=False),
        sa.Column("line_id", sa.Integer(), sa.ForeignKey("channel_demand_lines.id")),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("event_date", sa.Date(), nullable=False),
        sa.Column("reference", sa.String(100), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("shipping_detail_id", sa.Integer(), sa.ForeignKey("shipping_details.id"), unique=True),
        sa.Column("related_id", sa.Integer(), sa.ForeignKey("channel_delivery_events.id")),
        sa.Column("token", sa.String(64), nullable=False, unique=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_channel_delivery_events_issue_id", "channel_delivery_events", ["issue_id"])


def downgrade() -> None:
    op.drop_table("channel_delivery_events")
