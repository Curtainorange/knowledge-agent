from app.books import catalog
from tests.helpers import sign_in


API = "/api/v1/book-community"


def test_readers_find_share_and_resolve_book_request(client, session, monkeypatch):
    seeker = sign_in(client, "community-seeker").headers
    reader = sign_in(client, "community-reader").headers
    monkeypatch.setattr(catalog, "load", lambda: [
        catalog.ResourceEntry("目录里的书", "某作者", "https://example.org/catalog", formats=("EPUB",)),
    ])
    assert client.get(f"{API}/posts").status_code == 401
    found = client.get(f"{API}/catalog", params={"title": "目录里的书"}, headers=seeker)
    assert found.status_code == 200
    assert found.json()["items"][0]["formats"] == ["EPUB"]
    missing = client.get(f"{API}/catalog", params={"title": "异乡读书笔记"}, headers=seeker)
    assert missing.json() == {"items": [], "available": True}

    request = client.post(f"{API}/posts", headers=seeker, json={
        "kind": "request", "title": "《异乡读书笔记》", "content": "想找电子版。",
    })
    assert request.status_code == 201
    url = f"{API}/posts/{request.json()['id']}"
    assert client.patch(f"{url}/found", headers=seeker).status_code == 409
    listing = client.get(f"{API}/posts", params={"title": "异乡读书笔记"}, headers=reader).json()
    assert [post["id"] for post in listing["items"]] == [request.json()["id"]]
    assert listing["items"][0]["author_name"] == "community-seeker"

    reply = client.post(f"{url}/replies", headers=reader, json={
        "content": "作者放出了开放下载版。", "resource_url": "https://example.org/book.epub",
    })
    assert reply.status_code == 201
    assert client.patch(f"{url}/found", headers=reader).status_code == 403
    for _ in range(2):
        assert client.patch(f"{url}/found", headers=seeker).json()["found"] is True
    detail = client.get(url, headers=reader).json()
    assert detail["replies"][0]["resource_url"] == "https://example.org/book.epub"
    assert detail["replies"][0]["author_name"] == "community-reader"
    assert detail["found"] is True

    for kind, fields in [
        ("share", {"resource_url": "https://example.org/book.epub"}), ("discussion", {}),
    ]:
        response = client.post(f"{API}/posts", headers=reader, json={
            "kind": kind, "title": "异乡读书笔记", "content": "推荐读第三章。", **fields,
        })
        assert response.status_code == 201
    posts = client.get(f"{API}/posts", params={"title": "异乡读书笔记"}, headers=seeker).json()
    assert {post["kind"] for post in posts["items"]} == {"request", "share", "discussion"}
    assert {post["kind"]: post["reply_count"] for post in posts["items"]} == {
        "request": 1, "share": 0, "discussion": 0,
    }
    assert detail["reply_count"] == 1
    filtered = client.get(f"{API}/posts", params={
        "title": "异乡读书笔记", "kind": "discussion",
    }, headers=seeker).json()
    assert [post["kind"] for post in filtered["items"]] == ["discussion"]


def test_community_rejects_invalid_links_and_shares_without_resources(client, session):
    reader = sign_in(client, "community-validation").headers
    share = {"kind": "share", "title": "一本书", "content": "内容"}
    for bad_url in (None, "javascript:alert(1)", "https://user:secret@example.org/book"):
        response = client.post(f"{API}/posts", headers=reader, json={**share, "resource_url": bad_url})
        assert response.status_code == 422
    assert client.post(f"{API}/posts", headers=reader, json={**share, "title": "   "}).status_code == 422
    assert client.get(f"{API}/posts/nonexistent", headers=reader).status_code == 404


def test_community_alembic_upgrade_and_downgrade(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect
    from sqlalchemy.pool import NullPool
    from app.domain.models.base import Base

    url = f"sqlite:///{(tmp_path / 'migration.db').as_posix()}"
    monkeypatch.setenv("SQLALCHEMY_URL", url)
    config = Config()
    config.set_main_option("script_location", "migrations")
    engine = create_engine(url, poolclass=NullPool)
    try:
        Base.metadata.create_all(engine, tables=[
            table for table in Base.metadata.sorted_tables if not table.name.startswith("book_community_")
        ])
        command.stamp(config, "0023")
        command.upgrade(config, "0024")
        schema = inspect(engine)
        assert schema.has_table("book_community_posts")
        assert schema.get_foreign_keys("book_community_replies")[0]["referred_table"] == "book_community_posts"
        command.upgrade(config, "0025")
        fk, = inspect(engine).get_foreign_keys("book_community_attachments")
        assert fk["referred_table"] == "book_community_posts"
        assert fk["options"]["ondelete"] == "CASCADE"
        command.downgrade(config, "0024")
        schema = inspect(engine)
        assert not schema.has_table("book_community_attachments")
        assert schema.has_table("book_community_posts")
        command.downgrade(config, "0023")
        schema = inspect(engine)
        assert not schema.has_table("book_community_posts")
        assert not schema.has_table("book_community_replies")
        assert schema.has_table("books")
    finally:
        engine.dispose()
