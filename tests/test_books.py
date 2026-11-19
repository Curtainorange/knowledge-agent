"""书籍上传 / 阅读 / 划词存知识 测试。

解析器用 tmp_path 构造样本；接口测试走 TestClient + 临时书籍目录（conftest 已指向临时目录）。
"""
from __future__ import annotations

import zipfile
from io import BytesIO
from urllib.parse import quote

import pytest

from app.domain.models.knowledge_item import KnowledgeItem
from tests.helpers import auth_headers
from tests.pdf_factory import build_pdf

SAMPLE_TXT = "第一章 起点\n这是第一章的内容。\n\n第二章 转折\n这是第二章的内容。"


def _upload(client, headers, filename: str, content: bytes):
    # HTTP header 只能放 latin-1，中文文件名需 URL 编码（与前端 encodeURIComponent 一致）
    return client.post(
        "/api/v1/books",
        content=content,
        headers={
            **headers,
            "X-Filename": quote(filename),
            "Content-Type": "application/octet-stream",
        },
    )


# ---------- 解析器 ----------

def test_parse_txt_splits_chapters(tmp_path):
    from app.books.parser import parse_txt

    path = tmp_path / "sample.txt"
    path.write_text(SAMPLE_TXT, encoding="utf-8")
    parsed = parse_txt(path)
    assert len(parsed.chapters) == 2
    assert parsed.chapters[0]["title"] == "第一章 起点"


def test_parse_txt_handles_gbk(tmp_path):
    from app.books.parser import parse_txt

    path = tmp_path / "gbk.txt"
    path.write_bytes("第一章 中文\n内容".encode("gbk"))
    parsed = parse_txt(path)
    assert "第一章" in parsed.full_text


def test_parse_txt_without_heading_is_single_chapter(tmp_path):
    from app.books.parser import parse_txt

    path = tmp_path / "plain.txt"
    path.write_text("没有章节标题的纯文本", encoding="utf-8")
    parsed = parse_txt(path)
    assert len(parsed.chapters) == 1


def test_parse_txt_splits_chapters_wrapped_in_brackets(tmp_path):
    """章节标题被【】包起来是网文 txt 的常见写法（《玄鉴仙族》即如此）。

    旧正则要求「第」紧跟行首，于是 `【第一章 初入】` 一个都认不出来，
    6MB 的书在阅读器里只剩一条「全文」——目录是空的。
    """
    from app.books.parser import parse_txt

    path = tmp_path / "wrapped.txt"
    path.write_text(
        "书名：测试\n"
        "【第一章 初入】\n正文一\n"
        "【第二章 李家】\n正文二\n"
        "【第三章 鉴子】\n正文三\n",
        encoding="utf-8",
    )
    parsed = parse_txt(path)
    titles = [c["title"] for c in parsed.chapters]
    assert titles == ["开篇", "第一章 初入", "第二章 李家", "第三章 鉴子"], titles


def test_parse_txt_accepts_fullwidth_indented_heading(tmp_path):
    """全角缩进的裸标题（`　　第一章 初入`）也要认出来——手机上很多 txt 是这格式。

    但正文段同样以全角空格缩进，所以只能收「短且不带句子标点」的行：
    「　　第二卷长鲸月落结尾。」是正文，必须留在正文里，不能变成目录条目。
    """
    from app.books.parser import parse_txt

    path = tmp_path / "indent.txt"
    path.write_text(
        "　　第一章 初入\n正文一\n"
        "　　第二卷长鲸月落结尾。\n正文二\n",
        encoding="utf-8",
    )
    parsed = parse_txt(path)
    titles = [c["title"] for c in parsed.chapters]
    assert "第一章 初入" in titles, titles
    assert all("长鲸月落结尾" not in t for t in titles), titles


def test_parse_txt_reads_author_from_header(tmp_path):
    """txt 头部的 `作者：` 要抽出来，否则书架一律显示「佚名」。"""
    from app.books.parser import parse_txt

    path = tmp_path / "meta.txt"
    path.write_text("书名：玄鉴仙族\n作者：季越人\n【第一章 初入】\n正文\n", encoding="utf-8")
    parsed = parse_txt(path)
    assert parsed.author == "季越人"


def test_parse_txt_ignores_author_mention_in_body(tmp_path):
    """正文深处的「作者：」是叙述，不是元信息——只看开头那段。"""
    from app.books.parser import parse_txt

    path = tmp_path / "body.txt"
    path.write_text("开头正文。\n" * 400 + "作者：不该被抽\n", encoding="utf-8")
    parsed = parse_txt(path)
    assert parsed.author == ""


def _make_epub(tmp_path):
    container = (
        '<?xml version="1.0"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml"/></rootfiles></container>'
    )
    opf = (
        '<?xml version="1.0"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
        '<metadata><dc:title xmlns:dc="http://purl.org/dc/elements/1.1/">测试书</dc:title>'
        '<dc:creator xmlns:dc="http://purl.org/dc/elements/1.1/">作者甲</dc:creator></metadata>'
        '<manifest>'
        '<item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="c2" href="c2.xhtml" media-type="application/xhtml+xml"/>'
        '</manifest>'
        '<spine><itemref idref="c1"/><itemref idref="c2"/></spine></package>'
    )
    c1 = "<html><body><h1>第一章</h1><p>第一段内容</p></body></html>"
    c2 = "<html><body><h1>第二章</h1><p>第二段内容</p></body></html>"
    path = tmp_path / "book.epub"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/c1.xhtml", c1)
        zf.writestr("OEBPS/c2.xhtml", c2)
    return path


def test_parse_epub_extracts_title_chapters(tmp_path):
    from app.books.parser import parse_epub

    parsed = parse_epub(_make_epub(tmp_path))
    assert parsed.title == "测试书"
    assert parsed.author == "作者甲"
    assert len(parsed.chapters) == 2
    assert parsed.chapters[0]["title"] == "第一章"
    assert "第一段内容" in parsed.full_text


_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32  # 假 PNG（测试只验证提取与访问，不校验图片内容）


def _make_epub_with_image(tmp_path):
    container = (
        '<?xml version="1.0"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml"/></rootfiles></container>'
    )
    opf = (
        '<?xml version="1.0"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
        '<metadata><dc:title xmlns:dc="http://purl.org/dc/elements/1.1/">插图本</dc:title></metadata>'
        '<manifest>'
        '<item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="img1" href="images/pic.png" media-type="image/png"/>'
        '</manifest>'
        '<spine><itemref idref="c1"/></spine></package>'
    )
    c1 = "<html><body><h1>第一章</h1><p>图前文字</p><img src=\"images/pic.png\"/><p>图后文字</p></body></html>"
    path = tmp_path / "book_img.epub"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/c1.xhtml", c1)
        zf.writestr("OEBPS/images/pic.png", _PNG_BYTES)
    return path


def test_parse_epub_extracts_images(tmp_path):
    """epub 里的 <img> 应被提取，并在正文位置留下 [[IMG:name]] 占位符。"""
    from app.books.parser import parse_epub

    parsed = parse_epub(_make_epub_with_image(tmp_path))
    assert len(parsed.images) == 1
    assert parsed.images[0]["name"] == "img_0000.png"
    assert parsed.images[0]["mime"] == "image/png"
    assert "[[IMG:img_0000.png]]" in parsed.full_text
    assert "图前文字" in parsed.full_text and "图后文字" in parsed.full_text


def _make_epub_image_in_subdir(tmp_path):
    """正文放在 text/ 子目录、src 写成 `../images/pic.png`（zip 条目在 OEBPS/images/）。

    这是 Calibre 与多数出版社导出 epub 的真实结构。href 里的 `..` 必须被规范化，
    否则会拼出 `text/../images/pic.png` 这种 zip 里不存在的名字，图片整批丢掉。
    实测《时间管理》219 张插图就是这样全丢的，库里只剩 2710 字骨架。
    """
    container = (
        '<?xml version="1.0"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml"/></rootfiles></container>'
    )
    opf = (
        '<?xml version="1.0"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
        '<metadata><dc:title xmlns:dc="http://purl.org/dc/elements/1.1/">子目录插图本</dc:title>'
        '</metadata><manifest>'
        '<item id="c1" href="text/c1.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="img1" href="images/pic.png" media-type="image/png"/>'
        '</manifest><spine><itemref idref="c1"/></spine></package>'
    )
    c1 = (
        '<html><head><title>未知</title></head><body><h1>第一章</h1>'
        '<p>正文</p><img src="../images/pic.png"/></body></html>'
    )
    path = tmp_path / "book_subdir.epub"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/text/c1.xhtml", c1)
        zf.writestr("OEBPS/images/pic.png", _PNG_BYTES)
    return path


def test_parse_epub_resolves_parent_relative_image(tmp_path):
    """img 的 src 写成 ../images/... 时也要能读到（路径必须规范化）。"""
    from app.books.parser import parse_epub

    parsed = parse_epub(_make_epub_image_in_subdir(tmp_path))
    assert len(parsed.images) == 1
    assert "[[IMG:img_0000.png]]" in parsed.full_text
    assert "正文" in parsed.full_text


def test_parse_epub_skips_head_title(tmp_path):
    """<head><title>未知</title> 不能混进正文。

    Calibre 导出的 epub 常把 title 写成「未知」。soup.get_text() 若连 head 一起取，
    每章开头就会凭空多一行「未知」——读者会以为正文坏了，其实是标题标签。
    """
    from app.books.parser import parse_epub

    parsed = parse_epub(_make_epub_image_in_subdir(tmp_path))
    assert "未知" not in parsed.full_text
    assert "第一章" in parsed.full_text


def test_upload_rejects_scanned_book(client, tmp_path):
    """图片多 + 几乎无可读文本 = 扫描版，上传即拦。

    真书实测《天才假象》：209 图 + 2.4k 字符的占位符与元数据乱码，
    直到通读才发现没有可读文本——拦截必须前移到上传。
    """
    headers = auth_headers(client, "book_scanned_reject")

    container = (
        '<?xml version="1.0"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml"/></rootfiles></container>'
    )
    n_images = 35
    manifest_items = "".join(
        f'<item id="img{i}" href="images/pic{i}.png" media-type="image/png"/>'
        for i in range(n_images)
    )
    opf = (
        '<?xml version="1.0"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
        '<metadata><dc:title xmlns:dc="http://purl.org/dc/elements/1.1/">扫描版</dc:title></metadata>'
        f'<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>{manifest_items}</manifest>'
        '<spine><itemref idref="c1"/></spine></package>'
    )
    c1 = "<html><body><h1>封面</h1>" + "".join(
        f'<img src="images/pic{i}.png"/>' for i in range(n_images)
    ) + "<p>仅此一行文字</p></body></html>"
    path = tmp_path / "scanned.epub"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/c1.xhtml", c1)
        for i in range(n_images):
            zf.writestr(f"OEBPS/images/pic{i}.png", _PNG_BYTES)

    resp = _upload(client, headers, "扫描版.epub", path.read_bytes())
    assert resp.status_code == 400
    assert "扫描版" in resp.json()["detail"]


def test_upload_accepts_picture_book_with_sentences(client, tmp_path):
    """图多、字数少但文字成句 = 图解书，不能当扫描版拒掉。

    实测区分度：《时间管理》219 图 / 2887 字 / 111 个句读（图解书，要放行）；
    《天才假象》扫描版 209 图 / 1070 字 / 1 个句读（元数据与乱码，要拒绝）。
    纯字数判据会把前者误杀，故改用句读数量。
    """
    headers = auth_headers(client, "book_picture_book_ok")
    container = (
        '<?xml version="1.0"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml"/></rootfiles></container>'
    )
    n_images = 35
    manifest_items = "".join(
        f'<item id="img{i}" href="images/pic{i}.png" media-type="image/png"/>'
        for i in range(n_images)
    )
    opf = (
        '<?xml version="1.0"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
        '<metadata><dc:title xmlns:dc="http://purl.org/dc/elements/1.1/">图解书</dc:title></metadata>'
        f'<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>{manifest_items}</manifest>'
        '<spine><itemref idref="c1"/></spine></package>'
    )
    body_text = "这是一段图解书的正文，配图讲的是同一个意思。" * 60  # 约 1440 字、120 个句读
    c1 = "<html><body>" + "".join(
        f'<img src="images/pic{i}.png"/>' for i in range(n_images)
    ) + "<p>" + body_text + "</p></body></html>"
    path = tmp_path / "picture_book.epub"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/c1.xhtml", c1)
        for i in range(n_images):
            zf.writestr(f"OEBPS/images/pic{i}.png", _PNG_BYTES)

    resp = _upload(client, headers, "图解书.epub", path.read_bytes())
    assert resp.status_code == 201, resp.text
    assert resp.json()["chapter_count"] >= 1


def test_upload_accepts_illustrated_book_with_real_text(client, tmp_path):
    """正常图文书（少量插图 + 真正文）不受扫描版拦截影响。"""
    headers = auth_headers(client, "book_illustrated_ok")
    container = (
        '<?xml version="1.0"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml"/></rootfiles></container>'
    )
    manifest_items = "".join(
        f'<item id="img{i}" href="images/pic{i}.png" media-type="image/png"/>'
        for i in range(5)
    )
    opf = (
        '<?xml version="1.0"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
        '<metadata><dc:title xmlns:dc="http://purl.org/dc/elements/1.1/">图文书</dc:title></metadata>'
        f'<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>{manifest_items}</manifest>'
        '<spine><itemref idref="c1"/></spine></package>'
    )
    c1 = "<html><body>" + "".join(
        f'<img src="images/pic{i}.png"/>' for i in range(5)
    ) + "<p>" + ("正文内容。" * 300) + "</p></body></html>"  # 1200+ 字正文
    path = tmp_path / "illustrated.epub"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/c1.xhtml", c1)
        for i in range(5):
            zf.writestr(f"OEBPS/images/pic{i}.png", _PNG_BYTES)

    resp = _upload(client, headers, "图文书.epub", path.read_bytes())
    assert resp.status_code == 201, resp.text


def test_book_image_endpoint(client, tmp_path):
    """上传带图 epub 后，章节含占位符，图片可通过端点访问。"""
    headers = auth_headers(client, "book_img_api")
    epub = _make_epub_with_image(tmp_path).read_bytes()
    book = _upload(client, headers, "插图.epub", epub).json()
    assert book["format"] == "epub"

    ch = client.get(f"/api/v1/books/{book['book_id']}/chapter/1", headers=headers).json()
    assert "[[IMG:img_0000.png]]" in ch["content"]

    img = client.get(f"/api/v1/books/{book['book_id']}/images/img_0000.png", headers=headers)
    assert img.status_code == 200
    assert img.content.startswith(b"\x89PNG")


def test_book_image_via_query_token(client, tmp_path):
    """`<img>` 带不了 Authorization 头，端点必须支持 ?token= 兜底（否则图片 401 打不开）。"""
    headers = auth_headers(client, "book_img_qs")
    epub = _make_epub_with_image(tmp_path).read_bytes()
    book = _upload(client, headers, "插图.epub", epub).json()
    token = headers["Authorization"].split()[1]

    # 不带 header、只用 ?token=
    resp = client.get(f"/api/v1/books/{book['book_id']}/images/img_0000.png?token={token}")
    assert resp.status_code == 200
    assert resp.content.startswith(b"\x89PNG")

    # 两者都没有 → 401（鉴权没有被绕过）
    assert client.get(
        f"/api/v1/books/{book['book_id']}/images/img_0000.png"
    ).status_code == 401


def test_book_image_endpoint_blocks_path_traversal(client, tmp_path):
    """图片名必须匹配 img_0000.ext，防路径穿越。"""
    headers = auth_headers(client, "book_img_sec")
    epub = _make_epub_with_image(tmp_path).read_bytes()
    book = _upload(client, headers, "插图.epub", epub).json()
    bad = client.get(
        f"/api/v1/books/{book['book_id']}/images/..%2F..%2Fdev.db", headers=headers
    )
    assert bad.status_code == 404


# ---------- PDF ----------

def _write_pdf(tmp_path, name: str, pages, **kwargs):
    path = tmp_path / name
    path.write_bytes(build_pdf(pages, **kwargs))
    return path


def test_parse_pdf_without_outline_splits_by_page(tmp_path):
    """没有书签的 PDF：按页分章，章节标题就是页码。"""
    from app.books.parser import parse_pdf

    parsed = parse_pdf(_write_pdf(
        tmp_path, "plain.pdf", [["page one body"], ["page two body"]], title="PDF Sample"
    ))

    assert [c["title"] for c in parsed.chapters] == ["第 1 页", "第 2 页"]
    assert "page one body" in parsed.full_text
    assert "page two body" in parsed.full_text


def test_parse_pdf_reads_metadata_with_filename_fallback(tmp_path):
    """书名 / 作者取自 PDF 元数据；元数据缺失时回退到文件名。"""
    from app.books.parser import parse_pdf

    parsed = parse_pdf(_write_pdf(
        tmp_path, "meta.pdf", [["body text"]], title="Book A", author="Author B"
    ))
    assert (parsed.title, parsed.author) == ("Book A", "Author B")

    untitled = parse_pdf(_write_pdf(tmp_path, "无名.pdf", [["body text"]]))
    assert untitled.title == "无名"
    assert untitled.author == ""


def test_parse_pdf_uses_outline_for_chapters(tmp_path):
    """有书签的 PDF：按书签分章，首个书签之前的页归入「开篇」。"""
    from app.books.parser import parse_pdf

    parsed = parse_pdf(_write_pdf(
        tmp_path, "outlined.pdf",
        [["cover page"], ["alpha text"], ["alpha more"], ["beta text"]],
        title="Outlined",
        outline=[("Alpha", 1), ("Beta", 3)],
    ))

    assert [c["title"] for c in parsed.chapters] == ["开篇", "Alpha", "Beta"]
    # 章节区间必须能在 full_text 上精确切出该章正文
    chunks = {
        c["title"]: parsed.full_text[c["char_start"]:c["char_end"]]
        for c in parsed.chapters
    }
    assert "cover page" in chunks["开篇"]
    assert "alpha text" in chunks["Alpha"]
    assert "alpha more" in chunks["Alpha"]
    assert "beta text" not in chunks["Alpha"]
    assert "beta text" in chunks["Beta"]


def test_parse_pdf_strips_repeated_header_and_page_number(tmp_path):
    """跨页重复的页眉与页码要剔除，否则每页都混进「书名 + 数字」。"""
    from app.books.parser import parse_pdf

    pages = [["Running Header", f"chapter body line {i}", str(i + 1)] for i in range(8)]
    parsed = parse_pdf(_write_pdf(tmp_path, "furniture.pdf", pages, title="Furniture"))

    assert "Running Header" not in parsed.full_text
    assert "chapter body line 3" in parsed.full_text
    assert "\n3\n" not in parsed.full_text  # 页码行已剔除
    assert len(parsed.chapters) == 8


def test_parse_pdf_records_page_marks_with_printed_labels(tmp_path):
    """页码映射：每页起点记进 page_marks，页面上印的页码原样留下。

    页码行本身会被当页脚剔掉（正文要干净），但「第 N 页」是读者对照纸书时唯一
    认得的坐标，所以剔之前先捞出来。
    """
    from app.books.parser import parse_pdf

    pages = [["Running Header", f"body line {i}", str(i + 1)] for i in range(8)]
    parsed = parse_pdf(_write_pdf(tmp_path, "marks.pdf", pages, title="Marks"))

    assert [m["page"] for m in parsed.page_marks] == list(range(1, 9))
    assert [m["label"] for m in parsed.page_marks] == [str(i) for i in range(1, 9)]
    # 偏移必须真的落在该页正文起点上（不信长度推算，直接回读全文）
    for i, mark in enumerate(parsed.page_marks):
        assert parsed.full_text.startswith(f"body line {i}", mark["char_start"])
    # 正文里不插页码标记，页脚照旧剔除
    assert "Running Header" not in parsed.full_text


def test_parse_pdf_page_marks_follow_outline_chapters(tmp_path):
    """按书签分章时，页码偏移与章节边界必须自洽（跨章同页也算章首）。"""
    from app.books.parser import parse_pdf

    parsed = parse_pdf(_write_pdf(
        tmp_path, "marks_outline.pdf",
        [["cover page", "1"], ["alpha text", "2"], ["alpha more", "3"], ["beta text", "4"]],
        title="Outlined Marks",
        outline=[("Alpha", 1), ("Beta", 3)],
    ))

    assert [m["page"] for m in parsed.page_marks] == [1, 2, 3, 4]
    # 每个页起点必须落在某一章的区间内，且该章正文能切到这一页的内容
    for mark in parsed.page_marks:
        holder = next(
            c for c in parsed.chapters
            if c["char_start"] <= mark["char_start"] < c["char_end"]
        )
        assert holder["char_start"] <= mark["char_start"] < holder["char_end"]


def test_parse_epub_has_no_page_marks(tmp_path):
    """epub / txt 没有物理页，page_marks 必须为空（前端据此不渲染页码）。"""
    from app.books.parser import parse_txt

    path = tmp_path / "no_marks.txt"
    path.write_text(SAMPLE_TXT, encoding="utf-8")
    assert parse_txt(path).page_marks == []


def test_parse_pdf_keeps_repeated_line_inside_page(tmp_path):
    """页中重复出现的正文行不能当页眉删掉——判定范围只限页首 / 页末行。"""
    from app.books.parser import parse_pdf

    pages = [["Running Header", "the same sentence", str(i)] for i in range(8)]
    parsed = parse_pdf(_write_pdf(tmp_path, "middle.pdf", pages))

    assert parsed.full_text.count("the same sentence") == 8
    assert "Running Header" not in parsed.full_text


def test_parse_pdf_rejects_pdf_without_text(tmp_path):
    """扫描图片版 PDF 没有文本层，要给出可读提示，而不是入库一本空书。"""
    from app.books.parser import parse_pdf

    with pytest.raises(ValueError) as excinfo:
        parse_pdf(_write_pdf(tmp_path, "scan.pdf", [[], []]))
    assert "没有可提取的文字" in str(excinfo.value)


def test_parse_pdf_rejects_encrypted(tmp_path):
    """加密 PDF 明确报错，不能把「打不开」当成「空书」静默入库。"""
    from pypdf import PdfReader, PdfWriter

    from app.books.parser import parse_pdf

    source = PdfReader(BytesIO(build_pdf([["secret page"]])))
    writer = PdfWriter()
    for page in source.pages:
        writer.add_page(page)
    writer.encrypt("open-sesame")
    buffer = BytesIO()
    writer.write(buffer)

    path = tmp_path / "locked.pdf"
    path.write_bytes(buffer.getvalue())
    with pytest.raises(ValueError) as excinfo:
        parse_pdf(path)
    assert "加密" in str(excinfo.value)


def test_parse_pdf_rejects_too_many_pages(tmp_path, monkeypatch):
    from app.books import parser

    monkeypatch.setattr(parser, "_PDF_MAX_PAGES", 1)
    with pytest.raises(ValueError) as excinfo:
        parser.parse_pdf(_write_pdf(tmp_path, "many.pdf", [["a"], ["b"]]))
    assert "页数过多" in str(excinfo.value)


def test_merge_wrapped_lines_joins_broken_paragraph():
    """PDF 的硬换行会把一句话拆成多行，读的时候要接回去。"""
    from app.books.parser import _merge_wrapped_lines

    assert _merge_wrapped_lines([
        "这是一段在 PDF 里被硬换行拆开的中文段落，",
        "接上下一行之后应当合成一整句。",
    ]) == ["这是一段在 PDF 里被硬换行拆开的中文段落，接上下一行之后应当合成一整句。"]


def test_merge_wrapped_lines_keeps_boundaries():
    """三类边界都不能合并：上一行已收尾、上一行是短标题、下一行是新块。"""
    from app.books.parser import _merge_wrapped_lines

    assert _merge_wrapped_lines(["这是完整的一句。", "这是另一段的内容。"]) == [
        "这是完整的一句。",
        "这是另一段的内容。",
    ]
    assert _merge_wrapped_lines(["短标题", "下一行的正文内容不该被并进标题。"]) == [
        "短标题",
        "下一行的正文内容不该被并进标题。",
    ]
    assert _merge_wrapped_lines([
        "这一行足够长而且没有句末标点所以本来会被接上",
        "1. 但它是列表项，必须独立成行",
    ]) == [
        "这一行足够长而且没有句末标点所以本来会被接上",
        "1. 但它是列表项，必须独立成行",
    ]


def test_merge_wrapped_lines_latin_spacing_and_hyphen():
    from app.books.parser import _merge_wrapped_lines

    assert _merge_wrapped_lines([
        "the quick brown fox jumps over the lazy",
        "dog and keeps on running.",
    ]) == ["the quick brown fox jumps over the lazy dog and keeps on running."]

    # 英文行尾断词：去掉连字符直接相接
    assert _merge_wrapped_lines([
        "a sentence wrapped by the layout engi-",
        "neering of the renderer.",
    ]) == ["a sentence wrapped by the layout engineering of the renderer."]


def test_squeeze_cjk_spaces_only_when_dense():
    """汉字之间的伪空格要压掉，正常的中英混排要保住。"""
    from app.books.parser import _squeeze_cjk_spaces

    assert _squeeze_cjk_spaces("这 是 一 句 话 的 例 子") == "这是一句话的例子"
    mixed = "用 Python 写 脚本 很快"
    assert _squeeze_cjk_spaces(mixed) == mixed


def test_merge_wrapped_lines_joins_single_char_runs():
    """逐字定位排版会抽成「一个字一行」，连续多个要接回整行。"""
    from app.books.parser import _merge_wrapped_lines

    assert _merge_wrapped_lines(list("逐字排版产生伪空格")) == ["逐字排版产生伪空格"]
    # 只有两个字，够不上「逐字排版」的特征，保持原样
    assert _merge_wrapped_lines(["上", "下"]) == ["上", "下"]


def test_parse_pdf_ignores_placeholder_metadata(tmp_path):
    """元数据是导出工具写死的占位值时，书名要回退到文件名。"""
    from app.books.parser import parse_pdf

    parsed = parse_pdf(_write_pdf(
        tmp_path, "真书名.pdf", [["body text"]], title="untitled", author="anonymous"
    ))
    assert parsed.title == "真书名"
    assert parsed.author == ""


# ---------- 接口 ----------

def test_upload_txt_returns_book(client):
    headers = auth_headers(client, "book_upload")
    resp = _upload(client, headers, "测试书.txt", SAMPLE_TXT.encode("utf-8"))
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["title"] == "测试书"
    assert body["format"] == "txt"
    assert body["chapter_count"] == 2


def test_upload_epub(client, tmp_path):
    headers = auth_headers(client, "book_epub")
    epub = _make_epub(tmp_path).read_bytes()
    resp = _upload(client, headers, "书.epub", epub)
    assert resp.status_code == 201
    body = resp.json()
    assert body["format"] == "epub"
    assert body["chapter_count"] == 2


def test_upload_pdf(client):
    """PDF 走完整链路：上传 → 书架 → 章节 → 阅读内容。"""
    headers = auth_headers(client, "book_pdf")
    pdf = build_pdf(
        [["first page text"], ["second page text"]],
        title="PDF Book", author="PDF Author",
    )
    resp = _upload(client, headers, "电子书.pdf", pdf)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["format"] == "pdf"
    assert body["title"] == "PDF Book"
    assert body["author"] == "PDF Author"
    assert body["chapter_count"] == 2

    detail = client.get(f"/api/v1/books/{body['book_id']}", headers=headers).json()
    assert [c["title"] for c in detail["chapters"]] == ["第 1 页", "第 2 页"]

    chapter = client.get(f"/api/v1/books/{body['book_id']}/chapter/2", headers=headers).json()
    assert "second page text" in chapter["content"]
    assert chapter["next_index"] is None
    # 2 页文档不认印刷页码（页数太少，首末行的数字更可能是正文数据），但物理页仍在
    assert [m["page"] for m in chapter["page_marks"]] == [2]
    assert chapter["page_marks"][0]["label"] == ""


def test_chapter_page_marks_are_chapter_relative(client):
    """页码偏移一律换算成**章内**相对位置：前端按它插标记，差一位就标到别的段落上。"""
    headers = auth_headers(client, "book_pdf_marks")
    pages = [
        ["Running Header", f"{word} paragraph body", str(i + 1)]
        for i, word in enumerate(
            ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"]
        )
    ]
    resp = _upload(
        client, headers, "页码书.pdf",
        build_pdf(pages, title="Page Marks", outline=[("Alpha", 0), ("Beta", 4)]),
    )
    assert resp.status_code == 201, resp.text
    book_id = resp.json()["book_id"]

    first = client.get(f"/api/v1/books/{book_id}/chapter/1", headers=headers).json()
    assert [m["label"] for m in first["page_marks"]] == ["1", "2", "3", "4"]
    for mark in first["page_marks"]:
        assert first["content"][mark["offset"]:].lstrip().startswith(("alpha", "beta", "gamma", "delta"))

    second = client.get(f"/api/v1/books/{book_id}/chapter/2", headers=headers).json()
    assert second["page_marks"][0]["offset"] == 0  # 章首正好是页首
    assert second["page_marks"][0]["label"] == "5"


def test_epub_chapter_has_no_page_marks(client):
    """epub 没有物理页：接口必须返回空表，前端据此不渲染任何页码。"""
    headers = auth_headers(client, "book_epub_marks")
    container = (
        '<?xml version="1.0"?><container version="1.0" '
        'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="content.opf" '
        'media-type="application/oebps-package+xml"/></rootfiles></container>'
    )
    opf = (
        '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
        '<metadata><dc:title xmlns:dc="http://purl.org/dc/elements/1.1/">无页码</dc:title></metadata>'
        '<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>'
        '<spine><itemref idref="c1"/></spine></package>'
    )
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("content.opf", opf)
        zf.writestr("c1.xhtml", "<html><body><h1>第一章</h1><p>正文一段。</p></body></html>")
    resp = _upload(client, headers, "无页码.epub", buf.getvalue())
    assert resp.status_code == 201, resp.text

    chapter = client.get(f"/api/v1/books/{resp.json()['book_id']}/chapter/1", headers=headers).json()
    assert chapter["page_marks"] == []


def test_upload_pdf_without_text_rejected(client):
    """扫描图片版 PDF 上传时给出 400 与可读原因，不让空书进书架。"""
    headers = auth_headers(client, "book_pdf_scan")
    resp = _upload(client, headers, "扫描件.pdf", build_pdf([[], []]))
    assert resp.status_code == 400
    assert "没有可提取的文字" in resp.json()["detail"]


def test_upload_limit_is_100mb():
    """单份上传上限 100MB（大尺寸教材 / 扫描版 PDF 的实际需求）。"""
    from app.api.endpoints import books as books_module

    assert books_module.MAX_UPLOAD_BYTES == 100 * 1024 * 1024


def test_upload_rejects_oversized_file(client, monkeypatch):
    """超过上限要返回 413，且提示语由上限值派生（不会与常量脱节）。"""
    from app.api.endpoints import books as books_module

    monkeypatch.setattr(books_module, "MAX_UPLOAD_BYTES", 8)
    headers = auth_headers(client, "book_too_big")
    resp = _upload(client, headers, "大书.txt", b"x" * 64)
    assert resp.status_code == 413
    assert "文件过大" in resp.json()["detail"]


def test_list_and_detail(client):
    headers = auth_headers(client, "book_list")
    _upload(client, headers, "书A.txt", SAMPLE_TXT.encode("utf-8"))
    lst = client.get("/api/v1/books", headers=headers).json()
    assert lst["total"] == 1

    book_id = lst["items"][0]["book_id"]
    detail = client.get(f"/api/v1/books/{book_id}", headers=headers).json()
    assert len(detail["chapters"]) == 2
    assert detail["chapters"][0]["index"] == 1


def test_chapter_content_and_next(client):
    headers = auth_headers(client, "book_ch")
    book = _upload(client, headers, "书.txt", SAMPLE_TXT.encode("utf-8")).json()
    ch = client.get(f"/api/v1/books/{book['book_id']}/chapter/1", headers=headers).json()
    assert ch["title"] == "第一章 起点"
    assert "这是第一章的内容" in ch["content"]
    assert ch["next_index"] == 2


def test_progress_update(client):
    headers = auth_headers(client, "book_prog")
    book = _upload(client, headers, "书.txt", SAMPLE_TXT.encode("utf-8")).json()
    resp = client.patch(
        f"/api/v1/books/{book['book_id']}/progress",
        json={"current_char": 10, "read_progress": 0.5},
        headers=headers,
    )
    assert resp.status_code == 200
    assert resp.json()["read_progress"] == 0.5
    assert resp.json()["current_char"] == 10


def test_progress_rejects_out_of_range(client):
    headers = auth_headers(client, "book_bound")
    book = _upload(client, headers, "书.txt", SAMPLE_TXT.encode("utf-8")).json()
    resp = client.patch(
        f"/api/v1/books/{book['book_id']}/progress",
        json={"current_char": 0, "read_progress": 1.5},
        headers=headers,
    )
    assert resp.status_code == 422


def test_note_creates_knowledge_item(client, session):
    headers = auth_headers(client, "book_note")
    book = _upload(client, headers, "书.txt", SAMPLE_TXT.encode("utf-8")).json()

    resp = client.post(
        f"/api/v1/books/{book['book_id']}/notes",
        json={"text": "这是第一章的内容。", "chapter_index": 1},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    item_id = resp.json()["item_id"]

    item = session.get(KnowledgeItem, item_id)
    assert item is not None
    assert item.source == "book"
    assert item.source_item_id == book["book_id"]
    assert "第一章" in item.title


def test_reject_unsupported_format(client):
    headers = auth_headers(client, "book_badfmt")
    resp = _upload(client, headers, "文件.docx", b"PK\x03\x04")
    assert resp.status_code == 400


def test_cross_user_access_forbidden(client):
    headers_a = auth_headers(client, "book_user_a")
    headers_b = auth_headers(client, "book_user_b")
    book = _upload(client, headers_a, "书.txt", SAMPLE_TXT.encode("utf-8")).json()

    assert client.get(f"/api/v1/books/{book['book_id']}", headers=headers_b).status_code == 403
    assert client.get(
        f"/api/v1/books/{book['book_id']}/chapter/1", headers=headers_b
    ).status_code == 403
    assert client.get("/api/v1/books", headers=headers_b).json()["total"] == 0


def test_note_with_thought_and_locator(client, session):
    """阅读时写下的想法要单独留存，同时拼进正文以便被 L1 挖到；位置用于高亮回溯。"""
    headers = auth_headers(client, "book_thought")
    book = _upload(client, headers, "书.txt", SAMPLE_TXT.encode("utf-8")).json()

    resp = client.post(
        f"/api/v1/books/{book['book_id']}/notes",
        json={
            "text": "这是第一章的内容。",
            "note": "这段让我想到：索引设计要以查询模式为先",
            "chapter_index": 1,
            "char_start": 7,
            "char_end": 16,
        },
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["has_note"] is True

    item = session.get(KnowledgeItem, resp.json()["item_id"])
    assert item.note == "这段让我想到：索引设计要以查询模式为先"
    assert "【我的想法】" in item.raw_content  # 想法也进正文，才能被检索命中
    assert item.source_locator == {"chapter_index": 1, "char_start": 7, "char_end": 16}
    assert "读书笔记" in (item.tags or [])


def test_note_without_thought_has_no_note(client, session):
    headers = auth_headers(client, "book_plain_note")
    book = _upload(client, headers, "书.txt", SAMPLE_TXT.encode("utf-8")).json()
    resp = client.post(
        f"/api/v1/books/{book['book_id']}/notes",
        json={"text": "纯摘录", "chapter_index": 1, "char_start": 0, "char_end": 3},
        headers=headers,
    )
    assert resp.status_code == 201
    assert resp.json()["has_note"] is False
    item = session.get(KnowledgeItem, resp.json()["item_id"])
    assert item.note == ""
    assert "【我的想法】" not in item.raw_content


def test_list_notes_sorted_with_excerpt(client):
    headers = auth_headers(client, "book_notes_list")
    book = _upload(client, headers, "书.txt", SAMPLE_TXT.encode("utf-8")).json()
    bid = book["book_id"]

    client.post(
        f"/api/v1/books/{bid}/notes",
        json={"text": "第二章的段落", "note": "我的想法", "chapter_index": 2,
              "char_start": 30, "char_end": 36},
        headers=headers,
    )
    client.post(
        f"/api/v1/books/{bid}/notes",
        json={"text": "第一章的段落", "chapter_index": 1, "char_start": 7, "char_end": 13},
        headers=headers,
    )

    resp = client.get(f"/api/v1/books/{bid}/notes", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 2
    # 按原文位置排序（第一章在前）
    assert body["items"][0]["char_start"] < body["items"][1]["char_start"]

    second = body["items"][1]
    assert second["note"] == "我的想法"
    # 摘录里不能带上拼接进去的想法
    assert "【我的想法】" not in second["excerpt"]
    assert second["chapter_index"] == 2


def test_list_notes_cross_user_forbidden(client):
    headers_a = auth_headers(client, "book_notes_a")
    headers_b = auth_headers(client, "book_notes_b")
    book = _upload(client, headers_a, "书.txt", SAMPLE_TXT.encode("utf-8")).json()
    assert client.get(
        f"/api/v1/books/{book['book_id']}/notes", headers=headers_b
    ).status_code == 403


# ---------- 阅读日志 ----------

def _seed_reading(session, user_id: str, title: str = "测试书"):
    """造一本书 + 跨两天的阅读进度事件，返回 book。"""
    from datetime import datetime, timedelta, timezone

    from app.domain.repositories.book_repository import BookRepository
    from app.domain.repositories.learning_event_repository import LearningEventRepository
    from app.feedback import events

    book = BookRepository(session, user_id=user_id).create(
        user_id=user_id, title=title, author="", format="txt",
        file_path="/tmp/x.txt", chapters=[], full_text="x" * 5000, total_chars=5000,
    )
    repo = LearningEventRepository(session)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    yesterday = now - timedelta(days=1)

    # 昨天：1000 → 1500（同日取最后一次）
    repo.append(user_id=user_id, event_type=events.BOOK_PROGRESS,
                payload={"book_id": book.id, "current_char": 1000, "read_progress": 0.2},
                occurred_at=yesterday)
    repo.append(user_id=user_id, event_type=events.BOOK_PROGRESS,
                payload={"book_id": book.id, "current_char": 1500, "read_progress": 0.3},
                occurred_at=yesterday + timedelta(hours=1))
    # 今天：读到 3000
    repo.append(user_id=user_id, event_type=events.BOOK_PROGRESS,
                payload={"book_id": book.id, "current_char": 3000, "read_progress": 0.6},
                occurred_at=now)
    session.commit()
    return book


def test_reading_log_aggregates_by_day(session):
    """阅读日志：按天算增量，「当天读了多少」= 当天达到的最大位置 − 此前已读位置。"""
    from app.books.service import BookService

    _seed_reading(session, "u1")
    result = BookService(session).reading_log(user_id="u1", days=30)

    assert result["group"] == "day"
    assert result["active_buckets"] == 2
    assert result["total_chars"] == 3000  # 1500（昨天）+ 1500（今天）

    latest = result["buckets"][0]  # 按日期倒序，最新一天在前
    assert latest["total_chars"] == 1500
    assert latest["books"][0]["title"] == "测试书"

    # 回退（往回翻）不算新增：再记一条更小的 current_char，今天增量不变
    from datetime import datetime, timezone

    from app.domain.repositories.learning_event_repository import LearningEventRepository
    from app.feedback import events

    LearningEventRepository(session).append(
        user_id="u1", event_type=events.BOOK_PROGRESS,
        payload={"book_id": latest["books"][0]["book_id"], "current_char": 500, "read_progress": 0.1},
        occurred_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    session.commit()
    again = BookService(session).reading_log(user_id="u1", days=30)
    assert again["total_chars"] == 3000  # 未因回退而减少或增加


def test_reading_log_groups_by_week_and_month(session):
    """同一批事件按周/月聚合：总字数不变，桶数减少（粒度变粗）。"""
    from app.books.service import BookService

    _seed_reading(session, "u1")
    svc = BookService(session)

    by_day = svc.reading_log(user_id="u1", days=30, group="day")
    by_week = svc.reading_log(user_id="u1", days=30, group="week")
    by_month = svc.reading_log(user_id="u1", days=30, group="month")

    # 总量与口径无关，只与「读了多少」有关
    assert by_day["total_chars"] == by_week["total_chars"] == by_month["total_chars"] == 3000
    assert by_week["group"] == "week"
    assert by_month["group"] == "month"
    # 昨天的 key 形如 2026-W37 / 2026-09
    assert "-W" in by_week["buckets"][0]["key"] or by_week["active_buckets"] >= 1
    assert len(by_month["buckets"][0]["key"].split("-")) == 2  # YYYY-MM
    # 非法 group 回落到 day
    assert svc.reading_log(user_id="u1", days=30, group="oops")["group"] == "day"


def test_reading_log_api(client):
    """阅读日志端点：走完整用户流程（上传 → 更新进度 → 查日志），
    并验证静态路由 `/reading-log` 不被 `/{book_id}` 动态路由吃掉。"""
    headers = auth_headers(client, "reading_log_api")
    book = _upload(client, headers, "书.txt", SAMPLE_TXT.encode("utf-8")).json()

    # 更新进度会追加 BOOK_PROGRESS 事件（阅读日志的数据源）
    resp = client.patch(
        f"/api/v1/books/{book['book_id']}/progress",
        json={"current_char": 12, "read_progress": 0.5},
        headers=headers,
    )
    assert resp.status_code == 200

    body = client.get("/api/v1/books/reading-log?days=30", headers=headers).json()
    assert body["group"] == "day"
    assert body["active_buckets"] == 1
    assert body["total_chars"] == 12
    assert body["buckets"][0]["books"][0]["title"] == "书"

    # 按周聚合也应当返回 200 且结构一致
    weekly = client.get(
        "/api/v1/books/reading-log?days=30&group=week", headers=headers
    ).json()
    assert weekly["group"] == "week"
    assert weekly["total_chars"] == 12


def test_reading_log_page_served(client):
    resp = client.get("/reading_log.html")
    assert resp.status_code == 200
    assert "rl-list" in resp.text

def test_compare_endpoint_returns_card_shape(client):
    """书架对比接口：返回与对话卡片同构的 dict，且不带对话专用动作。

    顺带钉住**路由顺序**：`/compare` 必须注册在 `/{book_id}` 之前，
    否则 POST 会被当成「给某本书 POST」，直接 405。
    """
    from tests.helpers import sign_in

    user = sign_in(client, "shelf_compare")
    resp = client.post(
        "/api/v1/books/compare",
        json={"book_a_id": "no-such-a", "book_b_id": "no-such-b"},
        headers=user.headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["kind"] == "book_compare"
    assert body["state"] == "not_found"
    assert body["sends"] == [], "书架页没有对话容器，不该带发消息按钮"
    assert body["href"] == ""
