"""已登录读者查离线目录、求书、分享链接和讨论的端点。"""
from base64 import b64decode
from binascii import Error as Base64Error
from pathlib import PurePath
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field, HttpUrl, StringConstraints, TypeAdapter, ValidationError, field_validator
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_session
from app.books import catalog
from app.domain.book_community import BookCommunityRepository, CommunityPost, CommunityReply, title_key
from app.domain.models.book import CommunityAttachment
from app.domain.models.user import User

router = APIRouter(prefix="/api/v1/book-community", tags=["book-community"])
Reader = Annotated[User, Depends(get_current_user)]
DB = Annotated[Session, Depends(get_session)]
PostKind = Literal["request", "share", "discussion"]
_url_adapter = TypeAdapter(HttpUrl)
_PAGE_SIZE = 20
_MAX_ATTACHMENTS = 3
_MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
_MAX_TOTAL_BYTES = 15 * 1024 * 1024
_MAX_UPLOAD_BODY = 4 * ((_MAX_TOTAL_BYTES + 2) // 3) + 32 * 1024
_FILE_SIGNATURES = {
    ".pdf": (b"%PDF-",), ".epub": (b"PK\x03\x04",), ".txt": (b"",),
    ".png": (b"\x89PNG\r\n\x1a\n",), ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",), ".gif": (b"GIF87a", b"GIF89a"),
}


class ReplyInput(BaseModel):
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    resource_url: HttpUrl | None = None

    @field_validator("resource_url")
    @classmethod
    def public_link(cls, url: HttpUrl | None) -> HttpUrl | None:
        if url and (url.username is not None or url.password is not None):
            raise ValueError("链接不能携带登录凭据")
        return url


class PostInput(ReplyInput):
    kind: PostKind = "discussion"
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    book_author: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ""


class AttachmentInput(BaseModel):
    filename: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    data: str


class PostWithAttachments(PostInput):
    attachments: Annotated[list[AttachmentInput], Field(min_length=1, max_length=_MAX_ATTACHMENTS)]


def _decode_attachments(files: list[AttachmentInput]) -> list[CommunityAttachment]:
    attachments = []
    total = 0
    for position, file in enumerate(files):
        name = file.filename
        signatures = _FILE_SIGNATURES.get(PurePath(name).suffix.lower())
        if not signatures or not name.isprintable() or "/" in name or "\\" in name:
            raise HTTPException(422, "附件支持 PDF、EPUB、TXT、PNG、JPG 和 GIF")
        if len(file.data) > 4 * ((_MAX_ATTACHMENT_BYTES + 2) // 3):
            raise HTTPException(413, "单个附件不能超过 10 MB")
        try:
            payload = b64decode(file.data, validate=True)
        except (Base64Error, ValueError) as exc:
            raise HTTPException(422, "附件读取失败，请重新选取文件") from exc
        if not payload or not payload.startswith(signatures):
            raise HTTPException(422, "附件为空或文件内容与扩展名不符")
        if len(payload) > _MAX_ATTACHMENT_BYTES:
            raise HTTPException(413, "单个附件不能超过 10 MB")
        total += len(payload)
        if total > _MAX_TOTAL_BYTES:
            raise HTTPException(413, "附件合计不能超过 15 MB")
        attachments.append(CommunityAttachment(
            filename=name, position=position, size_bytes=len(payload), payload=payload,
        ))
    return attachments


def _entry(entry: CommunityPost | CommunityReply, user: User) -> dict:
    return {
        "id": entry.id,
        "author_name": user.nickname if not user.is_deleted else "已注销书友",
        "content": entry.content,
        "resource_url": entry.resource_url,
        "created_at": entry.created_at,
    }


def _post(post: CommunityPost, user: User, reader: User) -> dict:
    return {
        **_entry(post, user),
        "kind": post.kind,
        "title": post.title,
        "book_author": post.book_author,
        "found": post.found,
        "is_owner": post.user_id == reader.id,
    }


def _get_post(repo: BookCommunityRepository, post_id: str):
    row = repo.get_post(post_id)
    if row is None:
        raise HTTPException(404, "没有找到这条帖子")
    return row


@router.get("/catalog")
def search_catalog(reader: Reader, title: Annotated[str, Query(min_length=1, max_length=200)]):
    entries = catalog.load()
    items = []
    for match in catalog.search(entries, title):
        try:
            link = ReplyInput.public_link(_url_adapter.validate_python(match.link))
        except (ValidationError, ValueError):
            continue
        items.append({
            "title": match.title, "book_author": match.author,
            "resource_url": str(link), "formats": match.formats,
        })
    return {"items": items, "available": bool(entries)}


@router.get("/posts")
def list_posts(
    reader: Reader, session: DB,
    title: Annotated[str, Query(max_length=200)] = "",
    offset: Annotated[int, Query(ge=0)] = 0,
    kind: PostKind | None = None,
):
    rows = BookCommunityRepository(session).list_posts(title, offset, _PAGE_SIZE + 1, kind=kind)
    return {
        "items": [
            {**_post(post, author, reader), "reply_count": count}
            for post, author, count in rows[:_PAGE_SIZE]
        ],
        "has_more": len(rows) > _PAGE_SIZE,
    }


def _create_post(
    data: PostInput, reader: User, session: Session, attachments: list[CommunityAttachment],
):
    key = title_key(data.title)
    if not key:
        raise HTTPException(422, "请填写标题")
    if data.kind == "share" and data.resource_url is None and not attachments:
        raise HTTPException(422, "分享电子书时请添加附件或资源链接")
    post = CommunityPost(
        user_id=reader.id, kind=data.kind, title=data.title, title_key=key,
        book_author=data.book_author, content=data.content,
        resource_url=str(data.resource_url) if data.resource_url else None,
        attachments=attachments,
    )
    BookCommunityRepository(session).add(post)
    return _post(post, reader, reader)


@router.post("/posts", status_code=201)
def create_post(data: PostInput, reader: Reader, session: DB):
    return _create_post(data, reader, session, [])


def _publish_with_attachments(body: bytearray, reader: User, session: Session):
    try:
        data = PostWithAttachments.model_validate_json(body)
    except ValidationError as exc:
        raise HTTPException(422, "请检查标题、正文、资源链接和附件数量") from exc
    return _create_post(data, reader, session, _decode_attachments(data.attachments))


@router.post("/posts/with-attachments", status_code=201)
async def create_post_with_attachments(request: Request, reader: Reader, session: DB):
    """同一请求提交正文和附件，读取请求时限制编码后总大小。"""
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MAX_UPLOAD_BODY:
            raise HTTPException(413, "附件合计不能超过 15 MB")
        body.extend(chunk)
    return await run_in_threadpool(_publish_with_attachments, body, reader, session)


@router.get("/posts/{post_id}")
def get_post(
    post_id: str, reader: Reader, session: DB,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    repo = BookCommunityRepository(session)
    post, author = _get_post(repo, post_id)
    rows = repo.list_replies(post_id, offset, _PAGE_SIZE + 1)
    return {
        **_post(post, author, reader),
        "reply_count": repo.count_replies(post_id),
        "replies": [_entry(reply, user) for reply, user in rows[:_PAGE_SIZE]],
        "has_more": len(rows) > _PAGE_SIZE,
        "has_resource_reply": repo.has_resource_reply(post_id),
        "attachments": [
            {"id": item.id, "filename": item.filename, "size_bytes": item.size_bytes}
            for item in repo.list_attachments(post_id)
        ],
    }


@router.get("/posts/{post_id}/attachments/{attachment_id}")
def download_attachment(post_id: str, attachment_id: str, reader: Reader, session: DB):
    item = BookCommunityRepository(session).get_attachment(post_id, attachment_id)
    if item is None:
        raise HTTPException(404, "没有找到这个附件")
    return Response(item.payload, media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(item.filename, safe=""),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    })


@router.post("/posts/{post_id}/replies", status_code=201)
def add_reply(post_id: str, data: ReplyInput, reader: Reader, session: DB):
    repo = BookCommunityRepository(session)
    _get_post(repo, post_id)
    reply = CommunityReply(
        post_id=post_id, user_id=reader.id, content=data.content,
        resource_url=str(data.resource_url) if data.resource_url else None,
    )
    repo.add(reply)
    return _entry(reply, reader)


@router.patch("/posts/{post_id}/found")
def mark_found(post_id: str, reader: Reader, session: DB):
    repo = BookCommunityRepository(session)
    post, author = _get_post(repo, post_id)
    if post.user_id != reader.id:
        raise HTTPException(403, "只有求书人可以标记已找到")
    if post.kind != "request" or not repo.has_resource_reply(post_id):
        raise HTTPException(409, "有资源链接的求书帖才能标记已找到")
    if not post.found:
        repo.mark_found(post_id, reader.id)
    return _post(post, author, reader)
