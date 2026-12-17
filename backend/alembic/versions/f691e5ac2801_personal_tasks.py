"""按账号保存个人待办。"""
import sqlalchemy as sa
from alembic import op

revision = "f691e5ac2801"
down_revision = "e58f3c4d5a01"


def upgrade() -> None:
    op.create_table(
        "personal_tasks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("request_id", sa.String(36), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("publication", sa.String(12), nullable=False),
        sa.Column("due", sa.Date(), nullable=False),
        sa.Column("urgent", sa.Boolean(), nullable=False),
        sa.Column("frequency", sa.String(12), nullable=False),
        sa.Column("done", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("owner_id", "request_id", name="uq_task_owner_request"),
    )
    op.create_index("ix_task_owner_done_due", "personal_tasks", ["owner_id", "done", "due"])


def downgrade() -> None:
    op.drop_table("personal_tasks")
