"""对话工作台浏览器回归。"""

import os

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import deps
from app.domain.models.base import Base
from app.main import app

from tests.test_reader_browser import reader_url


@pytest.fixture
def chat_url(reader_url, tmp_path, monkeypatch):
    # HTTP 请求可以并行，给它们独立连接，避免内存 SQLite 的单连接跨线程竞用。
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def isolated_session():
        with sessions() as session:
            yield session

    with monkeypatch.context() as patch:
        patch.setitem(app.dependency_overrides, deps.get_session, isolated_session)
        yield reader_url
    engine.dispose()


def test_failed_send_retains_original_text_and_can_retry(chat_url):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page(service_workers="block")
        page.set_default_timeout(5000)
        expect = playwright.expect
        page.goto(f"{chat_url}/login.html?mode=register")
        page.locator("#auth-username").fill("workbench_retry")
        page.locator("#auth-password").fill("WorkbenchRetry123")
        page.locator("#auth-submit").click()
        page.wait_for_url("**/app.html")
        log = page.locator("#agent-log")
        expect(log).to_contain_text("库里还是空的")
        request_url = "**/api/v1/agent/chat"
        page.route(request_url, lambda route: route.abort())
        original = "请解释相关和因果。"
        composer = page.locator("#agent-input")
        composer.fill(original)
        composer.press("Enter")
        expect(log).to_contain_text("出错了")
        expect(composer).to_have_value(original)
        page.unroute(request_url)
        with page.expect_response(lambda response: response.url.endswith("/agent/chat")) as sent:
            log.get_by_role("button", name="重试发送").click()
        assert sent.value.ok
        expect(log.locator(".msg.user .bubble")).to_have_text([original])
        expect(composer).to_have_value("")
        expect(log).not_to_contain_text("出错了")

        page.route(request_url, lambda route: route.abort())
        composer.fill("这条失败后重试。")
        composer.press("Enter")
        expect(log.get_by_role("button", name="重试发送")).to_be_visible()
        composer.fill("刚写的新草稿。")
        page.unroute(request_url)
        log.get_by_role("button", name="重试发送").click()
        expect(log).not_to_contain_text("出错了")
        expect(composer).to_have_value("刚写的新草稿。")


@pytest.mark.parametrize("mobile", [False, True])
def test_conversation_switch_waits_and_preserves_drafts(chat_url, mobile):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        options = runtime.devices["iPhone 13"] if mobile else {}
        page = browser.new_page(service_workers="block", **options)
        page.set_default_timeout(5000)
        expect = playwright.expect
        page.goto(f"{chat_url}/login.html?mode=register")
        page.locator("#auth-username").fill("switch_mobile" if mobile else "switch_desktop")
        page.locator("#auth-password").fill("WorkbenchSwitch123")
        page.locator("#auth-submit").click()
        page.wait_for_url("**/app.html")
        log = page.locator("#agent-log")
        composer = page.locator("#agent-input")
        send = page.locator("#agent-send")
        expect(log).to_contain_text("库里还是空的")
        example = log.get_by_role("button", name="试试记一条")
        example.click()
        expect(composer).to_have_value("帮我记一下：")
        expect(composer).to_be_focused()
        composer.fill("帮我记一下：覆盖索引可以减少回表。")
        send.click()
        expect(log).to_contain_text("已记下")
        composer.fill("旧会话草稿")

        waiting = []
        page.route("**/agent/start", lambda route: waiting.append(route))
        page.locator("#btn-new").click()
        expect(page.locator("#agent-status")).to_have_text("正在打开会话…")
        expect(composer).to_have_value("")
        composer.fill("新会话草稿")
        composer.press("Enter")
        expect(send).to_be_disabled()
        expect(log.locator(".msg.user")).to_have_count(0)
        waiting.pop().continue_()
        expect(send).to_be_enabled()
        page.unroute("**/agent/start")
        page.reload()
        expect(composer).to_have_value("新会话草稿")

        if mobile:
            history = page.locator("#btn-history")
            history.click()
            expect(page.locator("#btn-history-close")).to_be_focused()
            page.keyboard.press("Escape")
            expect(page.locator("#history-panel")).not_to_have_class("history-panel open")
            expect(history).to_be_focused()
            history.click()
        opener = page.locator(".history-list").get_by_role(
            "button", name="帮我记一下：覆盖索引可以减少回表。"
        )
        opener.focus()
        page.keyboard.press("Enter")
        expect(log).to_contain_text("已记下")
        expect(composer).to_have_value("旧会话草稿")


@pytest.mark.parametrize("reload_before_retry", [False, True])
def test_retry_after_lost_committed_response(chat_url, reload_before_retry):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page(service_workers="block")
        page.set_default_timeout(5000)
        expect = playwright.expect
        page.goto(f"{chat_url}/login.html?mode=register")
        username = "retry_reloaded" if reload_before_retry else "retry_same_page"
        page.locator("#auth-username").fill(username)
        page.locator("#auth-password").fill("WorkbenchRetry123")
        page.locator("#auth-submit").click()
        page.wait_for_url("**/app.html")
        log = page.locator("#agent-log")
        composer = page.locator("#agent-input")
        send = page.locator("#agent-send")
        expect(send).to_be_enabled()

        original = "帮我记一下：覆盖索引减少回表。"
        delivered = []

        def drop_response(route):
            delivered.append(route.fetch())
            route.abort()

        page.route("**/agent/chat", drop_response)
        composer.fill(original)
        send.click()
        expect(log).to_contain_text("网络连接中断，原文已保留")
        assert delivered[0].ok
        page.unroute("**/agent/chat")
        if reload_before_retry:
            page.reload()
            expect(composer).to_have_value(original)
            send.click()
        else:
            log.get_by_role("button", name="重试发送").click()
        expect(log.locator(".msg.user .bubble")).to_have_text([original])
        expect(log).to_contain_text("已记下")
        expect(composer).to_have_value("")
        page.reload()
        expect(log.locator(".msg.user .bubble")).to_have_text([original])
        expect(page.locator(".history-item")).to_have_count(1)


def test_draft_in_a_conversation_with_no_sent_messages_can_be_reopened(chat_url):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page(service_workers="block")
        page.set_default_timeout(5000)
        expect = playwright.expect
        page.goto(f"{chat_url}/login.html?mode=register")
        page.locator("#auth-username").fill("draft_only")
        page.locator("#auth-password").fill("WorkbenchDraft123")
        page.locator("#auth-submit").click()
        page.wait_for_url("**/app.html")
        composer = page.locator("#agent-input")
        send = page.locator("#agent-send")
        expect(send).to_be_enabled()
        composer.fill("还没发出的第一条消息")
        page.locator("#btn-new").click()
        expect(send).to_be_enabled()
        expect(composer).to_have_value("")
        page.locator(".history-list").get_by_role("button", name="未发送的草稿").click()
        expect(composer).to_have_value("还没发出的第一条消息")


def test_recent_conversation_shows_just_now_in_beijing(chat_url):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page(service_workers="block", timezone_id="Asia/Shanghai")
        page.set_default_timeout(5000)
        expect = playwright.expect
        page.goto(f"{chat_url}/login.html?mode=register")
        page.locator("#auth-username").fill("history_beijing")
        page.locator("#auth-password").fill("WorkbenchHistory123")
        page.locator("#auth-submit").click()
        page.wait_for_url("**/app.html")
        expect(page.locator("#agent-send")).to_be_enabled()
        composer = page.locator("#agent-input")
        composer.fill("复习数据库索引")
        composer.press("Enter")
        expect(page.locator(".history-item .meta").first).to_have_text("刚刚")


def test_pending_result_preserves_scroll_and_can_be_checked_again(chat_url):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page(service_workers="block")
        page.set_default_timeout(5000)
        expect = playwright.expect
        page.add_init_script("""
            const timeout = window.setTimeout;
            window.setTimeout = (fn, delay, ...args) =>
                timeout(fn, delay === 2500 ? 20 : delay, ...args);
        """)
        page.goto(f"{chat_url}/login.html?mode=register")
        page.locator("#auth-username").fill("pending_reader")
        page.locator("#auth-password").fill("WorkbenchPending123")
        threads = [{"role": "assistant", "content": f"第 {i} 段内容"} for i in range(60)]
        pending = {"role": "assistant", "content": "正在整理", "card": {"kind": "pending"}}
        ready = False
        result = {"role": "assistant", "content": "整理完成，查看学习资料"}

        def messages():
            return [*threads, result if ready else pending]

        page.route("**/agent/start", lambda r: r.fulfill(json={
            "conversation_id": "test-conversation", "messages": messages(),
        }))
        page.route("**/agent/conversation/*", lambda r: r.fulfill(json={"messages": messages()}))
        page.locator("#auth-submit").click()
        page.wait_for_url("**/app.html")
        log = page.locator("#agent-log")
        expect(log).to_contain_text("整理")
        log.evaluate("(el) => { el.scrollTop = 0; }")
        check = page.get_by_role("button", name="检查进度")
        expect(check).to_be_visible()
        expect(page.get_by_text("结果尚未返回", exact=True)).to_be_visible()
        with page.expect_response("**/agent/conversation/*"):
            check.click()
        expect(check).to_be_visible()
        nav = page.get_by_role("navigation")
        nav.get_by_role("link", name="知识库", exact=True).click()
        page.wait_for_url("**/knowledge.html")
        ready = True
        nav.get_by_role("link", name="对话", exact=True).click()
        page.wait_for_url("**/app.html")
        expect(log).to_contain_text("整理完成，查看学习资料")
        assert log.evaluate("(el) => el.scrollTop") == 0
        updates = page.get_by_role("button", name="查看新消息")
        updates.click()
        assert log.evaluate("(el) => el.scrollTop") > 0
        expect(updates).to_be_hidden()


def test_history_finds_title_and_first_message_and_recovers_from_network_error(chat_url):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page(service_workers="block")
        page.set_default_timeout(5000)
        expect = playwright.expect
        page.goto(f"{chat_url}/login.html?mode=register")
        page.locator("#auth-username").fill("history_search")
        page.locator("#auth-password").fill("WorkbenchSearch123")
        page.locator("#auth-submit").click()
        page.wait_for_url("**/app.html")
        composer = page.locator("#agent-input")
        send = page.locator("#agent-send")
        title = "复习计划"
        query = "倒排索引"
        expect(send).to_be_enabled()
        composer.fill("请解释一下" + query)
        send.click()
        history = page.locator("#history-list")
        expect(history).to_contain_text(query)
        page.once("dialog", lambda dialog: dialog.accept(title))
        history.get_by_role("button", name="改名").click()
        expect(history).to_contain_text(title)

        search = page.get_by_role("searchbox", name="搜索历史会话")
        page.route("**/agent/conversations?*", lambda route: route.abort())
        search.fill(query)
        retry = page.get_by_role("button", name="重新加载")
        expect(retry).to_be_visible()
        page.unroute("**/agent/conversations?*")
        retry.click()
        expect(retry).to_be_hidden()
        expect(history.get_by_role("button", name=title)).to_be_visible()
        search.fill("不存在的关键词")
        expect(page.get_by_role("status").filter(has_text="没有匹配的会话")).to_be_visible()
        search.fill(title)
        expect(history.get_by_role("button", name=title)).to_be_visible()


@pytest.mark.parametrize("configured", [False, True])
def test_empty_opening_and_books_reflect_weread_availability(chat_url, monkeypatch, configured):
    from app.core.config import settings

    monkeypatch.setattr(settings, "weread_api_key", "test-key" if configured else "")
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page(service_workers="block", **runtime.devices["iPhone 13"])
        page.set_default_timeout(5000)
        expect = playwright.expect
        page.goto(f"{chat_url}/login.html?mode=register")
        page.locator("#auth-username").fill("sync_available" if configured else "sync_unavailable")
        page.locator("#auth-password").fill("WorkbenchSync123")
        page.locator("#auth-submit").click()
        page.wait_for_url("**/app.html")
        log = page.locator("#agent-log")
        expect(log.get_by_role("button", name="试试记一条")).to_be_visible()
        if configured:
            expect(log).to_contain_text("同步微信读书")
        else:
            expect(log).not_to_contain_text("微信读书")

        page.get_by_role("navigation").get_by_role("link", name="书籍", exact=True).click()
        page.wait_for_url("**/books.html")
        sync = page.get_by_role("button", name="同步微信读书", exact=True)
        if configured:
            expect(sync).to_be_visible()
            expect(sync).to_be_enabled()
        else:
            expect(sync).to_be_hidden()
            expect(page.get_by_text("同步需要管理员先配置微信读书 API Key。")).to_be_visible()
            page.get_by_role("link", name="手动记录").click()
            page.wait_for_url("**/knowledge.html")
            expect(page.get_by_role("heading", name="录入知识")).to_be_visible()
