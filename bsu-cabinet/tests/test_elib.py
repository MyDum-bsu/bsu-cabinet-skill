"""Real HTTP and generated PDF fixtures for the public DSpace client."""

import hashlib
import io
import json
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fixtures import public_server
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from bsu_cabinet import elib
from bsu_cabinet.public_cli import main

HANDLE = "123456789/90010"
ITEM = f"/handle/{HANDLE}"
PDF = f"/bitstream/{HANDLE}/1/demo%20file.pdf"
CANONICAL = "https://elib.bsu.by"
META = """
<meta name="DC.title" content="Demo &amp; test">
<meta name="DC.creator" content="Synthetic">
<meta name="citation_author" content="Synthetic">
<meta name="DCTERMS.issued" content="2024-12-23">
<meta name="DC.type" content="syllabus">
<meta name="DC.subject" content="math">
<meta name="DC.subject" content="science">
<meta name="DCTERMS.abstract" content="One&#xD;&#xA;Two">
<meta name="DC.rights" content="open">
<table class="table itemDisplayTable">
<tr><td>Издатель:&nbsp;</td><td>Demo Publisher</td></tr>
<tr><td>Citation:</td><td>Demo citation</td></tr>
<tr><td>Располагается в коллекциях:</td><td><a href="/handle/123456789/84">ФПМИ</a></td></tr>
</table>"""
PAGE = (
    META
    + f"""
<meta name="citation_pdf_url" content="{CANONICAL}{PDF}">
<a href="{PDF.replace("%20", " ")}">PDF</a>
<a href="/bitstream/{HANDLE}/1/readme.txt">Text</a>"""
)
RESULT = f"""
<p>Результаты 1-1 из 42</p>
<table><tr><td headers="t2">2024</td>
<td headers="t3"><a href="{ITEM}"><span>Demo &amp; test</span></a></td>
<td headers="t4"><a href="#">Synthetic</a></td></tr></table>"""


def _pdf(text="1. Demo syllabus", count=1):
    writer = PdfWriter()
    for _ in range(count):
        page = writer.add_blank_page(width=610, height=800)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        if text is None:
            stream.set_data(b"q 10 0 0 10 0 0 cm BI /W 1 /H 1 /CS /G /BPC 8 ID \xff EI Q")
        else:
            stream.set_data(f"BT /F1 12 Tf 20 700 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _cli(capsys, *args, code=0, issue=None):
    assert main(list(args)) == code
    doc = json.loads(capsys.readouterr().out)
    assert doc["schema"] == ("bsu.elib.item/1" if args[0] == "elib-item" else "bsu.elib.search/1")
    assert doc["status"] == {0: "ok", 2: "blocked", 3: "partial"}[code]
    assert [i["code"] for i in doc["issues"]] == ([issue] if issue else [])
    return doc["data"]


@pytest.mark.parametrize(
    "alias,number",
    [
        ("fpmi", "84"),
        ("fpmi-edu", "6627"),
        ("fpmi-pub", "6614"),
        ("fpmi-mag", "151317"),
        ("fpmi-practice", "326654"),
        ("fpmi-gek", "327855"),
        ("niippmi", "18851"),
        ("123456789/6645", "6645"),
        ("all", None),
    ],
)
def test_discovery_url_and_items(tmp_path, monkeypatch, capsys, alias, number):
    routes = {"/simple-search": (200, RESULT)}
    with public_server(monkeypatch, tmp_path, routes) as (_, seen):
        d = _cli(
            capsys,
            "elib-search",
            "--community",
            alias,
            "--query",
            "Демо & C++",
            "--author",
            "Тест",
            "--year",
            "2024",
            "--type",
            "Учебная программа",
            "--limit",
            "3",
            "--start",
            "2",
            "--order",
            "asc",
            "--sort",
            "date",
        )
    assert d["totalResults"] == 42
    assert d["collections"] == d["communities"] == []
    assert d["items"] == [
        {
            "handle": HANDLE,
            "title": "Demo & test",
            "url": CANONICAL + ITEM,
            "issued": "2024",
            "authors": ["Synthetic"],
        }
    ]
    params = parse_qs(urlsplit(seen[0][0]).query)
    assert params.get("location") == ([f"123456789/{number}"] if number else None)
    assert params["query"] == ["Демо & C++"]
    assert [params[k][0] for k in ("rpp", "start", "sort_by", "order")] == [
        "3",
        "2",
        "dc.date.issued_dt",
        "ASC",
    ]
    for i, (field, op, value) in enumerate(
        [
            ("author", "contains", "Тест"),
            ("dateIssued", "equals", "2024"),
            ("type", "contains", "Учебная программа"),
        ],
        1,
    ):
        assert params[f"filter_field_{i}"] == [field]
        assert params[f"filter_type_{i}"] == [op]
        assert params[f"filter_value_{i}"] == [value]


def _listing(number, title):
    handle = f"123456789/{number}"
    return {"handle": handle, "url": f"{CANONICAL}/handle/{handle}", "title": title}


def test_search_collection_only_page(tmp_path, monkeypatch, capsys):
    page = """
    <p>Результаты 1-5 из 974.</p>
    <table align="center" class="table" title="Collection List">
      <tr><th id="t4" class="oddRowOddCol">Название коллекции</th></tr>
      <tr><td headers="t4"><a href="/handle/123456789/296066">Программирование</a></td></tr>
      <tr><td headers="t4"><a href="/handle/123456789/42?mode=full">Теория <span>чисел</span></a></td></tr>
      <tr><td headers="t4"><a href="/handle/123456789/296066?x=1">Duplicate</a></td></tr>
      <tr><td headers="t4"><a href="/handle/123456789/3">Алгоритмы</a></td></tr>
      <tr><td headers="t4"><a href="/handle/123456789/7">Геометрия</a></td></tr>
    </table>"""
    with public_server(monkeypatch, tmp_path, {"/simple-search": (200, page)}):
        data = _cli(capsys, "elib-search", "--query", "программирование", "--community", "fpmi", "--limit", "5")
    assert data["totalResults"] == 974
    assert data["items"] == data["communities"] == []
    assert data["collections"] == [
        _listing(296066, "Программирование"), _listing(42, "Теория чисел"),
        _listing(3, "Алгоритмы"), _listing(7, "Геометрия"),
    ]


def test_search_community_only_page(tmp_path, monkeypatch, capsys):
    page = """
    <table class="table" title="Community List">
      <tr><th id="t5">Название раздела</th></tr>
      <tr><td headers="t5"><a href="/handle/123456789/336328">Математика</a></td></tr>
    </table>"""
    with public_server(monkeypatch, tmp_path, {"/simple-search": (200, page)}):
        data = _cli(capsys, "elib-search", "--query", "математика")
    assert data["totalResults"] is None
    assert data["items"] == data["collections"] == []
    assert data["communities"] == [_listing(336328, "Математика")]


@pytest.mark.parametrize("limit", [1, 10])
def test_search_mixed_tables_keep_first_valid_link_per_row(tmp_path, monkeypatch, capsys, limit):
    page = """
    <table title="COMMUNITY LIST">
      <tr><td headers="t3"><a href="/handle/123456789/4?x=1">First</a>
        <a href="/handle/123456789/5">Ignored</a></td></tr>
      <tr><td headers="t5"><a href="/handle/123456789/4">Duplicate</a></td></tr>
      <tr><td headers="t5"><a href="/handle/123456789/6">Second</a></td></tr>
    </table>
    <table title="collection List">
      <tr><td><a href="/handle/bad">Bad</a><a href="/handle/123456789/7"> </a></td>
        <td headers="t3"><a href="/handle/123456789/8">A &amp; B</a></td></tr>
      <tr><td><a href="/handle/123456789/9">C</a></td></tr>
    </table>
    <table class="itemDisplayTable"><tr><td>Collections:</td>
      <td headers="t3"><a href="/handle/123456789/10">Metadata only</a></td></tr></table>
    """ + RESULT
    with public_server(monkeypatch, tmp_path, {"/simple-search": (200, page)}):
        data = _cli(capsys, "elib-search", "--query", "demo", "--limit", str(limit))
    assert data["totalResults"] == 42
    assert data["communities"] == [_listing(4, "First"), _listing(6, "Second")][:limit]
    assert data["collections"] == [_listing(8, "A & B"), _listing(9, "C")][:limit]
    assert data["items"] == [dict(_listing(90010, "Demo & test"), issued="2024", authors=["Synthetic"])]


@pytest.mark.parametrize(
    "args,expected",
    [
        (["--year", "2024"], "query-empty"),
        (["--query", "x", "--community", "1234/1"], "community-invalid"),
        (["--type", "article", "--year", "23"], "year-invalid"),
        (["--author", "Test", "--limit", "51"], "limit-invalid"),
        (["--query", "x", "--start", "-1"], "start-invalid"),
    ],
)
def test_search_invalid(capsys, args, expected):
    data = _cli(capsys, "elib-search", *args, code=2, issue=expected)
    assert data["items"] == data["collections"] == data["communities"] == []


@pytest.mark.parametrize(
    "page,ok",
    [
        ("<div>Поиск не дал результатов</div>", True),
        ("Search produced no results", True),
        ("Showing items 0-0 of 0. No results found", True),
        ("<form>Search</form>", False),
        ("<div>Showing items 1-2 of 8</div>No results found", False),
        (f'<article><a href="{ITEM}">Demo</a></article>', False),
        ("<script>var hidden='No results found';</script>", False),
        ('<table title="Collection List"><tr><th>Название коллекции</th></tr></table>', False),
        ('<table title="Collection List"><tr><td><a href="/handle/bad">Bad</a></td></tr></table>', False),
        (f'<table title="Community List"><tr><td><a href="{ITEM}"> </a></td></tr></table>', False),
        (f'<table title="Community List"><tr><td><a href="https://other.invalid{ITEM}">X</a></td></tr></table>', False),
        (f'<table title="Other Collection List"><tr><td><a href="{ITEM}">X</a></td></tr></table>', False),
    ],
)
def test_empty_requires_affirmative_banner(tmp_path, monkeypatch, capsys, page, ok):
    with public_server(monkeypatch, tmp_path, {"/simple-search": (200, page)}) as (_, seen):
        data = _cli(
            capsys,
            "elib-search",
            "--type",
            "article",
            code=0 if ok else 2,
            issue=None if ok else "markup-unrecognized",
        )
    assert data["items"] == data["collections"] == data["communities"] == []
    if ok:
        assert data["totalResults"] == 0
    params = parse_qs(urlsplit(seen[0][0]).query, keep_blank_values=True)
    assert params["filter_field_1"] == ["type"] and params["query"] == [""]


@pytest.mark.parametrize(
    "args,error",
    [
        (["bad"], "handle-invalid"),
        (["/handle/123456789/a"], "handle-invalid"),
        ([HANDLE, "--pdf-index", "-1"], "pdf-index-invalid"),
        ([HANDLE, "--max-pdf-chars", "999"], "pdf-limit-invalid"),
        ([HANDLE, "--max-pdf-pages", "101"], "pdf-limit-invalid"),
        (["https://unrelated.invalid" + ITEM], "url-not-allowed"),
        (["file:///handle/123456789/1"], "url-not-allowed"),
    ],
)
def test_invalid_item(capsys, args, error):
    assert not any(_cli(capsys, "elib-item", *args, code=2, issue=error).values())


@pytest.mark.parametrize(
    "response,error",
    [
        ((302, "https://unrelated.invalid/"), "url-not-allowed"),
        ((404, b""), "item-not-found"),
        ((403, b""), "fetch-failed"),
        ((503, b""), "fetch-failed"),
        ((200, "<html><title>Login</title></html>"), "markup-unrecognized"),
        ((200, "too large"), "html-too-large"),
    ],
)
def test_primary_failure_no_metadata(tmp_path, monkeypatch, capsys, response, error):
    if error == "html-too-large":
        monkeypatch.setattr(elib, "MAX_HTML_BYTES", 8)
    with public_server(monkeypatch, tmp_path, {ITEM: response}):
        data = _cli(capsys, "elib-item", HANDLE, "--extract-pdf", code=2, issue=error)
        assert all(v is None for v in data.values())


def _metadata(data, origin):
    assert data["handle"] == HANDLE
    assert data["url"] == CANONICAL + ITEM and data["fetchedUrl"] == origin + ITEM
    assert data["title"] == "Demo & test"
    assert data["authors"] == ["Synthetic"] and data["issued"] == "2024-12-23"
    assert data["publisher"] == "Demo Publisher" and data["types"] == ["syllabus"]
    assert data["subjects"] == ["math", "science"] and data["rights"] == ["open"]
    assert data["abstract"] == "One Two" and data["citation"] == "Demo citation"
    assert data["collections"] == ["ФПМИ"]


@pytest.mark.parametrize("target", [HANDLE, ITEM, CANONICAL + ITEM])
def test_metadata_only(tmp_path, monkeypatch, capsys, target):
    with public_server(monkeypatch, tmp_path, {ITEM: (200, PAGE)}) as (origin, seen):
        data = _cli(capsys, "elib-item", target)
        _metadata(data, origin)
        assert data["pdf"] is None and len(seen) == 1
        assert len(data["bitstreams"]) == 2
        assert data["bitstreams"][0] == {"name": "demo file.pdf", "url": CANONICAL + PDF, "isPdf": True}
        assert not data["bitstreams"][1]["isPdf"]


def test_table_only(tmp_path, monkeypatch, capsys):
    page = """<table class="itemDisplayTable">
    <tr><td>Заглавие документа:</td><td>Demo</td></tr>
    <tr><td>Авторы:</td><td>Synthetic; Example</td></tr>
    <tr><td>Дата публикации:</td><td>2024</td></tr></table>"""
    with public_server(monkeypatch, tmp_path, {ITEM: (200, page)}):
        d = _cli(capsys, "elib-item", ITEM)
        assert d["title"] == "Demo" and d["issued"] == "2024" and d["authors"] == ["Synthetic", "Example"]


@pytest.mark.parametrize(
    "response,error",
    [
        ((403, b""), "pdf-restricted"),
        ((401, b""), "pdf-restricted"),
        ((200, b"<html>login</html>"), "pdf-restricted"),
        ((404, b""), "pdf-fetch-failed"),
        ((503, b""), "pdf-fetch-failed"),
        ((200, b"%PDF-corrupt"), "pdf-extract-failed"),
        ((200, b"%PDF-large"), "pdf-too-large"),
        ((302, "https://unrelated.invalid/x"), "pdf-url-not-allowed"),
        ((200, _pdf(None)), "pdf-no-text-layer"),
    ],
)
def test_pdf_partial_keeps_metadata(tmp_path, monkeypatch, capsys, response, error):
    if error == "pdf-too-large":
        monkeypatch.setattr(elib, "MAX_PDF_BYTES", 9)
    with public_server(monkeypatch, tmp_path, {ITEM: (200, PAGE), PDF: response}) as (origin, seen):
        data = _cli(capsys, "elib-item", HANDLE, "--extract-pdf", code=3, issue=error)
        _metadata(data, origin)
        assert seen[0][1] == seen[1][1]
        if error == "pdf-no-text-layer":
            assert data["pdf"]["text"] == "" and data["pdf"]["headings"] == []
        else:
            assert data["pdf"] is None


@pytest.mark.parametrize(
    "page,index,code,error",
    [
        (META, 0, 3, "pdf-not-found"),
        (PAGE, 1, 2, "pdf-index-out-of-range"),
        (
            META + '<meta name="citation_pdf_url" content="https://unrelated.invalid/doc.pdf">',
            0,
            3,
            "pdf-url-not-allowed",
        ),
    ],
)
def test_no_pdf_request(tmp_path, monkeypatch, capsys, page, index, code, error):
    with public_server(monkeypatch, tmp_path, {ITEM: (200, page)}) as (origin, seen):
        data = _cli(
            capsys, "elib-item", HANDLE, "--extract-pdf", "--pdf-index", str(index), code=code, issue=error
        )
        _metadata(data, origin)
        assert data["pdf"] is None and len(seen) == 1


@pytest.mark.parametrize("long", [False, True])
def test_real_pdf_and_truncation(tmp_path, monkeypatch, capsys, long):
    blob = _pdf("1. " + ("x" * 1300 if long else "Demo"), count=2)
    with public_server(monkeypatch, tmp_path, {ITEM: (200, PAGE), PDF: (200, blob)}) as (origin, _):
        data = _cli(
            capsys,
            "elib-item",
            HANDLE,
            "--extract-pdf",
            "--max-pdf-pages",
            "1" if long else "2",
            "--max-pdf-chars",
            "1000",
        )
    _metadata(data, origin)
    pdf = data["pdf"]
    assert pdf["extractor"] == "pypdf" and pdf["pagesTotal"] == 2
    assert pdf["pagesExtracted"] == (1 if long else 2)
    assert pdf["truncated"] is long
    assert pdf["text"].startswith("1. ") and pdf["headings"][0].startswith("1. ")
    assert len(pdf["text"]) == 1000 if long else len(pdf["text"]) < 1000
    assert pdf["url"] == CANONICAL + PDF and pdf["name"] == "demo file.pdf"
    assert pdf["sha256"] == hashlib.sha256(blob).hexdigest() and pdf["bytes"] == len(blob)


def test_fallback_only_when_primary_raises(monkeypatch):
    if not shutil.which("pdftotext"):
        pytest.skip("pdftotext not installed")
    blob = _pdf()

    def broken(*args):
        raise ValueError

    monkeypatch.setattr(elib, "PdfReader", broken)
    pdf = elib._extract(blob, 1, 1000)
    assert pdf["extractor"] == "pdftotext" and pdf["text"] == "1. Demo syllabus"
    assert pdf["headings"] == ["1. Demo syllabus"]


def test_unicode_bitstream_path_and_pdf_index(tmp_path, monkeypatch, capsys):
    from urllib.parse import quote

    path = f"/bitstream/{HANDLE}/2/тест 2.pdf"
    routes = {ITEM: (200, PAGE + f'<a href="{path}">PDF</a>'), quote(path): (200, _pdf())}
    with public_server(monkeypatch, tmp_path, routes) as (_, seen):
        data = _cli(capsys, "elib-item", HANDLE, "--extract-pdf", "--pdf-index", "1")
        assert data["pdf"]["name"] == "тест 2.pdf"
        assert [r[0] for r in seen] == [ITEM, quote(path)]


@pytest.mark.parametrize("pdf", [True, False])
def test_connection_failure_exit_and_retention(tmp_path, monkeypatch, capsys, pdf):
    original = elib.PublicHttpClient._direct

    def disconnected(self, parsed, origin):
        if not pdf or parsed.path == PDF:
            raise TimeoutError
        return original(self, parsed, origin)

    monkeypatch.setattr(elib.PublicHttpClient, "_direct", disconnected)
    with public_server(monkeypatch, tmp_path, {ITEM: (200, PAGE)}) as (origin, _):
        data = _cli(
            capsys,
            "elib-item",
            HANDLE,
            "--extract-pdf",
            code=3 if pdf else 2,
            issue="pdf-fetch-failed" if pdf else "fetch-failed",
        )
        if pdf:
            _metadata(data, origin)
        else:
            assert not any(data.values())


@pytest.mark.parametrize("year", ["２０２６", "٢٠٢٦", "202६"])
def test_search_rejects_non_ascii_year_before_fetch(capsys, monkeypatch, year):
    def unexpected_fetch(*args):
        pytest.fail("invalid year reached the transport")

    monkeypatch.setattr(elib, "_html", unexpected_fetch)
    _cli(capsys, "elib-search", "--query", "demo", "--year", year, code=2, issue="year-invalid")


@pytest.mark.parametrize("limit", [1, 3, 5])
def test_pdftotext_fallback_counts_all_pages_but_returns_only_requested_pages(monkeypatch, limit):
    if not shutil.which("pdftotext") or not shutil.which("pdfinfo"):
        pytest.skip("Poppler utilities not installed")

    def broken(*args):
        raise ValueError

    monkeypatch.setattr(elib, "PdfReader", broken)
    pdf = elib._extract(_pdf(count=3), limit, 1000)
    assert pdf["extractor"] == "pdftotext" and pdf["pagesTotal"] == 3
    assert pdf["truncated"] is (limit < 3)
    assert pdf["pagesExtracted"] == pdf["text"].count("Demo syllabus") == min(limit, 3)


@pytest.mark.parametrize("limit,total,truncated", [(1, None, True), (3, 3, False)])
def test_pdftotext_probes_next_page_when_pdfinfo_missing(monkeypatch, limit, total, truncated):
    if not shutil.which("pdftotext"):
        pytest.skip("pdftotext not installed")
    real_run = subprocess.run

    def without_pdfinfo(cmd, *args, **kwargs):
        if cmd and cmd[0] == "pdfinfo":
            raise FileNotFoundError("pdfinfo")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(elib.subprocess, "run", without_pdfinfo)

    def broken(*args):
        raise ValueError

    monkeypatch.setattr(elib, "PdfReader", broken)
    pdf = elib._extract(_pdf(count=3), limit, 1000)
    assert pdf["pagesTotal"] == total and pdf["truncated"] is truncated
    assert pdf["pagesExtracted"] == pdf["text"].count("Demo syllabus") == limit


def test_pdftotext_fallback_normalizes_windows_crlf(monkeypatch):
    blob = _pdf(count=3)

    def broken(*args):
        raise ValueError

    def run(cmd, **kwargs):
        if cmd[0] == "pdfinfo":
            assert Path(cmd[1]).read_bytes() == blob
            return subprocess.CompletedProcess(cmd, 0, stdout=b"Pages: 3\r\n")
        assert cmd[:-2] == ["pdftotext", "-enc", "UTF-8", "-f", "1", "-l", "2"]
        assert Path(cmd[-2]).read_bytes() == blob
        Path(cmd[-1]).write_bytes(b"1. Demo\r\n\f2. Next\r\n\f")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(elib, "PdfReader", broken)
    monkeypatch.setattr(elib.shutil, "which", lambda name: name)
    monkeypatch.setattr(elib.subprocess, "run", run)
    pdf = elib._extract(blob, 2, 1000)
    assert pdf["pagesTotal"] == 3 and pdf["pagesExtracted"] == 2
    assert pdf["truncated"] is True
    assert pdf["text"] == "1. Demo\n\n2. Next"
    assert pdf["headings"] == ["1. Demo", "2. Next"]
