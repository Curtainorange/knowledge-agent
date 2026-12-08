"""对话工作台浏览器回归。"""

import os

import pytest

from tests.test_reader_browser import reader_url


def test_failed_send_retains_original_text_and_can_retry(reader_url):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page(service_workers="block")
        page.set_default_timeout(5000)
        expect = playwright.expect
        page.goto(f"{reader_url}/login.html?mode=register")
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
def test_conversation_switch_waits_and_preserves_drafts(reader_url, mobile):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        options = runtime.devices["iPhone 13"] if mobile else {}
        page = browser.new_page(service_workers="block", **options)
        expect = playwright.expect
        page.goto(f"{reader_url}/login.html?mode=register")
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
        row = page.locator(".history-item").first
        opener = row.get_by_role("button", name="帮我记一下：覆盖索引可以减少回表。")
        opener.focus()
        page.keyboard.press("Enter")
        expect(log).to_contain_text("已记下")
        expect(composer).to_have_value("旧会话草稿")
