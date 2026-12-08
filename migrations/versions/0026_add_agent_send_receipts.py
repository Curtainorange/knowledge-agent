"""迁移 0026 —— 对话发送回执。"""
from alembic import op
import sqlalchemy as sa

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_send_receipts",
        sa.Column("user_id", sa.String(36), primary_key=True),
        sa.Column("send_id", sa.String(36), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("conversation_id", sa.String(36)),
        sa.Column("response", sa.JSON(none_as_null=True)),
    )
    op.create_index("ix_agent_send_receipts_conversation_id", "agent_send_receipts", ["conversation_id"])


def downgrade() -> None:
    op.drop_table("agent_send_receipts")
