"""迁移 0024 —— 书友社区帖子与回复。"""
from alembic import op
import sqlalchemy as sa

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "book_community_posts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("title_key", sa.Text(), nullable=False),
        sa.Column("book_author", sa.String(120), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("resource_url", sa.String(2083)),
        sa.Column("found", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_book_community_posts_feed", "book_community_posts", ["created_at", "id"])
    op.create_table(
        "book_community_replies",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("post_id", sa.String(36), sa.ForeignKey("book_community_posts.id"), nullable=False),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("resource_url", sa.String(2083)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_book_community_replies_thread", "book_community_replies", ["post_id", "created_at", "id"],
    )


def downgrade() -> None:
    op.drop_index("ix_book_community_replies_thread", table_name="book_community_replies")
    op.drop_table("book_community_replies")
    op.drop_index("ix_book_community_posts_feed", table_name="book_community_posts")
    op.drop_table("book_community_posts")
