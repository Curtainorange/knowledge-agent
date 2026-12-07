"""书友社区的持久化与查询。社区帖子对已登录用户共享，状态变更限定发帖人。"""
from datetime import datetime
from unicodedata import normalize
from uuid import uuid4

from sqlalchemy import ForeignKey, Index, String, Text, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.domain.models.base import Base, TimestampMixin
from app.domain.models.user import User


def title_key(title: str) -> str:
    folded = normalize("NFKC", title).casefold().strip()
    return " ".join(folded.strip("《》").split())


class CommunityPost(Base, TimestampMixin):
    __tablename__ = "book_community_posts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(12))
    title: Mapped[str] = mapped_column(String(200))
    title_key: Mapped[str] = mapped_column(Text)
    book_author: Mapped[str] = mapped_column(String(120))
    content: Mapped[str] = mapped_column(Text)
    resource_url: Mapped[str | None] = mapped_column(String(2083))
    found: Mapped[bool] = mapped_column(default=False)

    __table_args__ = (Index("ix_book_community_posts_feed", "created_at", "id"),)


class CommunityReply(Base, TimestampMixin):
    __tablename__ = "book_community_replies"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    post_id: Mapped[str] = mapped_column(ForeignKey("book_community_posts.id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    content: Mapped[str] = mapped_column(Text)
    resource_url: Mapped[str | None] = mapped_column(String(2083))

    __table_args__ = (Index("ix_book_community_replies_thread", "post_id", "created_at", "id"),)


class BookCommunityRepository:
    def __init__(self, session: Session):
        self.session = session

    def list_posts(self, title: str, offset: int, limit: int):
        query = select(CommunityPost, User).join(User, CommunityPost.user_id == User.id)
        key = title_key(title)
        if key:
            query = query.where(CommunityPost.title_key.contains(key, autoescape=True))
        return self.session.execute(query.order_by(
            CommunityPost.created_at.desc(), CommunityPost.id.desc(),
        ).offset(offset).limit(limit)).all()

    def get_post(self, post_id: str):
        return self.session.execute(
            select(CommunityPost, User).join(User, CommunityPost.user_id == User.id)
            .where(CommunityPost.id == post_id),
        ).one_or_none()

    def list_replies(self, post_id: str, offset: int, limit: int):
        return self.session.execute(
            select(CommunityReply, User).join(User, CommunityReply.user_id == User.id)
            .where(CommunityReply.post_id == post_id)
            .order_by(CommunityReply.created_at.desc(), CommunityReply.id.desc())
            .offset(offset).limit(limit),
        ).all()

    def add(self, entry: CommunityPost | CommunityReply) -> None:
        self.session.add(entry)
        self.session.commit()

    def has_resource_reply(self, post_id: str) -> bool:
        return self.session.scalar(select(
            select(CommunityReply.id).where(
                CommunityReply.post_id == post_id, CommunityReply.resource_url.is_not(None),
            ).exists(),
        ))

    def mark_found(self, post_id: str, user_id: str) -> None:
        self.session.execute(update(CommunityPost).where(
            CommunityPost.id == post_id, CommunityPost.user_id == user_id,
            CommunityPost.kind == "request", CommunityPost.found.is_(False),
        ).values(found=True))
        self.session.commit()
