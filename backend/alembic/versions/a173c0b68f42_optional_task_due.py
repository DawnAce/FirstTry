"""允许不重复的个人待办免设截止日期。"""
import sqlalchemy as sa
from alembic import op

revision = "a173c0b68f42"
down_revision = "f691e5ac2801"


def upgrade() -> None:
    with op.batch_alter_table("personal_tasks") as batch:
        batch.alter_column("due", existing_type=sa.Date(), nullable=True)


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT 1 FROM personal_tasks WHERE due IS NULL LIMIT 1")):
        raise RuntimeError("仍有无截止日期的待办，请核实并补齐截止日期后再降级")
    with op.batch_alter_table("personal_tasks") as batch:
        batch.alter_column("due", existing_type=sa.Date(), nullable=False)
