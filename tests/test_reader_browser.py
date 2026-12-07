"""阅读器窄屏端到端回归：真实浏览器访问 FastAPI 和隔离测试库。"""

import os
import socket
import threading
import time

import pytest
import uvicorn


@pytest.fixture
def reader_url(client):
    # client 夹具已启动应用并安装测试数据库依赖；这里仅增加 HTTP 入口。
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            client.app, lifespan="off", log_level="warning", access_log=False,
        ))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started, "浏览器测试 HTTP 服务未启动"
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive(), "浏览器测试 HTTP 服务未退出"


def test_mobile_reader_can_reopen_excerpt(reader_url):
    playwright = pytest.importorskip("playwright.sync_api", reason="需安装 browser 测试依赖")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page(**runtime.devices["iPhone 13"])
        page.set_default_timeout(5000)
        expect = playwright.expect
        quote = "这段原文用于验证手机阅读器能回到已保存的摘录。"
        page.goto(f"{reader_url}/login.html?next=books.html")
        page.locator("#auth-toggle").click()
        page.locator("#auth-username").fill("reader_mobile_browser")
        page.locator("#auth-password").fill("ReaderTest123")
        page.locator("#auth-submit").click()
        page.wait_for_url("**/books.html")

        page.locator("#file-input").set_input_files({
            "name": "browser-reader.txt",
            "mimeType": "text/plain",
            "buffer": f"第一章 测试\n\n{quote}\n\n第二章 结论\n\n看看另一章。".encode(),
        })
        page.locator("#book-list .book-item").first.click()
        body = page.locator("#reader-body")
        expect(body).to_contain_text(quote)
        body.evaluate("""(element, quote) => {
            const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
            while (walker.nextNode()) {
                const node = walker.currentNode;
                const start = node.textContent.indexOf(quote);
                if (start < 0) continue;
                const range = document.createRange();
                range.setStart(node, start);
                range.setEnd(node, start + quote.length);
                const selection = window.getSelection();
                selection.removeAllRanges();
                selection.addRange(range);
                return;
            }
            throw new Error("找不到摘录原文");
        }""", quote)
        body.dispatch_event("mouseup")
        with page.expect_response(lambda response: (
            response.url.endswith("/notes") and response.request.method == "POST"
        )) as saved:
            page.locator("#selection-pop [data-act=excerpt]").click()
        assert saved.value.ok

        page.reload()
        expect(page.locator("#notes-count")).to_have_text("1")
        page.locator("#btn-notes").click()
        note = page.locator("#notes-list .note-card")
        expect(note).to_contain_text(quote)
        note.click()
        expect(page.locator("#notes-panel")).to_be_hidden()
        expect(body.locator("mark.flash")).to_have_text(quote)

        for width, height in ((320, 640), (844, 390)):
            page.set_viewport_size({"width": width, "height": height})
            expect(page.locator("#btn-notes")).to_be_in_viewport(ratio=1)
            page.locator("#btn-more").click()
            page.locator("#more-settings").click()
            expect(page.locator("#reader-settings")).to_be_visible()
            page.locator("#settings-close").click()
        browser.close()
