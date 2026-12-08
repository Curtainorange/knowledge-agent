"""迁移 0025 —— 书友社区帖子附件。"""
from alembic import op
import sqlalchemy as sa

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "book_community_attachments",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("post_id", sa.String(36), sa.ForeignKey("book_community_posts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(160), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("payload", sa.LargeBinary(), nullable=False),
    )
    op.create_index("ix_book_community_attachments_post", "book_community_attachments", ["post_id", "position"])


def downgrade() -> None:
    op.drop_index("ix_book_community_attachments_post", table_name="book_community_attachments")
    op.drop_table("book_community_attachments")
