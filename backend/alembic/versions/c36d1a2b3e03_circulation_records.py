"""单期实印与发行核对凭证。"""
from alembic import op
import sqlalchemy as sa

revision = "c36d1a2b3e03"
down_revision = "c36d1a2b3e02"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "circulation_records",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("issue_id", sa.Integer(), sa.ForeignKey("issues.id"), nullable=False),
        sa.Column("source_key", sa.String(200), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("quantity", sa.Integer()),
        sa.Column("allocations", sa.JSON(), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("issue_id", "source_key", "version", name="uq_circulation_source_version"),
    )


def downgrade() -> None:
    op.drop_table("circulation_records")
