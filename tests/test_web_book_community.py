"""用浏览器点击真实页面，请求走 FastAPI 和两个独立用户会话。"""
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from app.books import catalog
from tests.helpers import sign_in


@pytest.fixture
def browser():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        options = {}
        if not Path(runtime.chromium.executable_path).is_file():
            edge = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
            if not edge.is_file():
                pytest.skip("需要 Playwright Chromium 或本机 Edge")
            options["channel"] = "msedge"
        instance = runtime.chromium.launch(**options)
        try:
            yield instance
        finally:
            instance.close()


def _reader_page(browser, client, user, *, mobile=False):
    viewport = {"width": 390, "height": 844} if mobile else {"width": 1280, "height": 900}
    context = browser.new_context(service_workers="block", viewport=viewport)

    def serve(route):
        request = route.request
        url = urlsplit(request.url)
        response = client.request(
            request.method, url.path, params=url.query,
            headers=request.headers, content=request.post_data_buffer,
        )
        route.fulfill(
            status=response.status_code, content_type=response.headers.get("content-type"),
            body=response.content,
        )

    context.route("http://community.test/**", serve)
    context.add_init_script(f"localStorage.setItem('cc_access_token', {user.access_token!r});")
    return context.new_page()


def test_book_community_workflow(browser, client, session, monkeypatch):
    from playwright.sync_api import expect

    monkeypatch.setattr(catalog, "load", lambda: [
        catalog.ResourceEntry("另一本书", link="https://example.org/catalog"),
    ])
    seeker_account = sign_in(client, "web-community-seeker")
    seeker = _reader_page(browser, client, seeker_account, mobile=True)
    reader = _reader_page(browser, client, sign_in(client, "web-community-reader"))
    posts_url = "/api/v1/book-community/posts"
    wanted = client.post(posts_url, headers=seeker_account.headers, json={
        "kind": "request", "title": "读书的日子", "content": "想找作者公开发布的版本。",
    })
    assert wanted.status_code == 201
    seeker.goto("http://community.test/books.html")
    seeker.get_by_role("link", name="书友社区").click(timeout=3500)
    expect(seeker.get_by_role("link", name="社区", exact=True)).to_have_attribute("aria-current", "page")
    expect(seeker.locator(".community-tab-icon")).to_be_visible()
    seeker.get_by_label("按书名搜索").fill("读书的日子")
    seeker.get_by_role("button", name="搜索").click()
    expect(seeker.get_by_text("离线目录暂无匹配资源")).to_be_visible()
    expect(seeker.get_by_role("link", name="发起求书")).to_have_count(0)
    expect(seeker.get_by_role("link", name="分享电子书")).to_have_count(0)
    seeker.get_by_role("link", name="读书的日子").click()
    expect(seeker.get_by_role("heading", name="读书的日子")).to_be_visible()

    reader.goto("http://community.test/app.html")
    reader.get_by_role("link", name="社区", exact=True).click(timeout=3500)
    expect(reader.get_by_role("heading", name="书友社区")).to_be_visible()
    expect(reader.get_by_role("link", name="社区", exact=True)).to_have_attribute("aria-current", "page")
    expect(reader.locator(".community-tab-icon")).to_be_hidden()
    reader.get_by_role("link", name="读书的日子").click()
    reader.get_by_role("link", name="回帖", exact=True).click()
    expect(reader.get_by_label("回复内容")).to_be_focused()
    reader.get_by_label("回复内容").fill("这里可以下载。")
    reader.get_by_label("资源链接（选填）", exact=True).fill("https://example.org/read.epub")
    reader.get_by_role("button", name="发送回复").click()
    expect(reader.get_by_role("link", name="打开资源")).to_have_attribute(
        "href", "https://example.org/read.epub",
    )
    expect(reader.get_by_role("button", name="标记已找到")).to_have_count(0)

    seeker.reload()
    seeker.get_by_role("button", name="标记已找到").click()
    expect(seeker.get_by_text("已找到", exact=True)).to_be_visible()
    legacy_share = client.post(posts_url, headers=seeker_account.headers, json={
        "kind": "share", "title": "读书的日子", "content": "推荐阅读前言。",
        "resource_url": "https://example.org/read.epub",
    })
    assert legacy_share.status_code == 201
    seeker.get_by_role("link", name="查看同书帖子").click()
    expect(seeker.get_by_text("推荐阅读前言。")).to_be_visible()
    seeker.get_by_role("button", name="发帖", exact=True).click()
    expect(seeker.get_by_label("正文")).to_be_focused()
    seeker.get_by_label("正文").fill("读完第三章后理解了前言。\nhttps://example.org/notes。")
    seeker.get_by_role("button", name="发布帖子").click()
    expect(seeker.get_by_role("link", name="https://example.org/notes")).to_have_attribute(
        "href", "https://example.org/notes",
    )
    seeker.get_by_role("link", name="查看同书帖子").click()
    expect(seeker.get_by_role("link", name="1 条回帖", exact=True)).to_be_visible()
    expect(seeker.get_by_text("读完第三章后理解了前言。", exact=False)).to_be_visible()
    expect(seeker.get_by_text("推荐阅读前言。")).to_be_visible()
    expect(seeker.get_by_role("navigation", name="筛选帖子")).to_have_count(0)
    seeker.goto("http://community.test/community.html?kind=share")
    expect(seeker.get_by_text("读完第三章后理解了前言。", exact=False)).to_be_visible()
    expect(seeker.get_by_text("推荐阅读前言。")).to_be_visible()
    assert seeker.evaluate("document.documentElement.scrollWidth === innerWidth")


def test_quick_post_keeps_draft_and_publishes_attachment(browser, client, session):
    from playwright.sync_api import expect

    author = _reader_page(browser, client, sign_in(client, "web-quick-post-author"), mobile=True)
    reader_account = sign_in(client, "web-quick-post-reader")
    reader = _reader_page(browser, client, reader_account)
    existing = client.post("/api/v1/book-community/posts", headers=reader_account.headers, json={
        "title": "书友的讨论", "content": "社区打开就能看到的帖子。",
    })
    assert existing.status_code == 201
    author.goto("http://community.test/community.html")
    dialog = author.get_by_role("dialog")
    feed = author.get_by_role("heading", name="近期帖子")
    search = author.get_by_role("heading", name="找书与帖子")
    expect(author.get_by_role("link", name="书友的讨论")).to_be_in_viewport()
    assert feed.bounding_box()["y"] < search.bounding_box()["y"]
    expect(dialog).to_be_hidden()
    author.get_by_role("button", name="发帖", exact=True).click()
    expect(dialog).to_be_visible()
    expect(author).to_have_url("http://community.test/community.html")
    expect(dialog.locator("select, details")).to_have_count(0)
    expect(author.get_by_label("标题", exact=True)).to_be_focused()
    author.get_by_label("标题", exact=True).fill("我的读书记录")
    author.get_by_label("正文").fill("这周读到的想法。")
    author.get_by_role("button", name="返回帖子").click()
    expect(dialog).to_be_hidden()
    expect(author.get_by_role("link", name="书友的讨论")).to_be_visible()
    expect(author.get_by_role("button", name="发帖", exact=True)).to_be_focused()
    author.get_by_role("button", name="发帖", exact=True).click()
    expect(author.get_by_label("正文")).to_have_value("这周读到的想法。")
    author.evaluate("""() => {
      const key = Object.keys(sessionStorage).find(value => value.startsWith('cc.community.draft:'));
      sessionStorage.setItem(key, JSON.stringify({...JSON.parse(sessionStorage.getItem(key)), open: true}));
    }""")
    author.reload()
    expect(dialog).to_be_hidden()
    expect(author.get_by_label("正文")).to_be_hidden()
    expect(author.get_by_role("link", name="书友的讨论")).to_be_in_viewport()
    author.get_by_role("button", name="发帖", exact=True).click()
    expect(author.get_by_label("正文")).to_have_value("这周读到的想法。")
    author.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    author.get_by_role("button", name="发帖", exact=True).click()
    expect(author.get_by_label("正文")).to_have_value("这周读到的想法。")
    author.locator("#post-files").set_input_files({
        "name": "读书笔记.txt", "mimeType": "text/plain", "buffer": b"Reading notes",
    })
    author.evaluate("""() => {
      const transfer = new DataTransfer();
      transfer.items.add(new File(['excerpt'], '摘录.txt', {type: 'text/plain'}));
      document.querySelector('#post-form').dispatchEvent(new DragEvent('drop', {bubbles: true, dataTransfer: transfer}));
    }""")
    remove = author.get_by_role("button", name="移除摘录.txt", exact=True)
    expect(remove).to_be_visible()
    remove.click()
    expect(remove).to_have_count(0)
    author.evaluate("""() => {
      const transfer = new DataTransfer();
      const bytes = Uint8Array.from(atob(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a8qkAAAAASUVORK5CYII='
      ), value => value.charCodeAt(0));
      transfer.items.add(new File([bytes], '截图.png', {type: 'image/png'}));
      document.querySelector('#post-form textarea').dispatchEvent(
        new ClipboardEvent('paste', {bubbles: true, cancelable: true, clipboardData: transfer})
      );
    }""")
    expect(author.get_by_role("button", name="移除截图.png", exact=True)).to_be_visible()
    author.get_by_role("button", name="发布帖子").click()
    expect(author.get_by_role("heading", name="我的读书记录")).to_be_visible()

    reader.goto("http://community.test/community.html")
    reader.get_by_role("link", name="我的读书记录").click()
    expect(reader.get_by_role("button", name="下载 截图.png")).to_be_visible()
    with reader.expect_download() as downloaded:
        reader.get_by_role("button", name="下载 读书笔记.txt").click()
    assert downloaded.value.suggested_filename == "读书笔记.txt"
    assert downloaded.value.path().read_bytes() == b"Reading notes"
