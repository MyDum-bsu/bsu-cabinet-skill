"""DSpace 6 JSPUI discovery, item metadata and optional PDF text extraction."""

from __future__ import annotations

import hashlib
import io
import re
import shutil
import subprocess
import tempfile
from collections import defaultdict
from contextlib import nullcontext
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlencode, urljoin, urlsplit

from pypdf import PdfReader

from .public_http import (
    MAX_HTML_BYTES,
    MAX_PDF_BYTES,
    TTL,
    DisallowedUrlError,
    FetchError,
    PayloadTooLarge,
    PublicHttpClient,
    effective_url,
)
from .public_sources import COMMUNITIES, ELIB
from .schema import envelope, issue, status_from_issues

_HANDLE = re.compile(r"123456789/[0-9]+")
_LIST_TABLES = {"collection list": "collection_list", "community list": "community_list"}
_SORT = {"relevance": "score", "date": "dc.date.issued_dt", "title": "dc.title_sort"}
_TOTAL = re.compile(
    r"(?:Результаты|Showing items)\s*\d+\s*[-–—]\s*\d+\s*(?:из|of)\s*(\d{1,15})", re.IGNORECASE
)
_EMPTY = re.compile(r"Поиск не дал результатов|Search produced no results|No results found", re.IGNORECASE)
_SEARCH = "bsu.elib.search/1"
_ITEM = "bsu.elib.item/1"


def _result(schema, data, error=None, partial=None):
    blocking = [issue(error)] if error else []
    degraded = [issue(partial)] if partial else []
    return envelope(schema, status_from_issues(blocking, degraded), data, blocking + degraded)


def _clean(text):
    return " ".join(text.split())


def _unique(values):
    return list(dict.fromkeys(v for v in values if v))


def _first_handle_link(cells):
    for cell in cells:
        for href, title in cell["links"]:
            handle = href.partition("?")[0].removeprefix("/handle/")
            if href.startswith("/handle/") and _HANDLE.fullmatch(handle) and title:
                return {"handle": handle, "url": f"{ELIB}/handle/{handle}", "title": title}
    return None


class _Page(HTMLParser):
    """Read visible text, metadata, bitstreams and DSpace search results."""

    def __init__(self, blob):
        super().__init__(convert_charrefs=True)
        self.meta = defaultdict(list)
        self.fields = defaultdict(list)
        self.streams = {}
        self.items = []
        self.collections = []
        self.communities = []
        self._seen_listings = set()
        self.visible = []
        self._tables = []
        self._row = []
        self._cell = None
        self._anchor = None
        self._hidden = False
        self.feed(blob.decode("utf-8", errors="replace"))
        self.close()

    def _stream(self, href, citation=False):
        try:
            url = urljoin(ELIB + "/", href)
            path = unquote(urlsplit(url).path)
        except ValueError:
            url, path = href, href
        if not citation and not path.startswith("/bitstream/"):
            return
        name = path.rsplit("/", 1)[-1]
        self.streams.setdefault(
            path, {"name": name, "url": url, "isPdf": citation or name.lower().endswith(".pdf")}
        )

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag in ("script", "style"):
            self._hidden = True
        elif tag == "meta":
            name = a.get("name", "").lower()
            value = _clean(a.get("content", ""))
            if name.startswith(("dc.", "dcterms.", "citation_")) and value:
                self.meta[name].append(value)
                if name == "citation_pdf_url":
                    self._stream(value, True)
                if a.get("scheme", "").lower() == "dcterms.bibliographiccitation":
                    self.meta["dcterms.bibliographiccitation"].append(value)
        elif tag == "table":
            if "itemDisplayTable" in a.get("class", "").split():
                self._tables.append("item_display")
            else:
                self._tables.append(_LIST_TABLES.get(a.get("title", "").strip().casefold()))
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            self._cell = {"headers": a.get("headers", ""), "text": [], "links": []}
            self._row.append(self._cell)
        elif tag == "a" and a.get("href"):
            href = a["href"].strip()
            self._stream(href)
            if self._cell is not None:
                self._anchor = []
                self._cell["links"].append((href, self._anchor))

    def handle_data(self, data):
        if self._hidden:
            return
        self.visible.append(data)
        if self._cell is not None:
            self._cell["text"].append(data)
        if self._anchor is not None:
            self._anchor.append(data)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._hidden = False
        elif tag == "a":
            self._anchor = None
        elif tag in ("td", "th"):
            self._cell = None
        elif tag == "table" and self._tables:
            self._tables.pop()
        elif tag == "tr" and self._row:
            self._finish_row()
            self._row = []

    def _finish_row(self):
        for cell in self._row:
            cell["text"] = _clean(" ".join(cell["text"]))
            cell["links"] = [(href, _clean(" ".join(parts))) for href, parts in cell["links"]]
        table = self._tables[-1] if self._tables else None
        if table == "item_display":
            if len(self._row) >= 2:
                label, value = self._row[:2]
                key = label["text"].lower().strip(" :")
                links = [title for _, title in value["links"] if title]
                self.fields[key].extend(links or [value["text"]])
            return
        if table in ("collection_list", "community_list"):
            hit = _first_handle_link(self._row)
            if hit and (table, hit["handle"]) not in self._seen_listings:
                self._seen_listings.add((table, hit["handle"]))
                results = self.collections if table == "collection_list" else self.communities
                results.append(hit)
            return
        cells = {c["headers"]: c for c in self._row}
        if "t3" not in cells:
            return
        if item := _first_handle_link([cells["t3"]]):
            authors = cells.get("t4", {})
            names = [name for _, name in authors.get("links", [])]
            self.items.append(
                {
                    **item,
                    "issued": cells.get("t2", {}).get("text") or None,
                    "authors": _unique(names or [s.strip() for s in authors.get("text", "").split(";")]),
                }
            )

    def metadata(self):
        def many(keys, *labels):
            for key in keys.split():
                if self.meta.get(key):
                    return _unique(self.meta[key])
            return _unique(
                v.strip()
                for label in labels
                for entry in self.fields.get(label, [])
                for v in entry.split(";")
            )

        def one(keys, *labels):
            for key in keys.split():
                if self.meta.get(key):
                    return self.meta[key][0]
            return next((v for label in labels for v in self.fields.get(label, []) if v), None)

        return {
            "title": one(
                "dc.title dcterms.title citation_title", "заглавие документа", "название", "title"
            ),
            "authors": many(
                "dc.creator dc.contributor.author dcterms.creator citation_author",
                "авторы",
                "автор",
                "authors",
                "author",
            ),
            "issued": one(
                "dcterms.issued dc.date.issued dc.date citation_date citation_publication_date",
                "дата публикации",
                "дата издания",
                "issue date",
                "date",
            ),
            "publisher": one("dc.publisher dcterms.publisher citation_publisher", "издатель", "publisher"),
            "types": many("dc.type dcterms.type", "вид документа", "тип", "type"),
            "subjects": many(
                "dc.subject dcterms.subject citation_keywords",
                "тема",
                "ключевые слова",
                "keywords",
                "subjects",
            ),
            "rights": many("dc.rights dcterms.rights", "права", "лицензия", "rights"),
            "abstract": one(
                "dcterms.abstract dc.description.abstract dc.description citation_abstract",
                "аннотация",
                "abstract",
            ),
            "citation": one(
                "dcterms.bibliographiccitation dc.identifier.citation citation_journal_title",
                "библиографическое описание",
                "цитирование",
                "citation",
            ),
            "collections": many(
                "", "располагается в коллекциях", "appears in collections", "коллекции", "collections"
            ),
            "bitstreams": list(self.streams.values()),
        }


def _html(client, url, resource):
    try:
        return _Page(client.get(url, max_bytes=MAX_HTML_BYTES, ttl=TTL[resource])), None
    except DisallowedUrlError:
        return None, "url-not-allowed"
    except PayloadTooLarge:
        return None, "html-too-large"
    except FetchError as exc:
        if exc.status == 404 and resource == "elib-item":
            return None, "item-not-found"
        return None, "fetch-failed"


def elib_search_document(
    *,
    query="",
    author="",
    community=None,
    year=None,
    doc_type="",
    limit=10,
    start=0,
    sort="relevance",
    order="desc",
    client=None,
):
    query, author, doc_type = ((s or "").strip() for s in (query, author, doc_type))
    data = {"items": [], "collections": [], "communities": [], "totalResults": None, "url": None}
    if not (query or author or doc_type):
        return _result(_SEARCH, data, "query-empty")
    if year is not None and not re.fullmatch(r"[0-9]{4}", str(year)):
        return _result(_SEARCH, data, "year-invalid")
    if not 1 <= limit <= 50 or start < 0:
        return _result(_SEARCH, data, "limit-invalid" if not 1 <= limit <= 50 else "start-invalid")
    params = {"query": query}
    if community not in (None, "all"):
        handle = COMMUNITIES.get(community, (community,))[0]
        if not _HANDLE.fullmatch(handle):
            return _result(_SEARCH, data, "community-invalid")
        params["location"] = handle
    filters = [
        ("author", "contains", author),
        ("dateIssued", "equals", year),
        ("type", "contains", doc_type),
    ]
    for n, (field, op, value) in enumerate((f for f in filters if f[2]), 1):
        params[f"filter_field_{n}"] = field
        params[f"filter_type_{n}"] = op
        params[f"filter_value_{n}"] = value
    params.update(rpp=limit, start=start, sort_by=_SORT[sort], order=order.upper())
    data["url"] = f"{ELIB}/simple-search?{urlencode(params)}"
    with nullcontext(client) if client else PublicHttpClient("elib") as transport:
        page, error = _html(transport, data["url"], "elib-search")
    if error:
        return _result(_SEARCH, data, error)
    text = _clean(" ".join(page.visible))
    match = _TOTAL.search(text)
    total = int(match[1]) if match else None
    data.update(
        items=page.items[:limit],
        collections=page.collections[:limit],
        communities=page.communities[:limit],
        totalResults=total,
    )
    if not (page.items or page.collections or page.communities):
        if not _EMPTY.search(text) or total not in (None, 0):
            return _result(_SEARCH, data, "markup-unrecognized")
        data["totalResults"] = 0
    return _result(_SEARCH, data)


_HEADING = re.compile(
    r"^(?:ПОЯСНИТЕЛЬНАЯ ЗАПИСКА|СОДЕРЖАНИЕ|УЧЕБНО[-– ]МЕТОДИЧЕСКАЯ\s+КАРТА|ИНФОРМАЦИОННО[-– ]МЕТОДИЧЕСКАЯ|"
    r"Раздел|Тема|Лекция|Лабораторная работа|Практическое занятие)\b|^\d+(?:\.\d+)*\.",
    re.IGNORECASE,
)


def _pdf_page_count(pdf_path: Path):
    try:
        info = subprocess.run(
            ["pdfinfo", str(pdf_path)], capture_output=True, check=True, timeout=15, shell=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(rb"^Pages:\s*([0-9]+)\s*\r?$", info.stdout, re.MULTILINE)
    return int(match[1]) if match else None


def _extract(blob, max_pages, max_chars):
    total = None
    more_pages = False
    try:
        reader = PdfReader(io.BytesIO(blob))
        total = len(reader.pages)
        pages = []
        length = 0
        for index in range(min(total, max_pages)):
            text = reader.pages[index].extract_text() or ""
            pages.append(text)
            length += len(text) + 1
            if length > max_chars:
                break
        extractor = "pypdf"
    except Exception:  # noqa: BLE001 - fallback on any PDF parser failure
        if not shutil.which("pdftotext"):
            return None
        try:
            # Windows Poppler builds may treat stdin as text, corrupting PDF bytes.
            with tempfile.TemporaryDirectory() as tmp:
                pdf_path = Path(tmp) / "doc.pdf"
                out_path = Path(tmp) / "out.txt"
                pdf_path.write_bytes(blob)
                if total is None:
                    total = _pdf_page_count(pdf_path)
                # If pdfinfo is unavailable, probe one extra page without returning it.
                limit = max_pages + 1 if total is None else max_pages
                subprocess.run(
                    ["pdftotext", "-enc", "UTF-8", "-f", "1", "-l", str(limit), str(pdf_path), str(out_path)],
                    capture_output=True,
                    check=True,
                    timeout=15,
                    shell=False,
                )
                text = out_path.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n")
        except (OSError, subprocess.SubprocessError):
            return None
        pages = text.removesuffix("\f").split("\f")
        if total is None:
            more_pages = len(pages) > max_pages
            if not more_pages:
                total = len(pages)
        pages = pages[:max_pages]
        extractor = "pdftotext"
    text = "\n".join(pages).strip()
    truncated = more_pages or len(text) > max_chars or (total is not None and total > len(pages))
    text = text[:max_chars]
    headings = [line.strip() for line in text.splitlines() if _HEADING.match(line.strip())][:60]
    return {
        "extractor": extractor,
        "pagesTotal": total,
        "pagesExtracted": len(pages),
        "truncated": truncated,
        "headings": headings,
        "text": text,
        "sha256": hashlib.sha256(blob).hexdigest(),
        "bytes": len(blob),
    }


def _pdf_result(client, data, index, pages, chars):
    pdfs = [s for s in data["bitstreams"] if s["isPdf"]]
    if not pdfs:
        return _result(_ITEM, data, partial="pdf-not-found")
    if index >= len(pdfs):
        return _result(_ITEM, data, "pdf-index-out-of-range")
    stream = pdfs[index]
    try:
        blob = client.get(stream["url"], max_bytes=MAX_PDF_BYTES, ttl=TTL["elib-pdf"])
    except DisallowedUrlError:
        return _result(_ITEM, data, partial="pdf-url-not-allowed")
    except PayloadTooLarge:
        return _result(_ITEM, data, partial="pdf-too-large")
    except FetchError as exc:
        code = "pdf-restricted" if exc.status in (401, 403) else "pdf-fetch-failed"
        return _result(_ITEM, data, partial=code)
    if not blob.startswith(b"%PDF-"):
        return _result(_ITEM, data, partial="pdf-restricted")
    pdf = _extract(blob, pages, chars)
    if pdf is None:
        return _result(_ITEM, data, partial="pdf-extract-failed")
    data["pdf"] = dict(pdf, url=stream["url"], name=stream["name"])
    return _result(_ITEM, data, partial=None if pdf["text"] else "pdf-no-text-layer")


def elib_item_document(
    target, *, extract_pdf=False, pdf_index=0, max_pdf_pages=30, max_pdf_chars=40000, client=None
):
    data = dict.fromkeys(
        (
            "handle",
            "url",
            "fetchedUrl",
            "title",
            "authors",
            "issued",
            "publisher",
            "types",
            "subjects",
            "rights",
            "abstract",
            "citation",
            "collections",
            "bitstreams",
            "pdf",
        )
    )
    if pdf_index < 0:
        return _result(_ITEM, data, "pdf-index-invalid")
    if not 1 <= max_pdf_pages <= 100 or not 1000 <= max_pdf_chars <= 200000:
        return _result(_ITEM, data, "pdf-limit-invalid")
    try:
        if _HANDLE.fullmatch(target):
            url = f"{ELIB}/handle/{target}"
        elif target.startswith("/handle/"):
            url = ELIB + target
        elif re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:|^//", target):
            url = target
        else:
            return _result(_ITEM, data, "handle-invalid")
        fetched = effective_url("elib", url)
    except DisallowedUrlError:
        return _result(_ITEM, data, "url-not-allowed")
    path = urlsplit(fetched).path.rstrip("/")
    handle = path.removeprefix("/handle/")
    if not path.startswith("/handle/") or not _HANDLE.fullmatch(handle):
        return _result(_ITEM, data, "handle-invalid")
    with nullcontext(client) if client else PublicHttpClient("elib") as transport:
        page, error = _html(transport, fetched, "elib-item")
        if error:
            return _result(_ITEM, data, error)
        metadata = page.metadata()
        if not metadata["title"]:
            return _result(_ITEM, data, "markup-unrecognized")
        data.update(metadata, handle=handle, url=f"{ELIB}/handle/{handle}", fetchedUrl=fetched)
        if extract_pdf:
            return _pdf_result(transport, data, pdf_index, max_pdf_pages, max_pdf_chars)
        return _result(_ITEM, data)
