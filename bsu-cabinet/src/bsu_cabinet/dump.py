"""bsu-dump — parse BSU cabinet HTML pages/tables and Excel workbooks to compact JSON."""

from __future__ import annotations

import argparse
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from typing import Any


class _TableParser(HTMLParser):
    """Lightweight HTML table, select, button, and form-input extractor (stdlib only)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[dict[str, Any]] = []
        self.selects: dict[str, list[dict[str, Any]]] = {}
        self.tree: list[dict[str, str]] = []
        self.links: list[dict[str, str]] = []
        self._tbl: dict[str, Any] | None = None
        self._row: dict[str, Any] | None = None
        self._cell: dict[str, Any] | None = None
        self._cell_parts: list[str] = []
        self._select_id: str | None = None
        self._opt: dict[str, Any] | None = None
        self._opt_parts: list[str] = []
        self._in_tree = 0
        self._tree_item: dict[str, str] | None = None
        self._tree_parts: list[str] = []
        self._link: dict[str, str] | None = None
        self._link_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        attrs = {k: (v or "") for k, v in attrs_list}
        cls = attrs.get("class", "")
        if tag == "a" and attrs.get("href"):
            self._link = {"href": attrs["href"], "class": cls}
            self._link_parts = []
        if tag == "div":
            if "main-tree" in cls.split():
                self._in_tree = 1
            elif self._in_tree > 0:
                self._in_tree += 1
                if "vl" in attrs:
                    self._tree_item = {"vl": attrs["vl"], "class": cls}
                    self._tree_parts = []
        if tag == "select":
            sid = attrs.get("id") or attrs.get("name") or f"select_{len(self.selects)}"
            self._select_id = sid
            self.selects.setdefault(sid, [])
        elif tag == "option" and self._select_id is not None:
            self._opt = {"value": attrs.get("value", ""), "selected": "selected" in attrs}
            self._opt_parts = []
        elif tag == "table" and self._tbl is None:
            self._tbl = {"id": attrs.get("id", ""), "class": cls, "headers": [], "rows": []}
        elif tag == "tr" and self._tbl is not None:
            self._row = {
                "key": attrs.get("key", ""),
                "vl": attrs.get("vl", ""),
                "class": cls,
                "cells": [],
            }
        elif tag in ("td", "th") and self._row is not None:
            self._cell = {"tag": tag, "class": cls, "vl": attrs.get("vl", ""), "checked": None}
            self._cell_parts = []
        elif self._cell is not None:
            classes = cls.split()
            if "checkbox-on" in classes:
                self._cell["checked"] = True
            elif "checkbox-off" in classes and self._cell["checked"] is None:
                self._cell["checked"] = False
            if tag == "input" and attrs.get("type") in ("text", "number", "hidden", "checkbox", "radio"):
                if attrs.get("type") in ("checkbox", "radio"):
                    self._cell["checked"] = "checked" in attrs
                elif attrs.get("value"):
                    self._cell_parts.append(attrs["value"])

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell_parts.append(data)
        if self._opt is not None:
            self._opt_parts.append(data)
        if self._tree_item is not None:
            self._tree_parts.append(data)
        if self._link is not None:
            self._link_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._link is not None:
            text = " ".join("".join(self._link_parts).split())
            if text or self._link["href"].startswith("/"):
                self.links.append({"href": self._link["href"], "text": text})
            self._link = None
        if tag == "div" and self._in_tree > 0:
            if self._tree_item is not None:
                self._tree_item["text"] = " ".join("".join(self._tree_parts).split())
                self.tree.append(self._tree_item)
                self._tree_item = None
            self._in_tree -= 1
        if tag == "option" and self._opt is not None and self._select_id is not None:
            self._opt["text"] = " ".join("".join(self._opt_parts).split())
            self.selects[self._select_id].append(self._opt)
            self._opt = None
        elif tag == "select":
            self._select_id = None
        elif tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._cell["text"] = " ".join("".join(self._cell_parts).split())
            self._row["cells"].append(self._cell)
            self._cell = None
        elif tag == "tr" and self._row is not None and self._tbl is not None:
            cells = self._row["cells"]
            if cells and all(c["tag"] == "th" for c in cells) and not self._tbl["headers"]:
                self._tbl["headers"] = [c["text"] for c in cells]
            elif cells:
                self._tbl["rows"].append(self._row)
            self._row = None
        elif tag == "table" and self._tbl is not None:
            self.tables.append(self._tbl)
            self._tbl = None


def parse_html(html: str) -> dict[str, Any]:
    parser = _TableParser()
    parser.feed(html)
    status_m = re.search(r"\bStatusPlan\s*=\s*(-?\d+)", html)
    title_m = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    scripts = re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', html, re.IGNORECASE)
    return {
        "title": " ".join(title_m.group(1).split()) if title_m else "",
        "status_plan": int(status_m.group(1)) if status_m else None,
        "scripts": scripts,
        "selects": parser.selects,
        "tree": parser.tree,
        "tables": parser.tables,
        "links": parser.links,
    }


def dump_xlsx(path: Path, sheet_name: str | None = None) -> dict[str, Any]:
    import openpyxl

    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        names = [sheet_name] if sheet_name else list(wb.sheetnames)
        sheets: dict[str, list[dict[str, Any]]] = {}
        for name in names:
            ws = wb[name]
            rows = []
            for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                vals = ["" if v is None else v for v in row]
                if any(v != "" for v in vals):
                    while vals and vals[-1] == "":
                        vals.pop()
                    rows.append({"row": idx, "values": vals})
            sheets[name] = rows
        return {"file": path.name, "sheets": sheets}
    finally:
        wb.close()


def _read_input(src: str) -> str:
    return sys.stdin.read() if src == "-" else Path(src).read_text(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="bsu-dump", description="Dump BSU cabinet HTML or Excel to compact JSON")
    sub = p.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("html", help="Parse HTML file (or '-' for stdin) to structured JSON")
    h.add_argument("source", help="HTML file path or '-'")
    h.add_argument("--table-id", help="Filter output to a single table id")
    x = sub.add_parser("xlsx", help="Parse Excel workbook (.xlsx) to compact JSON")
    x.add_argument("path")
    x.add_argument("--sheet", default=None)
    args = p.parse_args(argv)

    if args.cmd == "html":
        parsed = parse_html(_read_input(args.source))
        if args.table_id:
            parsed["tables"] = [t for t in parsed["tables"] if t.get("id") == args.table_id]
        print(json.dumps(parsed, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "xlsx":
        print(json.dumps(dump_xlsx(Path(args.path), args.sheet), ensure_ascii=False, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
