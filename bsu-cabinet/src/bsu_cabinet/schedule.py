"""Public Drive index, semester workbook selection and personal lesson calendars."""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from datetime import date, datetime, timedelta
from itertools import pairwise

import openpyxl
from openpyxl.utils import get_column_letter

from .public_http import (
    MAX_BOOK_BYTES,
    MAX_INDEX_BYTES,
    MAX_UNPACKED_BYTES,
    TTL,
    DisallowedUrlError,
    PayloadTooLarge,
    PublicHttpClient,
    effective_url,
)
from .schema import envelope, issue, status_of

FPMI_SCHEDULE_FOLDER_URL = "https://drive.google.com/drive/folders/1VBpxem-8KE3CBgEG5l0AI9PGAuojAl_P"
_YEAR_RE = re.compile(r"20\d\d\s*[-–—/]\s*20\d\d")

# Учебный семестр исчисляется месяцами; два полных года — уже вне
# поддерживаемого сценария. Эти пределы защищают развёртку повторяющихся
# слотов от гигантских диапазонов и чрезмерного вывода.
MAX_PERIOD_DAYS = 731
MAX_SERIES_INSTANCES = 128


class SeriesLimitError(ValueError):
    """Превышен безопасный объём развёртки повторяющегося слота."""


DRIVE_DOWNLOAD = (
    "https://drive.usercontent.google.com/download"
    "?id={id}&export=download&confirm=t"
)

_WEEKDAYS = {
    "понедельник": "monday", "пн": "monday",
    "вторник": "tuesday", "вт": "tuesday",
    "среда": "wednesday", "ср": "wednesday",
    "четверг": "thursday", "чт": "thursday",
    "пятница": "friday", "пт": "friday",
    "суббота": "saturday", "сб": "saturday",
    "воскресенье": "sunday", "вс": "sunday",
}
_WEEKDAY_NUM = {name: i for i, name in enumerate(
    ["monday", "tuesday", "wednesday", "thursday", "friday",
     "saturday", "sunday"])}

_KIND_MARKS = [
    ("laboratory", re.compile(r"лабораторн|лаб\.?\b", re.IGNORECASE)),
    ("lecture", re.compile(r"лекци|лек\.?\b", re.IGNORECASE)),
    ("practice", re.compile(r"практич|практ\.?\b|семинар|\bпр\.?\b", re.IGNORECASE)),
    ("usr", re.compile(r"\bуср\b|самостоятельн", re.IGNORECASE)),
    ("consult", re.compile(r"консульт", re.IGNORECASE)),
]

_TEACHER_RE = re.compile(
    r"([А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?)\s+([А-ЯЁ])\.\s*([А-ЯЁ])\.")
_TEACHER_REQ_RE = re.compile(
    r"^\s*([А-ЯЁA-Z][а-яёa-z]+(?:-[А-ЯЁA-Z][а-яёa-z]+)?)"
    r"(?:\s+([А-ЯЁA-Z])\.\s*([А-ЯЁA-Z])\.?)?\s*$")

_TIME_RE = re.compile(
    r"(\d{1,2})[.:](\d{2})\s*[-–—]\s*(\d{1,2})[.:](\d{2})")
_TIME_AT_RE = re.compile(r"\bв\s*(\d{1,2})[.:](\d{2})")
_ODD_RE = re.compile(r"не\s*ч[её]тн", re.IGNORECASE)
_EVEN_RE = re.compile(r"ч[её]тн", re.IGNORECASE)
_EVERY_RE = re.compile(r"еженедельн|кажд\w*\s+недел", re.IGNORECASE)

_FOLDER_ID_RE = re.compile(r"/folders/([-\w]+)|[?&]id=([-\w]+)")
_ENTRY_RE = re.compile(
    r'\[?"([-A-Za-z0-9_]{3,})",\["[^"]*"\],"([^"]+)","([^"]*)","([^"]*)"')
_CARD_TAG_RE = re.compile(r"<[^>]+data-id=\"([^\"]+)\"[^>]*>")
_TOOLTIP_RE = re.compile(r'data-tooltip="([^"]*)"')
_XLSX_NAME_RE = re.compile(r"[^\"—<>]*?\.xlsx?", re.IGNORECASE)

_COURSE_RE = re.compile(r"(\d)\s*курс|курс\s*(\d)", re.IGNORECASE)
_SEMESTER_RE = re.compile(r"(\d)\s*семестр|семестр\s*(\d)", re.IGNORECASE)


def _norm(value: object) -> str:
    return " ".join(str(value).lower().split()) if value is not None else ""


def _merged_map(ws) -> dict:
    return {cell: (m.min_row, m.min_col, m.max_row, m.max_col)
            for m in ws.merged_cells.ranges for cell in m.cells}


def _eff(ws, merges, r: int, c: int) -> str:
    return _norm(_eff_label(ws, merges, r, c))


def _fetch(url, fetch, client, resource, limit):
    url = effective_url("schedule", url)
    if fetch is not None:
        return fetch(url)
    if client is not None:
        return client.get(url, max_bytes=limit, ttl=TTL[resource])
    with PublicHttpClient("schedule") as transport:
        return transport.get(url, max_bytes=limit, ttl=TTL[resource])


def _fetch_issue(exc, resource):
    if isinstance(exc, DisallowedUrlError):
        return issue("url-not-allowed")
    if isinstance(exc, PayloadTooLarge):
        return issue(f"{resource}-too-large")
    return issue("fetch-failed", actual=type(exc).__name__)


# ---------------------------------------------------------------------------
# Индекс публичной папки
# ---------------------------------------------------------------------------

def _hint_course(name: str) -> int | None:
    m = _COURSE_RE.search(name)
    return int(m.group(1) or m.group(2)) if m else None


def _hint_semester(name: str) -> int | None:
    m = _SEMESTER_RE.search(name)
    return int(m.group(1) or m.group(2)) if m else None


def _hint_year(name: str) -> str | None:
    m = _YEAR_RE.search(name)
    return re.sub(r"\s+", "", m.group(0)).replace("—", "-").replace("–", "-").replace("/", "-") if m else None


def parse_index_html(blob: bytes) -> tuple[list[dict], bool]:
    """Записи файлов из разметки публичной папки.

    Возвращает (entries, markup_recognized): каждая запись —
    {id,name,mime,modified}; markup_recognized=False, если разметка
    не содержит ни одной распознанной записи (изменившийся формат —
    блокировка, а не «пустая папка»).
    """
    text = blob.decode("utf-8", errors="replace")
    by_id: dict[str, dict] = {}
    for m in _ENTRY_RE.finditer(text):
        fid, name, mime, modified = m.groups()
        by_id.setdefault(fid, {"id": fid, "name": name, "mime": mime,
                               "modified": modified or None})
    # карточки файлов: div data-id + data-tooltip («имя — тип файла»);
    # двойные элементы UI сливаются по ID
    for tag in _CARD_TAG_RE.finditer(text):
        fid = tag.group(1)
        tip = _TOOLTIP_RE.search(tag.group(0))
        name = ""
        if tip:
            nm = _XLSX_NAME_RE.search(tip.group(1))
            name = nm.group(0).strip() if nm else ""
        prev = by_id.get(fid)
        if prev is None or (name and not prev["name"]):
            by_id[fid] = {"id": fid, "name": name or (prev or {}).get("name", ""),
                          "mime": (prev or {}).get("mime"), "modified": None}
    return list(by_id.values()), bool(by_id)


def index_data(*, source=None, observed_at=None, folder_id=None):
    return {"folderId": folder_id, "observedAt": observed_at, "source": source, "books": []}


def index_document(blob: bytes, *, source: str, observed_at: str) -> dict:
    """Документ bsu.index/1 из разметки папки (локальные байты)."""
    issues: list[dict] = []
    m = _FOLDER_ID_RE.search(source)
    folder_id = (m.group(1) or m.group(2)) if m else None
    data = index_data(source=source, observed_at=observed_at, folder_id=folder_id)
    if len(blob) > MAX_INDEX_BYTES:
        issues.append(issue(
            "index-too-large", source=source,
            expected=f"≤{MAX_INDEX_BYTES} байт", actual=len(blob),
            next="индекс усечён — выбор редакции по неполному списку "
                 "запрещён"))
        return envelope("bsu.index/1", status_of(issues), data, issues)
    entries, recognized = parse_index_html(blob)
    books = data["books"]
    if not recognized:
        issues.append(issue(
            "markup-unrecognized", source=source,
            expected="разметка публичной папки с записями файлов",
            next="разметка изменилась — квалифицировать формат заново"))
    for e in entries:
        if not e["name"].lower().endswith((".xlsx", ".xls")):
            continue
        books.append({
            "id": e["id"],
            "name": e["name"],
            "modifiedHint": e["modified"],
            "courseHint": _hint_course(e["name"]),
            "semesterHint": _hint_semester(e["name"]),
            "yearHint": _hint_year(e["name"]),
        })
    if recognized and not books:
        issues.append(issue(
            "book-list-empty", source=source,
            expected="хотя бы один файл расписания XLSX",
            next="проверить папку или указать иной источник"))
    return envelope("bsu.index/1", status_of(issues), data, issues)


def fetch_index_document(url: str = FPMI_SCHEDULE_FOLDER_URL, *, fetch=None, client=None) -> dict:
    try:
        blob = _fetch(url, fetch, client, "schedule-index", MAX_INDEX_BYTES)
    except Exception as exc:  # noqa: BLE001 - injectable transport
        issues = [_fetch_issue(exc, "index")]
        return envelope("bsu.index/1", status_of(issues), index_data(), issues)
    return index_document(blob, source=url,
                          observed_at=datetime.now().isoformat(timespec="seconds"))


# ---------------------------------------------------------------------------
# Выбор редакции
# ---------------------------------------------------------------------------

def _select_edition(books: list[dict], year: str, course: int,
                    semester: int) -> tuple[dict | None, list[dict]]:
    exact = [b for b in books
             if b["yearHint"] == year and b["courseHint"] == course
             and b["semesterHint"] == semester]
    if len(exact) == 1:
        return exact[0], []
    if len(exact) > 1:
        return None, [issue(
            "edition-ambiguous", expected="одна редакция года/курса/семестра",
            actual=[{"id": b["id"], "name": b["name"],
                     "modifiedHint": b["modifiedHint"]} for b in exact],
            next="время изменения не выбирает редакцию — указать --book-id")]
    possible = [b for b in books
                if all(b[k] is None or b[k] == v for k, v in
                       (("yearHint", year), ("courseHint", course),
                        ("semesterHint", semester)))]
    if len(possible) == 1:
        return possible[0], []
    if len(possible) > 1:
        return None, [issue(
            "edition-ambiguous", expected="однозначные признаки редакции",
            actual=[{"id": b["id"], "name": b["name"],
                     "modifiedHint": b["modifiedHint"]} for b in possible],
            next="указать --book-id или иной источник")]
    return None, [issue(
        "edition-not-found",
        expected=f"книга {year}, курс {course}, семестр {semester}",
        actual=[{"id": b["id"], "name": b["name"]} for b in books],
        next="проверить папку или указать --book/--url")]


# ---------------------------------------------------------------------------
# Шапка области (год/курс/семестр)
# ---------------------------------------------------------------------------

def _find_scope(ws) -> tuple[dict | None, list[dict]]:
    """Единственная ячейка области с курсом и семестром; год — из неё
    или из названия листа."""
    issues: list[dict] = []
    cands: list[tuple[str, int, int, str | None]] = []
    for row in ws.iter_rows(min_row=1, max_row=min(ws.max_row or 1, 25)):
        for cell in row:
            t = _norm(cell.value)
            if not t:
                continue
            cm, sm = _COURSE_RE.search(t), _SEMESTER_RE.search(t)
            if cm and sm:
                cands.append((cell.coordinate,
                              int(cm.group(1) or cm.group(2)),
                              int(sm.group(1) or sm.group(2)),
                              _hint_year(t)))
    if not cands:
        issues.append(issue(
            "scope-unknown", source=ws.title,
            expected="ячейка с курсом и семестром (напр. C8)",
            next="шапка книги не содержит области — квалифицировать формат"))
        return None, issues
    distinct = {(c, s) for _, c, s, _ in cands}
    if len(distinct) > 1:
        issues.append(issue(
            "scope-ambiguous", source=";".join(c[0] for c in cands),
            expected="одна область год/курс/семестр",
            actual=[{"cell": c, "course": co, "semester": s}
                    for c, co, s, _ in cands],
            next="несколько противоречивых шапок — проверить книгу"))
        return None, issues
    cell, course, semester, year = cands[0]
    if year is None:
        year = _hint_year(ws.title)
    if year is None:
        issues.append(issue(
            "year-unknown", source=f"'{ws.title}'!{cell}",
            expected="учебный год в шапке или названии листа",
            next="добавить год в книгу или указать явно"))
        return None, issues
    return {"year": year, "course": course, "semester": semester,
            "cell": cell}, issues


# ---------------------------------------------------------------------------
# Структура сетки расписания
# ---------------------------------------------------------------------------

def _cellref(ws, r: int, c: int) -> str:
    return f"'{ws.title}'!{get_column_letter(c)}{r}"




def _value_row_end(ws) -> int:
    """Последняя строка с реальным значением, игнорируя formatting-only хвост.

    `ws.max_row` в XLSX раздувается от пустых стилей и бордюров. Внутренний
    индекс openpyxl уже материализован при чтении книги, поэтому фильтр по
    нему не обходит миллионы пустых строк и не обрезает строки с данными.
    """
    rows = []
    for (r, _), cell in getattr(ws, "_cells", {}).items():
        value = cell.value
        if value is not None and (not isinstance(value, str) or value.strip()):
            rows.append(r)
    return max(rows, default=0)


def _find_day_spans(ws, merges) -> tuple[int | None, list[dict]]:
    """Колонка дней и объединённые диапазоны (weekday, r0, r1)."""
    best_col, best_hits = None, 0
    row_end = _value_row_end(ws)
    for c in range(1, min(ws.max_column or 1, 8) + 1):
        hits = sum(1 for r in range(1, row_end + 1)
                   if _norm(ws.cell(r, c).value) in _WEEKDAYS)
        if hits > best_hits:
            best_col, best_hits = c, hits
    if best_col is None or best_hits < 2:
        return None, []
    spans: list[dict] = []
    covered: set[int] = set()
    for mr in sorted(ws.merged_cells.ranges, key=lambda x: x.min_row):
        if mr.min_col <= best_col <= mr.max_col:
            label = _norm(ws.cell(mr.min_row, mr.min_col).value)
            if label in _WEEKDAYS:
                spans.append({"weekday": _WEEKDAYS[label],
                              "r0": mr.min_row, "r1": mr.max_row,
                              "ref": f"'{ws.title}'!{mr.coord}"})
                covered.update(range(mr.min_row, mr.max_row + 1))
    for r in range(1, row_end + 1):
        if r in covered:
            continue
        label = _norm(ws.cell(r, best_col).value)
        if label in _WEEKDAYS:
            spans.append({"weekday": _WEEKDAYS[label], "r0": r, "r1": r,
                          "ref": _cellref(ws, r, best_col)})
    spans.sort(key=lambda s: s["r0"])
    return best_col, spans


def _time_in(text: str) -> tuple[str, str] | None:
    m = _TIME_RE.search(text)
    if not m:
        return None
    return f"{int(m.group(1)):02d}:{m.group(2)}", f"{int(m.group(3)):02d}:{m.group(4)}"


def _find_time_cols(ws, day_col: int, r0: int, r1: int) -> tuple[int | None, int | None]:
    """Базовая и альтернативная колонки времени справа от колонки дней."""
    base = alt = None
    for c in range(day_col + 1, day_col + 4):
        # An assignment containing an interval is not a clock column.
        labels = [_norm(ws.cell(r, c).value) for r in range(r0, r1 + 1)]
        hits = sum(bool(_TIME_RE.fullmatch(t) or _TIME_AT_RE.fullmatch(t)) for t in labels)
        if base is None and hits >= 2:
            base = c
        elif base is not None and hits >= 1:
            nonempty = sum(bool(t) for t in labels)
            if hits == nonempty:  # колонка целиком про время, не текст назначений
                alt = c
                break
    return base, alt


_GROUP_RE = re.compile(r"(\d{1,2})(?:\s*(?:групп[аы]?|гр\.?))?", re.IGNORECASE)
_SUBGROUP_RE = re.compile(r"[АБВГД]", re.IGNORECASE)
_DOCUMENT_RE = re.compile(
    r"выписка|расписани|университет|факультет|очная|форма получения|курс.*семестр", re.IGNORECASE)


def _group_label(text):
    # The last group in live workbooks carries a parenthetical qualifier.
    if re.search(r"гр", text, re.IGNORECASE):
        text = re.sub(r"\s*\([^()]+\)$", "", text)
    return _GROUP_RE.fullmatch(text)


def _short_label(text: str) -> bool:
    t = text.strip()
    return bool(_GROUP_RE.fullmatch(t) or _SUBGROUP_RE.fullmatch(t))


def _area(merges, r, c):
    return merges.get((r, c), (r, c, r, c))


def _ref(ws, merges, r, c):
    r0, c0, r1, c1 = _area(merges, r, c)
    start = _cellref(ws, r0, c0)
    return start if (r0, c0) == (r1, c1) else f"{start}:{get_column_letter(c1)}{r1}"


def _eff_label(ws, merges, r: int, c: int) -> str:
    r0, c0, _, _ = _area(merges, r, c)
    value = ws.cell(r0, c0).value
    return " ".join(str(value).split()) if value is not None else ""


def _resolve_grid(ws, merges, day_col, time_cols, data_start, scope_row=0):
    columns = [c for c in range(day_col + 1, ws.max_column + 1) if c not in time_cols]
    parity_row = groups_row = None
    for r in range(1, data_start):
        labels = [_eff(ws, merges, r, c) for c in columns]
        if parity_row is None and sum(bool(_EVEN_RE.search(t)) for t in labels) >= 2:
            parity_row = r
        if r > scope_row and groups_row is None and sum(
            bool(_group_label(t)) for t in labels
        ) >= 2:
            groups_row = r
    cols = {}
    if groups_row is None:
        return {"cols": cols, "groupsRow": None}

    sub_row = groups_row + 1
    subgroups = {}
    if sub_row < data_start:
        for c in columns:
            label = _eff_label(ws, merges, sub_row, c)
            if _area(merges, sub_row, c)[0] == sub_row and _SUBGROUP_RE.fullmatch(label):
                subgroups[c] = label.upper()
        if len(subgroups) < 2:
            subgroups.clear()

    for c in columns:
        group = _group_label(_eff_label(ws, merges, groups_row, c))
        if not group:
            continue
        refs = [_ref(ws, merges, groups_row, c)]
        if c in subgroups:
            refs.append(_ref(ws, merges, sub_row, c))
        labels = []
        for r in range(scope_row + 1, groups_row):
            t = _eff_label(ws, merges, r, c)
            if (r == parity_row or not t or _DOCUMENT_RE.search(t)
                    or _area(merges, r, c)[0] != r or _short_label(t)
                    or re.match(r"\d{1,2}[.:]\d{2}", t)):
                continue
            labels.append(t)
            refs.append(_ref(ws, merges, r, c))
        band = None
        if parity_row:
            band = _phase_of_cell(_eff(ws, merges, parity_row, c))
            if band:
                refs.append(_ref(ws, merges, parity_row, c))
        cols[c] = {
            "group": str(int(group[1])), "subgroup": subgroups.get(c),
            "stream": labels[0] if labels else None,
            "department": labels[-1] if len(labels) > 1 else None,
            "band": band, "headerRefs": refs,
        }
    return {"cols": cols, "groupsRow": groups_row}


_RANK_RE = re.compile(
    r"\b(?:(?:[СC]тарш\w*\s+|[СC]т\.?\s*)преподавател\w*|[СC]т\.?\s*пр(?:еп)?\.?|"
    r"[кд]\.(?:ф\.-м\.|[тпэиюг]\.)?н\.?|и\.?\s*о\.?|"
    r"профессора?|проф\.?|доцента?|доц\.?|ассистент|асс\.?|преподавател\w*|"
    r"преп\.?|зав\.?\s*каф\w*)(?!\w)", re.IGNORECASE)


def _teachers_in(text: str) -> list[dict]:
    """Токены «Фамилия И.И.» в тексте ячейки."""
    return [{"surname": m.group(1), "initials": f"{m.group(2)}.{m.group(3)}.",
             "text": m.group(0)}
            for m in _TEACHER_RE.finditer(text)]


def _teacher_request(value: str) -> dict | None:
    m = _TEACHER_REQ_RE.match(value)
    if not m:
        return None
    initials = f"{m.group(2)}.{m.group(3)}." if m.group(2) else None
    return {"surname": m.group(1), "initials": initials}


def _norm_person(s: str) -> str:
    return _norm(s).replace("ё", "е").replace(" ", "")


def _teacher_matches(req: dict, token: dict) -> bool:
    if _norm_person(req["surname"]) != _norm_person(token["surname"]):
        return False
    if req["initials"] and token["initials"]:
        return _norm_person(req["initials"]) == _norm_person(token["initials"])
    return True


def _kind_of(text: str) -> tuple[str | None, bool]:
    text = _RANK_RE.sub(" ", text)
    hits = {k for k, rx in _KIND_MARKS if rx.search(text)}
    if len(hits) == 1:
        return next(iter(hits)), False
    return (next(iter(sorted(hits))) if hits else None), len(hits) > 1


def _phase_of_cell(text: str) -> str | None:
    if _ODD_RE.search(text):
        return "odd"
    if _EVEN_RE.search(text):
        return "even"
    if _EVERY_RE.search(text):
        return "every"
    return None


def _bound_year(month: int, scope_year: str) -> int:
    y1 = int(scope_year.split("-")[0])
    return y1 if month >= 9 else y1 + 1


_DATE_TOKEN_RE = re.compile(r"\b\d{1,2}\.\d{2}\b")
_DM = r"\d{1,2}\.\d{2}(?:\.(?:\d{4}|\d{2}))?"
_RANGE_RE = re.compile(rf"(?<![\d.])({_DM})\s*[-–—]\s*({_DM})(?![\d.])")
_BOUND_RE = re.compile(rf"\b(с|по)\s*({_DM})(?![\d.])", re.IGNORECASE)
_PAREN_RE = re.compile(r"\(([^()]*)\)")
_TRAILING_RE = re.compile(r"(?<!\d)[–—-]\s*(\d{1,2}(?:[.,;][^\n]*)?)\s*$", re.MULTILINE)
_TRAILING_LIST_RE = re.compile(
    r"(?<![\d.])(\d{1,2}(?:\.\d{1,2})?[ \t]*[,;][ \t]*[^\n]+)$", re.MULTILINE)
_ROOM_RE = re.compile(r"\bауд(?:итория)?\.?\s*([\w/-]+)", re.IGNORECASE)


def _date_of(value: str, year: str) -> str:
    d, m, *years = map(int, value.split("."))
    y = years[0] if years else _bound_year(m, year)
    return date(2000 + y if y < 100 else y, m, d).isoformat()


def _date_list(text: str, year: str) -> list[str]:
    result = []
    for part in text.split(";"):
        suffix = None
        for token in reversed(part.split(",")):
            token = token.strip()
            if re.fullmatch(_DM, token):
                suffix = token[token.index("."):]
            elif suffix and re.fullmatch(r"\d{1,2}", token):
                token += suffix
            else:
                raise ValueError("ambiguous date list")
            result.append(_date_of(token, year))
    return result


def _empty_bounds():
    return {"from": None, "to": None, "source": {}}


def _calendar(text: str, year: str):
    """Collect bounds and explicit dates, masking them before clock detection."""
    bounds = _empty_bounds()
    dates = set()
    invalid = False

    def set_bound(key, value, source):
        nonlocal invalid
        try:
            parsed = _date_of(value, year)
            if bounds[key] and bounds[key] != parsed:
                invalid = True
            bounds[key] = parsed
            bounds["source"][key] = source
        except ValueError:
            invalid = True

    def bound(m):
        key = "from" if m[1].lower() == "с" else "to"
        set_bound(key, m[2], m[0])
        return " "

    def interval(m):
        set_bound("from", m[1], m[0])
        set_bound("to", m[2], m[0])
        return " "

    def explicit(m):
        nonlocal invalid
        t = m[1].strip()
        if not _DATE_TOKEN_RE.search(t):
            return m[0]
        if match := _RANGE_RE.fullmatch(t):
            return bare_range(match)
        if not re.match(r"\d", t) and not re.search(r"[,;]\s*\d", t):
            return m[0]
        try:
            dates.update(_date_list(t, year))
        except ValueError:
            invalid = True
        return " "

    def bare_range(m):
        return interval(m) if _calendar_range(m) else m[0]

    def trailing(m):
        if re.search(r"\d[.:]\d\d[ \t]*$", text[:m.start()]):
            return m[0]
        return explicit(m)

    text = _PAREN_RE.sub(explicit, text)
    if any(_DATE_TOKEN_RE.search(m[0]) for m in re.finditer(r"\(\s*\d[^()\n]*(?:\n|$)", text)):
        invalid = True
    text = _RANGE_RE.sub(bare_range, text)
    text = _BOUND_RE.sub(bound, text)
    text = _TRAILING_RE.sub(trailing, text)
    text = _TRAILING_LIST_RE.sub(explicit, text)
    if bounds["from"] and bounds["to"] and bounds["from"] > bounds["to"]:
        invalid = True
    return bounds, [] if invalid else sorted(dates), invalid, text


def _clock_interval(m):
    h1, m1, h2, m2 = map(int, m.groups())
    if "." in m[0] and 1 <= m1 <= 12 and 1 <= m2 <= 12:
        return False  # A plausible calendar interval has priority.
    return (7 <= h1 <= 22 and 7 <= h2 <= 23 and m1 < 60 and m2 < 60
            and 30 <= (h2 - h1) * 60 + m2 - m1 <= 240)


def _calendar_range(match):
    clock = _TIME_RE.fullmatch(match[0])
    return clock is None or not _clock_interval(clock)


def _has_bounds(text):
    return bool(_BOUND_RE.search(text)) or any(_calendar_range(m) for m in _RANGE_RE.finditer(text))


def _alt_time_of(text: str) -> dict | None:
    for m in _TIME_RE.finditer(text):
        if _clock_interval(m):
            h1, m1, h2, m2 = map(int, m.groups())
            return {"localStart": f"{h1:02}:{m1:02}", "localEnd": f"{h2:02}:{m2:02}",
                    "source": m[0]}
    m = _TIME_AT_RE.search(_TIME_RE.sub("", text))
    if m and 7 <= int(m[1]) <= 22 and int(m[2]) < 60:
        return {"localStart": f"{int(m[1]):02}:{m[2]}", "localEnd": None, "source": m[0]}
    return None


def _discipline_of(text: str) -> str | None:
    for line in text.splitlines():
        # A single-cell assignment can have a title before the teacher.
        line = _TEACHER_RE.split(line, maxsplit=1)[0]
        line = _RANK_RE.sub(" ", line)
        line = _ROOM_RE.sub("", line)
        line = _TIME_AT_RE.sub("", _TIME_RE.sub("", line))
        line = re.sub(r"\b(?:не\s*)?ч[её]тн\w*\.?\s*(?:нед\w*\.?)?|еженедельн\w*|"
                      r"кажд\w*\s+недел\w*|(?:^|,)\s*поток\b.*", "", line, flags=re.IGNORECASE)
        line = re.sub(r"\b(?:лабораторн\w*(?:\s+работ\w*)?|лаб|лекци\w*|лек|"
                      r"практич\w*(?:\s+занят\w*)?|практ|семинар|пр|уср|консультаци\w*)\b\.?",
                      "", line, flags=re.IGNORECASE)
        line = " ".join(re.sub(r"\(\s*\)", "", line).split()).strip(" ,;.-–—")
        if re.search(r"[а-яёa-z]", line, re.IGNORECASE):
            return line
    return None


def _assignments(text, year):
    """Pair complete intervals locally. Never borrow a bound from another clause."""
    teachers = [t["text"] for t in _teachers_in(text)]
    if len(teachers) > 1 and _has_bounds(text):
        shared = [line for line in text.splitlines() if not _TEACHER_RE.search(line)]
        local = "\n".join(line for line in text.splitlines() if _TEACHER_RE.search(line))
        names = list(_TEACHER_RE.finditer(local))
        if len(names) != len(teachers):
            return [(teachers, text, True)]
        start = names[0].start()
        prefix = local[:start]
        if _has_bounds(prefix) or _ROOM_RE.search(prefix):
            start = 0
        else:
            shared.append(prefix)
        # A comma before a room belongs to that teacher. Split only at the
        # last separator before the next name, keeping each interval intact.
        clauses = []
        for prev, following in pairwise(names):
            split = max(local.rfind(sep, prev.end(), following.start()) for sep in ",;\n")
            if split < 0:
                return [(teachers, text, True)]
            clauses.append(local[start:split])
            start = split + 1
        clauses.append(local[start:])
        paired = []
        for teacher, clause in zip(teachers, clauses, strict=True):
            bounds, _, invalid, _ = _calendar(clause, year)
            if invalid or not bounds["from"] or not bounds["to"]:
                return [(teachers, text, True)]
            paired.append(([teacher], "\n".join([*shared, clause]), False))
        return paired
    return [(teachers, text, False)]


def _groups(cols, covered):
    grouped = {}
    for c in covered:
        col = cols[c]
        key = col["group"], col["stream"], col["department"]
        grouped.setdefault(key, set()).add(col["subgroup"])
    result = []
    for (group, stream, dept), subgroups in grouped.items():
        complete = {col["subgroup"] for col in cols.values()
                    if col["group"] == group and col["stream"] == stream and col["subgroup"]}
        if len(complete) > 1 and subgroups - {None} == complete:
            subgroups = {None}
        for sub in sorted(subgroups, key=lambda x: x or ""):
            entry = {"group": group, "subgroup": sub, "stream": stream}
            if dept is not None:
                entry["department"] = dept
            result.append(entry)
    return result


def _neighbors(ws, merges, rows, c):
    seen = set()
    for r in rows:
        ref = _ref(ws, merges, r, c)
        if ref in seen:
            continue
        seen.add(ref)
        r0, c0, _, _ = _area(merges, r, c)
        raw = ws.cell(r0, c0).value
        # Excel may store a standalone lesson date as a native date in the room row.
        value = f"({raw:%d.%m.%Y})" if isinstance(raw, date) else _eff_label(ws, merges, r, c)
        if _TEACHER_RE.search(value):
            break
        if value:
            yield value, ref


def _column_context(ws, merges, area, block, c, text, year, next_t):
    r0, _, r1, _ = area
    t0, _, t1, _ = block
    title = _discipline_of(_calendar(text, year)[3])
    room_match = _ROOM_RE.search(text)
    room = room_match[1] if room_match else None
    parts, refs = [], []
    if t1 > t0 and not title:
        for value, ref in _neighbors(ws, merges, range(r0 - 1, t0 - 1, -1), c):
            parts.append(value)
            refs.append(ref)
            title = _discipline_of(_calendar(value, year)[3])
            if title:
                break
    if t1 > t0:
        for value, ref in _neighbors(ws, merges, range(r1 + 1, next_t or t1 + 1), c):
            _, _, invalid, masked = _calendar(value, year)
            rest = masked.strip()
            if next_t:
                # The next lesson can start with a discipline above its teacher.
                # Only an unambiguous room or date belongs to the current lesson.
                room_only = re.fullmatch(r"(?:ауд(?:итория)?\.?\s*)?\d+[\w/-]*", rest, re.IGNORECASE)
                if invalid or (rest and not room_only):
                    break
            parts.append(value)
            refs.append(ref)
            if room_match:
                continue
            match = _ROOM_RE.search(rest)
            if match:
                room = match[1]
            elif _phase_of_cell(rest):
                if number := re.match(r"^(\d+[а-яА-Я]?)(?:\s|,|$)", rest):
                    room = number[1]
            elif rest and not _alt_time_of(rest) and not re.match(r"^\d{1,2}\.\d\d\b", rest):
                room = rest
    return title, room, "\n".join(parts), refs


def _metadata(text, extra, year, band, cell, ambiguous_handover, multiple):
    combined = text + "\n" + extra
    bounds, dates, invalid, masked = _calendar(combined, year)
    ambiguities = []

    def flag(code, detail):
        ambiguities.append({"code": code, "source": cell, "detail": detail})

    if ambiguous_handover or (multiple and _has_bounds(extra)):
        bounds = _empty_bounds()
        flag("bounds-ambiguous",
             "несколько преподавателей с неоднозначной датой передачи — даты не развёрнуты")
    elif invalid:
        flag("dates-ambiguous", "некорректные или неоднозначные даты")
    kind, conflict = _kind_of(masked)
    if kind is None:
        flag("kind-unknown", "вид занятия не обозначен")
    elif conflict:
        flag("kind-conflict", "несколько меток вида")
    phases = {p for part in masked.splitlines() if (p := _phase_of_cell(part))}
    if band:
        phases.add(band)
    phase = next(iter(phases)) if len(phases) == 1 else "unknown"
    if len(phases) > 1:
        flag("phase-conflict", "метки чётности не согласованы")
    if phase == "unknown":
        flag("phase-unknown", "нет однозначной метки чётности")
    return {"kind": kind, "phase": phase, "bounds": bounds, "explicitDates": dates,
            "altTime": _alt_time_of(masked), "ambiguities": ambiguities}


def _cell_slots(ws, merges, cols, day, r, c, text, year, base_col, alt_col):
    area = _area(merges, r, c)
    block = _area(merges, r, base_col) if base_col else (r, c, r, c)
    # A later assignment can overlap just part of a merged teacher's span.
    next_t = next((
        row for row in range(area[2] + 1, block[2] + 1)
        if any(_TEACHER_RE.search(_eff_label(ws, merges, row, col)) for col in range(c, area[3] + 1))
    ), None)
    cell = _cellref(ws, r, c)
    refs = [day["ref"], _ref(ws, merges, r, c)]
    times = None
    if base_col:
        times = _time_in(_eff_label(ws, merges, r, base_col))
        refs.append(_ref(ws, merges, r, base_col))
    alt = None
    if alt_col:
        alt = _alt_time_of(_eff_label(ws, merges, r, alt_col))
        if alt:
            alt["source"] = _ref(ws, merges, r, alt_col)
            refs.append(alt["source"])
    for teachers, clause, handover in _assignments(text, year):
        partitions = {}
        for cc in range(c, area[3] + 1):
            if cc not in cols:
                continue
            title, room, extra, sources = _column_context(ws, merges, area, block, cc, clause, year, next_t)
            meta = _metadata(clause, extra, year, cols[cc]["band"], cell, handover, len(teachers) > 1)
            meta["altTime"] = meta["altTime"] or alt
            a = meta["altTime"] or {}
            b = meta["bounds"]
            key = (title, room, meta["kind"], meta["phase"], b["from"], b["to"],
                   tuple(meta["explicitDates"]), a.get("localStart"), a.get("localEnd"),
                   tuple(x["code"] for x in meta["ambiguities"]))
            slot, covered = partitions.setdefault(key, ({
                "cell": cell, "row": r, "assignment": None, "teachers": teachers,
                "discipline": title, "room": room, "weekday": day["weekday"],
                "localStart": times[0] if times else None, "localEnd": times[1] if times else None,
                "sourceRanges": refs.copy(), "instances": [], **meta,
            }, []))
            covered.append(cc)
            slot["sourceRanges"].extend(sources + cols[cc]["headerRefs"])
        for slot, covered in partitions.values():
            slot["groups"] = _groups(cols, covered)
            slot["sourceRanges"] = list(dict.fromkeys(slot["sourceRanges"]))
            if not times:
                slot["ambiguities"].append({"code": "time-unknown", "source": cell,
                                            "detail": "базовое время строки не распознано"})
            yield slot


def _day_of_row(spans: list[dict], r: int) -> dict | None:
    for s in spans:
        if s["r0"] <= r <= s["r1"]:
            return s
    return None


def parse_schedule_book(blob: bytes, *, scope_req: dict) -> tuple[dict, list[dict]]:
    """XLSX → {scope, teachers, slots, conflicts}; чистый разбор, без сети."""
    issues: list[dict] = []
    data: dict = {"scope": None, "teachers": [], "slots": [], "conflicts": []}
    if not blob[:4].startswith(b"PK\x03\x04"):
        issues.append(issue(
            "book-format", expected="XLSX (zip)", actual=blob[:8].hex(),
            next="файл не является книгой Excel"))
        return data, issues
    if len(blob) > MAX_BOOK_BYTES:
        issues.append(issue(
            "book-format", expected=f"≤{MAX_BOOK_BYTES} байт",
            actual=len(blob), next="книга превышает лимит размера"))
        return data, issues
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            unpacked = sum(i.file_size for i in zf.infolist())
        if unpacked > MAX_UNPACKED_BYTES:
            issues.append(issue(
                "book-too-large", expected=f"≤{MAX_UNPACKED_BYTES} байт "
                "в распакованном виде", actual=unpacked,
                next="книга превышает лимит распаковки — не открываем"))
            return data, issues
    except zipfile.BadZipFile:
        issues.append(issue(
            "book-format", expected="валидный zip-архив XLSX",
            next="файл повреждён или не является книгой"))
        return data, issues
    try:
        wb = openpyxl.load_workbook(io.BytesIO(blob), data_only=True,
                                    keep_links=False)
    except Exception as exc:  # noqa: BLE001
        issues.append(issue(
            "book-format", actual=type(exc).__name__,
            next="книга не открывается как XLSX"))
        return data, issues

    # лист: содержит колонку дней; несколько кандидатов — блок
    cands = []
    for ws in wb.worksheets:
        col, spans = _find_day_spans(ws, _merged_map(ws))
        if col is not None and spans:
            cands.append((ws, col, spans))
    if len(cands) != 1:
        issues.append(issue(
            "sheet-not-found" if not cands else "sheet-ambiguous",
            expected="один лист с сеткой расписания",
            actual=[c[0].title for c in cands] or wb.sheetnames,
            next="указать книгу с единственной сеткой"))
        return data, issues
    ws, day_col, spans = cands[0]
    merges = _merged_map(ws)

    scope, scope_issues = _find_scope(ws)
    issues.extend(scope_issues)
    if scope is None:
        return data, issues
    data["scope"] = scope
    for key, req in (("year", scope_req["year"]),
                     ("course", scope_req["course"]),
                     ("semester", scope_req["semester"])):
        if scope[key] != req:
            issues.append(issue(
                "scope-mismatch", source=f"'{ws.title}'!{scope['cell']}",
                field=key, expected=req, actual=scope[key],
                next="редакция книги не совпадает с запрошенной областью"))
            return data, issues

    r0_data = spans[0]["r0"]
    base_col, alt_col = _find_time_cols(ws, day_col, r0_data, spans[-1]["r1"])
    grid = _resolve_grid(ws, merges, day_col, (base_col, alt_col), r0_data, ws[scope["cell"]].row)
    if not grid["cols"]:
        issues.append(issue(
            "header-unrecognized", source=ws.title,
            expected="строки групп/подгрупп над сеткой",
            next="шапка групп не распознана — квалифицировать формат"))
        return data, issues

    slots: list[dict] = []
    all_teachers: dict[str, dict] = {}
    for r in range(r0_data, max(s["r1"] for s in spans) + 1):
        day = _day_of_row(spans, r)
        if day is None:
            continue
        for c in grid["cols"]:
            if _area(merges, r, c)[:2] != (r, c):
                continue
            text = str(ws.cell(r, c).value or "").strip()
            teachers = _teachers_in(text)
            if not teachers:
                continue
            for t in teachers:
                all_teachers[t["text"]] = t
            slots.extend(_cell_slots(ws, merges, grid["cols"], day, r, c, text,
                                     scope["year"], base_col, alt_col))
    data["slots"] = slots
    data["teachers"] = sorted(all_teachers)
    return data, issues


# ---------------------------------------------------------------------------
# Вычисленные даты и исключения
# ---------------------------------------------------------------------------

def _isodate(s: str | None) -> date | None:
    return date.fromisoformat(s) if s else None


def _unroll(slot: dict, from_d: date, to_d: date,
            anchor: date | None,
            max_instances: int | None = None) -> list[dict]:
    """Даты слота в [from_d, to_d]: день недели, границы, фаза.

    Развёртка ограничена сверху даже при будущем появлении более частых
    правил повторения: серия не может молча раздуть результат до тысяч
    экземпляров.
    """
    if max_instances is None:
        max_instances = MAX_SERIES_INSTANCES
    wd = _WEEKDAY_NUM[slot["weekday"]]
    b_from = _isodate(slot["bounds"].get("from"))
    b_to = _isodate(slot["bounds"].get("to"))
    lo = max(from_d, b_from) if b_from else from_d
    hi = min(to_d, b_to) if b_to else to_d
    out: list[dict] = []
    if hi < lo:
        return out
    phase = slot["phase"]
    if phase in ("even", "odd"):
        if anchor is None:
            return out
        want = 0 if phase == "even" else 1
    else:
        want = None
    for ordinal in range(lo.toordinal() + (wd - lo.weekday()) % 7, hi.toordinal() + 1, 7):
        d = date.fromordinal(ordinal)
        if want is not None:
            monday = d - timedelta(days=d.weekday())
            idx = (monday - anchor).days // 7
            if idx % 2 != want:
                continue
        if len(out) >= max_instances:
            raise SeriesLimitError(
                f"series exceeds {max_instances} instances")
        out.append({"date": d.isoformat(),
                    "localStart": slot["localStart"],
                    "localEnd": slot["localEnd"],
                    "ordinal": len(out) + 1,
                    "source": slot["cell"]})
    return out


def _exc_matches_slot(exc: dict, slot: dict) -> bool:
    if exc.get("discipline") and _norm(exc["discipline"]) != _norm(
            slot.get("discipline") or ""):
        return False
    if exc.get("group"):
        g = _norm(exc["group"])
        return any(_norm(gr["group"]) == g for gr in slot["groups"])
    return True


def _valid_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def _minutes(clock):
    h, m = map(int, clock.split(":"))
    return h * 60 + m


def _move_times(value, inst):
    clock = r"(?:[01]\d|2[0-3]):[0-5]\d"
    if not isinstance(value, str) or not re.fullmatch(rf"{clock}(?:-{clock})?", value):
        raise ValueError("invalid move time")
    start, _, end = value.partition("-")
    if end:
        if end <= start:
            raise ValueError("invalid interval")
        return start, end
    if inst and inst["localEnd"] and inst["localStart"]:
        duration = _minutes(inst["localEnd"]) - _minutes(inst["localStart"])
        finish = _minutes(start) + duration
        if duration <= 0 or finish >= 1440:
            raise ValueError("invalid duration")
        return start, f"{finish // 60:02}:{finish % 60:02}"
    return start, None


def _valid_exception(exc):
    if not isinstance(exc, dict) or not _valid_date(exc.get("date")):
        return False
    if exc.get("action") == "cancel":
        return True
    if exc.get("action") != "move" or not _valid_date(exc.get("newDate")):
        return False
    if "newTime" in exc:
        try:
            _move_times(exc["newTime"], None)
        except ValueError:
            return False
    return True


def _apply_exceptions(slots: list[dict], exceptions: list[dict], issues: list[dict]) -> bool:
    # Resolve every target against the original snapshot, including cancelled dates.
    originals = [(s, i, i["date"]) for s in slots for i in s["instances"]]
    used = set()
    if not isinstance(exceptions, list):
        issues.append(issue("exception-invalid", field="exceptions"))
        return False
    for exc in exceptions:
        if not _valid_exception(exc):
            issues.append(issue("exception-invalid", field="exceptions"))
            continue
        matched = [(s, i) for s, i, d in originals
                   if d == exc["date"] and _exc_matches_slot(exc, s)]
        if len(matched) != 1:
            code = "exception-ambiguous" if matched else "exception-unmatched"
            issues.append(issue(code, source=exc.get("source"), field="exceptions",
                                actual={"date": exc["date"], "matches": len(matched)}))
            continue
        slot, inst = matched[0]
        key = id(slot), exc["date"]
        if key in used:
            issues.append(issue("exception-duplicate", source=exc.get("source")))
            continue
        if exc["action"] == "cancel":
            slot["instances"].remove(inst)
        else:
            start, end = inst["localStart"], inst["localEnd"]
            if "newTime" in exc:
                try:
                    start, end = _move_times(exc["newTime"], inst)
                except ValueError:
                    issues.append(issue("exception-invalid", field="newTime"))
                    continue
            inst.update({
                "originalTime": {"localStart": inst["localStart"], "localEnd": inst["localEnd"]},
                "originalDate": inst["date"],
                "exception": {"action": "move", "originalDate": inst["date"],
                              "source": exc.get("source")},
                "date": exc["newDate"], "localStart": start, "localEnd": end,
            })
        used.add(key)
    for slot in slots:
        slot["instances"].sort(key=lambda i: (i["date"], i["localStart"] or ""))
    return bool(used)


def _check_collisions(slots, issues):
    by_date = {}
    for slot in slots:
        for inst in slot["instances"]:
            start, end = inst["localStart"], inst["localEnd"]
            if not start:
                continue
            # Separate occurrences of one series remain distinct after a move.
            identity = (inst["source"], slot["discipline"], slot["kind"],
                        inst.get("originalDate", inst["date"]))
            day = by_date.setdefault(inst["date"], [])
            for other, a, b in day:
                if other == identity:
                    continue
                if start == a or (end and b and start < b and a < end):
                    issues.append(issue("exception-collision", source=inst["source"],
                                        actual={"date": inst["date"], "other": other[0]}))
                    break
            day.append((identity, start, end))


def _explicit_instances(slot, start, end):
    lo = max(start, _isodate(slot["bounds"]["from"]) or start)
    hi = min(end, _isodate(slot["bounds"]["to"]) or end)
    out = []
    for value in slot["explicitDates"]:
        if lo <= _isodate(value) <= hi:
            if len(out) >= MAX_SERIES_INSTANCES:
                raise SeriesLimitError
            out.append({"date": value, "localStart": slot["localStart"],
                        "localEnd": slot["localEnd"], "ordinal": len(out) + 1,
                        "source": slot["cell"]})
    return out


def _expand(slots, start, end, anchor, issues):
    missing, overflow = [], []
    for slot in slots:
        if any(a["code"] in ("bounds-ambiguous", "dates-ambiguous") for a in slot["ambiguities"]):
            continue
        try:
            if slot["explicitDates"]:
                slot["instances"] = _explicit_instances(slot, start, end)
            elif slot["phase"] in ("even", "odd") and anchor is None:
                missing.append(slot["cell"])
            elif slot["phase"] != "unknown":
                slot["instances"] = _unroll(slot, start, end, anchor)
        except SeriesLimitError:
            overflow.append(slot["cell"])
    if missing:
        issues.append(issue("phase-anchor-missing", source=";".join(missing),
                            expected="якорь чётной недели (--even-week-start)"))
    if overflow:
        issues.append(issue("series-too-large", source=";".join(overflow),
                            expected=f"≤{MAX_SERIES_INSTANCES} экземпляров на слот"))


def slots_data(teacher, period_from, period_to, *, book_id=None, book_bytes=None):
    return {
        "bookId": book_id,
        "sha": hashlib.sha256(book_bytes).hexdigest() if book_bytes else None,
        "scope": None,
        "teacher": teacher,
        "period": {"from": period_from, "to": period_to},
        "slots": [], "conflicts": [],
    }


def schedule_find_document(index_doc: dict | None, *, year: str, semester: int,
                           course: int, teacher: str,
                           book_bytes: bytes | None = None,
                           book_id: str | None = None,
                           url: str | None = None,
                           fetch=None, client=None,
                           period_from: str | None = None,
                           period_to: str | None = None,
                           even_week_start: str | None = None,
                           odd_week_start: str | None = None,
                           exceptions: dict | None = None) -> dict:
    """Личные слоты преподавателя и вычисленные даты → bsu.slots/1."""
    issues: list[dict] = []
    books = ((index_doc or {}).get("data") or {}).get("books") or []
    entry = None
    if index_doc is None and book_bytes is not None:
        url = None
    elif book_id:
        entry = next((b for b in books if b["id"] == book_id), None)
        if entry is None:
            issues.append(issue(
                "edition-not-found", expected=f"книга id={book_id}",
                actual=[b["id"] for b in books],
                next="id отсутствует в индексе"))
    elif url is not None:
        try:
            effective_url("schedule", url)
        except DisallowedUrlError:
            issues.append(issue("url-not-allowed"))
            url = None
    else:
        entry, sel = _select_edition(books, year, course, semester)
        issues.extend(sel)
    if book_bytes is None and entry is not None:
        url = DRIVE_DOWNLOAD.format(id=entry["id"])
    if book_bytes is None and url is not None and not issues:
        try:
            book_bytes = _fetch(url, fetch, client, "schedule-book", MAX_BOOK_BYTES)
        except Exception as exc:  # noqa: BLE001 - injectable transport
            issues.append(_fetch_issue(exc, "book"))

    data = slots_data(teacher, period_from, period_to, book_id=(entry or {}).get("id"), book_bytes=book_bytes)
    if book_bytes is None:
        return envelope("bsu.slots/1", status_of(issues), data, issues)

    parsed, parse_issues = parse_schedule_book(
        book_bytes, scope_req={"year": year, "course": course,
                               "semester": semester})
    issues.extend(parse_issues)
    data["scope"] = parsed["scope"]
    if parse_issues or parsed["scope"] is None:
        return envelope("bsu.slots/1", status_of(issues), data, issues)

    req = _teacher_request(teacher)
    if req is None:
        issues.append(issue(
            "teacher-format", expected="«Фамилия» или «Фамилия И.О.»",
            actual=teacher, next="исправить написание имени"))
        return envelope("bsu.slots/1", status_of(issues), data, issues)

    def _tok(text: str) -> dict | None:
        m = _TEACHER_RE.search(text)
        return {"surname": m.group(1),
                "initials": f"{m.group(2)}.{m.group(3)}."} if m else None

    matched_tokens: dict[str, dict] = {}
    for slot in parsed["slots"]:
        hits = [t for t in (_tok(x) for x in slot["teachers"])
                if t and _teacher_matches(req, t)]
        if hits:
            for h in hits:
                matched_tokens[f"{h['surname']} {h['initials']}"] = h
            slot["assignment"] = next(
                t for t in slot["teachers"] if _tok(t) in hits)

    if not matched_tokens:
        issues.append(issue(
            "teacher-not-found", expected=teacher,
            actual=parsed["teachers"],
            next="проверить написание или передать подтверждённое в --teacher"))
    elif len(matched_tokens) > 1:
        issues.append(issue(
            "teacher-ambiguous", expected="один преподаватель",
            actual=sorted(matched_tokens),
            next="уточнить инициалы в --teacher"))

    data["slots"] = [s for s in parsed["slots"] if s["assignment"]]
    for s in data["slots"]:
        s.pop("teachers", None)
        s.pop("row", None)

    # конфликты: один ключ день/время/фаза/группа — разные назначения
    by_key: dict[tuple, list[dict]] = {}
    for s in data["slots"]:
        key = (s["weekday"], s["localStart"], s["phase"],
               tuple((g["group"], g["subgroup"]) for g in s["groups"]))
        by_key.setdefault(key, []).append(s)
    for group in by_key.values():
        distinct = {(s["discipline"], s["kind"]) for s in group}
        if len(group) > 1 and len(distinct) > 1:
            data["conflicts"].append({
                "weekday": group[0]["weekday"],
                "localStart": group[0]["localStart"],
                "phase": group[0]["phase"],
                "groups": group[0]["groups"],
                "candidates": [
                    {"discipline": s["discipline"], "kind": s["kind"],
                     "cell": s["cell"]} for s in group],
            })

    def period_date(value, field):
        if value is None:
            return None
        if not _valid_date(value):
            issues.append(issue("period-invalid", field=field, expected="YYYY-MM-DD"))
            return None
        return date.fromisoformat(value)

    even = period_date(even_week_start, "even-week-start")
    odd = period_date(odd_week_start, "odd-week-start")
    if even and odd and (even.toordinal() - 1) // 7 % 2 == (odd.toordinal() - 1) // 7 % 2:
        issues.append(issue("period-invalid", field="week-start"))
    if not even and odd:
        even = odd + timedelta(days=7 if odd.toordinal() <= 7 else -7)
    if (period_from is None) != (period_to is None):
        issues.append(issue("period-incomplete", field="period"))
    elif period_from is not None:
        start = period_date(period_from, "from")
        end = period_date(period_to, "to")
        if start and end:
            if start > end:
                issues.append(issue("period-invalid", field="period"))
            elif (end - start).days > MAX_PERIOD_DAYS:
                issues.append(issue("period-too-large", field="period"))
            else:
                _expand(data["slots"], start, end, even, issues)
    if exceptions is not None and exceptions != {}:
        entries = exceptions.get("exceptions") if isinstance(exceptions, dict) else None
        if _apply_exceptions(data["slots"], entries, issues):
            _check_collisions(data["slots"], issues)

    return envelope("bsu.slots/1", status_of(issues), data, issues)
