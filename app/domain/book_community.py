"""书友社区的持久化与查询。社区帖子对已登录用户共享，状态变更限定发帖人。"""
from unicodedata import normalize

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, undefer

from app.domain.models.book import CommunityAttachment, CommunityPost, CommunityReply
from app.domain.models.user import User


def title_key(title: str) -> str:
    folded = normalize("NFKC", title).casefold().strip()
    return " ".join(folded.strip("《》").split())


class BookCommunityRepository:
    def __init__(self, session: Session):
        self.session = session

    def list_posts(self, title: str, offset: int, limit: int, *, kind: str | None = None):
        reply_count = select(func.count()).select_from(CommunityReply).where(
            CommunityReply.post_id == CommunityPost.id,
        ).scalar_subquery()
        query = select(CommunityPost, User, reply_count).join(User, CommunityPost.user_id == User.id)
        key = title_key(title)
        if key:
            query = query.where(CommunityPost.title_key.contains(key, autoescape=True))
        if kind is not None:
            query = query.where(CommunityPost.kind == kind)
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

    def count_replies(self, post_id: str) -> int:
        return self.session.scalar(select(func.count()).select_from(CommunityReply).where(
            CommunityReply.post_id == post_id,
        ))

    def list_attachments(self, post_id: str):
        return self.session.scalars(
            select(CommunityAttachment).where(CommunityAttachment.post_id == post_id)
            .order_by(CommunityAttachment.position),
        ).all()

    def get_attachment(self, post_id: str, attachment_id: str) -> CommunityAttachment | None:
        return self.session.scalar(
            select(CommunityAttachment).options(undefer(CommunityAttachment.payload)).where(
                CommunityAttachment.post_id == post_id, CommunityAttachment.id == attachment_id,
            ),
        )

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
