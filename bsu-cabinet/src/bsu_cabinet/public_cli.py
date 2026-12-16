"""Read-only public discovery CLI."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from . import elib, schedule
from .dump import configure_cli_output
from .public_http import PublicHttpClient
from .public_sources import sources_document, sources_markdown
from .schema import STATUS_BLOCKED, dumps, envelope, exit_code, issue


def _parser():
    parser = argparse.ArgumentParser(prog="bsu-public")
    sub = parser.add_subparsers(dest="command", required=True)
    sources = sub.add_parser("sources", help="Offline source directory")
    output = sources.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true")
    output.add_argument("--markdown", action="store_true")

    index = sub.add_parser("schedule-index", help="Index a public Drive folder")
    source = index.add_mutually_exclusive_group()
    source.add_argument("--folder", default=schedule.FPMI_SCHEDULE_FOLDER_URL)
    source.add_argument("--file", type=Path)

    find = sub.add_parser("schedule-find", help="Find lessons by teacher and semester")
    find.add_argument("index_path", nargs="?", help="Index JSON path or - for stdin")
    find.add_argument("--year", required=True)
    find.add_argument("--course", type=int, required=True)
    find.add_argument("--semester", type=int, required=True)
    find.add_argument("--teacher", required=True)
    book = find.add_mutually_exclusive_group()
    book.add_argument("--book", type=Path)
    book.add_argument("--book-id")
    book.add_argument("--url")
    book.add_argument("--folder", default=schedule.FPMI_SCHEDULE_FOLDER_URL)
    find.add_argument("--from", dest="period_from")
    find.add_argument("--to", dest="period_to")
    find.add_argument("--even-week-start")
    find.add_argument("--odd-week-start")
    find.add_argument("--exceptions", type=Path)

    search = sub.add_parser("elib-search", help="Search the BSU digital library")
    search.add_argument("--query")
    search.add_argument("--author")
    search.add_argument("--community")
    search.add_argument("--year")
    search.add_argument("--type", dest="doc_type")
    search.add_argument("--limit", type=int, default=10)
    search.add_argument("--start", type=int, default=0)
    search.add_argument("--sort", choices=("relevance", "date", "title"), default="relevance")
    search.add_argument("--order", choices=("desc", "asc"), default="desc")

    item = sub.add_parser("elib-item", help="Read repository metadata and optional PDF text")
    item.add_argument("target")
    item.add_argument("--extract-pdf", action="store_true")
    item.add_argument("--pdf-index", type=int, default=0)
    item.add_argument("--max-pdf-pages", type=int, default=30)
    item.add_argument("--max-pdf-chars", type=int, default=40000)
    for cmd in (index, find, search, item):
        cmd.add_argument("--no-cache", action="store_true", help="Refresh cached responses")
    return parser


def _read(path, limit):
    with path.open("rb") as f:
        return f.read(limit + 1)


def _blocked_schedule(command, args, issues):
    if command == "schedule-index":
        return envelope("bsu.index/1", STATUS_BLOCKED, schedule.index_data(), issues)
    data = schedule.slots_data(args["teacher"], args["period_from"], args["period_to"])
    return envelope("bsu.slots/1", STATUS_BLOCKED, data, issues)


def _schedule(command, client, args):
    folder = args.pop("folder")
    if command == "schedule-index":
        path = args["file"]
        if path is None:
            return schedule.fetch_index_document(folder, client=client)
        return schedule.index_document(
            _read(path, schedule.MAX_INDEX_BYTES),
            source=str(path),
            observed_at=datetime.now().isoformat(timespec="seconds"),
        )
    index = None
    path = args.pop("index_path")
    book = args.pop("book")
    if path is not None:
        limit = schedule.MAX_INDEX_BYTES
        if path == "-":
            raw = getattr(sys.stdin, "buffer", sys.stdin).read(limit + 1)
            if isinstance(raw, str):
                raw = raw.encode("utf-8")
        else:
            raw = _read(Path(path), limit)
        if len(raw) > limit:
            return _blocked_schedule(command, args, [issue("index-too-large", expected=limit)])
        index = json.loads(raw.decode("utf-8"))
        if not isinstance(index, dict):
            raise ValueError("invalid index")
    elif book is None and args["url"] is None:
        index = schedule.fetch_index_document(folder, client=client)
    if index and index.get("status") == STATUS_BLOCKED:
        return _blocked_schedule(command, args, index["issues"])
    if book:
        args["book_bytes"] = _read(book, schedule.MAX_BOOK_BYTES)
    if args["exceptions"]:
        args["exceptions"] = json.loads(args["exceptions"].read_text("utf-8"))
        if not isinstance(args["exceptions"], dict):
            return _blocked_schedule(command, args, [issue("exception-invalid")])
    return schedule.schedule_find_document(index, client=client, **args)


def main(argv=None) -> int:
    configure_cli_output()
    args = vars(_parser().parse_args(argv))
    command = args.pop("command")
    if command == "sources":
        doc = sources_document()
        if args["markdown"]:
            print(sources_markdown(doc["data"]))
            return 0
    else:
        kind = command.split("-")[0]
        with PublicHttpClient(kind, no_cache=args.pop("no_cache")) as client:
            if command == "elib-search":
                doc = elib.elib_search_document(client=client, **args)
            elif command == "elib-item":
                doc = elib.elib_item_document(client=client, **args)
            else:
                try:
                    doc = _schedule(command, client, args)
                except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                    doc = _blocked_schedule(command, args, [issue("input-invalid", actual=type(exc).__name__)])
    print(dumps(doc))
    return exit_code(doc)


if __name__ == "__main__":
    sys.exit(main())
