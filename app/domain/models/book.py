"""书籍实体：阅读器中的私人书籍，以及书友社区的帖子与回复。

文件本体存本地 `data/books/`，本表只存元数据与解析后的章节结构；
`full_text` 落一份去标签后的全文，供阅读切片与划词检索使用（P0 体量下可接受，
量级上来后可改存对象存储，仅保留字符偏移索引）。
"""
from __future__ import annotations

from uuid import uuid4

from sqlalchemy import JSON, Float, ForeignKey, Index, Integer, LargeBinary, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.domain.models.base import Base, TimestampMixin


class Book(Base, TimestampMixin):
    __tablename__ = "books"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    title: Mapped[str] = mapped_column(String(256))
    author: Mapped[str] = mapped_column(String(128), default="")
    format: Mapped[str] = mapped_column(String(8))  # txt | epub | pdf
    file_path: Mapped[str] = mapped_column(String(512))  # 本地存储路径（原始文件）
    # 章节结构：[{index, title, char_start, char_end}]，char 为 full_text 内的字符偏移
    chapters: Mapped[list | None] = mapped_column(JSON, default=list)
    full_text: Mapped[str] = mapped_column(Text, default="")  # 去标签后的全文
    # PDF 专有：每页在 full_text 里的起点，[{page, char_start, label}]
    # label 是页面上原印的页码（对照纸书用），识别不出来时为空串；epub / txt 为空表
    page_marks: Mapped[list | None] = mapped_column(JSON, default=list)
    total_chars: Mapped[int] = mapped_column(Integer, default=0)
    current_char: Mapped[int] = mapped_column(Integer, default=0)  # 阅读位置（字符偏移）
    read_progress: Mapped[float] = mapped_column(Float, default=0.0)  # 0..1
    is_deleted: Mapped[bool] = mapped_column(default=False)


class CommunityPost(Base, TimestampMixin):
    """社区帖子允许引用目录中不存在的书，按读者填写的书名查找。"""

    __tablename__ = "book_community_posts"
    __table_args__ = (Index("ix_book_community_posts_feed", "created_at", "id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(12))
    title: Mapped[str] = mapped_column(String(200))
    title_key: Mapped[str] = mapped_column(Text)
    book_author: Mapped[str] = mapped_column(String(120))
    content: Mapped[str] = mapped_column(Text)
    resource_url: Mapped[str | None] = mapped_column(String(2083))
    found: Mapped[bool] = mapped_column(default=False, server_default=false())
    attachments: Mapped[list["CommunityAttachment"]] = relationship(
        cascade="all, delete-orphan", lazy="raise",
    )


class CommunityAttachment(Base):
    __tablename__ = "book_community_attachments"
    __table_args__ = (Index("ix_book_community_attachments_post", "post_id", "position"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    post_id: Mapped[str] = mapped_column(ForeignKey("book_community_posts.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    filename: Mapped[str] = mapped_column(String(160))
    size_bytes: Mapped[int] = mapped_column(Integer)
    payload: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)


class CommunityReply(Base, TimestampMixin):
    __tablename__ = "book_community_replies"
    __table_args__ = (Index("ix_book_community_replies_thread", "post_id", "created_at", "id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    post_id: Mapped[str] = mapped_column(ForeignKey("book_community_posts.id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    content: Mapped[str] = mapped_column(Text)
    resource_url: Mapped[str | None] = mapped_column(String(2083))
