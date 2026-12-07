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
    seeker = _reader_page(browser, client, sign_in(client, "web-community-seeker"), mobile=True)
    reader = _reader_page(browser, client, sign_in(client, "web-community-reader"))
    seeker.goto("http://community.test/books.html")
    seeker.get_by_role("link", name="书友社区").click(timeout=3500)
    expect(seeker.get_by_role("link", name="社区", exact=True)).to_have_attribute("aria-current", "page")
    expect(seeker.locator(".community-tab-icon")).to_be_visible()
    seeker.get_by_label("按书名搜索").fill("读书的日子")
    seeker.get_by_role("button", name="搜索").click()
    expect(seeker.get_by_text("离线目录暂无匹配资源")).to_be_visible()
    seeker.get_by_role("link", name="发起求书").click()
    expect(seeker.get_by_label("书名", exact=True)).to_have_value("读书的日子")
    seeker.get_by_label("正文").fill("想找作者公开发布的版本。")
    seeker.get_by_role("button", name="发布帖子").click()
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
    seeker.get_by_role("link", name="查看同书帖子").click()
    seeker.get_by_role("link", name="分享电子书").click()
    seeker.get_by_label("正文").fill("推荐阅读前言。")
    seeker.get_by_label("资源链接", exact=True).fill("https://example.org/read.epub")
    seeker.get_by_role("button", name="发布帖子").click()
    expect(seeker.get_by_text("推荐阅读前言。")).to_be_visible()
    seeker.get_by_role("link", name="查看同书帖子").click()
    seeker.get_by_role("link", name="发帖", exact=True).click()
    expect(seeker.get_by_label("帖子类型")).to_have_value("discussion")
    seeker.get_by_label("正文").fill("读完第三章后理解了前言。")
    seeker.get_by_role("button", name="发布帖子").click()
    expect(seeker.get_by_text("读完第三章后理解了前言。")).to_be_visible()
    seeker.get_by_role("link", name="查看同书帖子").click()
    expect(seeker.get_by_role("link", name="1 条回帖", exact=True)).to_be_visible()
    seeker.get_by_role("link", name="讨论", exact=True).click()
    expect(seeker.get_by_text("读完第三章后理解了前言。")).to_be_visible()
    expect(seeker.get_by_text("推荐阅读前言。")).to_have_count(0)
    assert seeker.evaluate("document.documentElement.scrollWidth === innerWidth")
