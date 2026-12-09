"""PII-free local stateful HTTP/HTML/JSON mirror simulator for teacher-cabinet.bsu.by.

Reproduces all 5 modules of the BSU teacher cabinet using Python 3.12 stdlib only:
- Module 0: Auth, cookie session, SMS 2FA, session expiry / NotAuthorize
- Modules 1-3: Individual Plan (/Teacher/PersonalPlan) with StatusPlan write lock
- Module 4: Rating PTS (/RatingPTS/DataInput) with RateUchYear points & per-section lock
- Module 5: Lesson Cards / KAR (/Teacher/CardOne) with full-table overwrite semantics
"""

from __future__ import annotations

import argparse
import copy
import html
import http.cookies
import http.server
import json
import re
import secrets
import signal
import threading
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation
from types import TracebackType
from typing import Any, Self
from urllib.parse import urlsplit

_DATE_RE = re.compile(r"^\d{2}-\d{2}-\d{4}$")
_SMS_PATH_RE = re.compile(r"^/Sms/([0-9]{4})$")
_CHANGE_STATUS_RE = re.compile(r"^/Teacher/PersonalPlanChangeStatus/(-?\d+)$")
_PERSONAL_PLAN_PATH_RE = re.compile(r"^/Teacher/PersonalPlan(?:/([^/]+))?$")
_CARD_ONE_PATH_RE = re.compile(r"^/Teacher/CardOne(?:/([^/]+))?$")

_SEMESTER_INT_FIELDS = (
    "Curs",
    "FormEducation",
    "CountLine",
    "CountGroups",
    "CountGroupsSub",
    "CountStudent_lecture",
    "CountStudent_practical",
    "CountStudent_laboratory",
    "CountStudentAlien",
)

_SEMESTER_HOUR_FIELDS = (
    "Clock_lecture_a",
    "Clock_lecture_b",
    "Clock_practical_a",
    "Clock_practical_b",
    "Clock_laboratory_a",
    "Clock_laboratory_b",
    "Clock_ucr_a",
    "Clock_ucr_b",
    "Collocvium",
    "Help_now",
    "Help_personal",
    "Help_group",
    "Check_control",
    "Exam",
    "Credit",
)

_ALL_YEAR_INT_FIELDS = (
    "FormEducation",
    "Curs",
    "CountLine",
    "CountGroups",
    "CountGroupsSub",
    "CountStudent",
    "CountStudentAlien",
)

_VALID_RATES = {
    Decimal("0.25"): "0.25",
    Decimal("0.50"): "0.50",
    Decimal("0.75"): "0.75",
    Decimal("1.00"): "1.00",
}

_CARD_STATUS_LABELS: dict[int, str] = {
    0: "Лекции",
    1: "Лабораторные",
    2: "УСР",
    3: "Консультации",
    4: "Практические и семинарские",
    5: "Коллоквиумы",
    6: "Проверка работ",
    7: "Экзамены и зачёты",
    8: "Контрольная работа",
}

_RATING_SECTION_ORDER = (0, 1, 2, 4, 3)

_RATING_SECTION_TITLES: dict[int, str] = {
    0: "Раздел I. УиНМР",
    1: "Раздел II. НИР",
    2: "Раздел III. ИВР",
    4: "Раздел IV. ОПР",
    3: "Дополнительные критерии зав. кафедрой",
}


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _parse_decimal(value: Any, *, default: Decimal | None = None) -> Decimal:
    if value is None or value == "":
        if default is not None:
            return default
        raise ValueError("Empty numeric value")
    if isinstance(value, bool):
        return Decimal(1 if value else 0)
    raw = str(value).strip().replace(",", ".")
    try:
        dec = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid numeric value: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"Non-finite numeric value: {value!r}")
    return dec


def _parse_int(value: Any, *, default: int = 0) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return 1 if value else 0
    dec = _parse_decimal(value)
    return int(dec)


def _num_out(dec: Decimal) -> int | float:
    quantized = dec.quantize(Decimal("0.01"))
    if quantized == quantized.to_integral_value():
        return int(quantized)
    return float(quantized)


def _fmt_num(value: Any) -> str:
    dec = _parse_decimal(value, default=Decimal(0))
    num = _num_out(dec)
    if isinstance(num, int):
        return str(num)
    return f"{num:.2f}".rstrip("0").rstrip(".")


def _validate_dd_mm_yyyy(value: str) -> bool:
    if value == "":
        return True
    if not _DATE_RE.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%d-%m-%Y")
    except ValueError:
        return False
    return True


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = copy.deepcopy(val)
    return out


def _empty_semester_row(
    *,
    key: str,
    semestr: int,
    faculty: str,
    faculty_text: str,
    spec: str,
    spec_text: str,
    disp: str,
    disp_text: str,
    **overrides: Any,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "Key": key,
        "Semestr": semestr,
        "Faculty": faculty,
        "FacultyText": faculty_text,
        "Spec": spec,
        "SpecText": spec_text,
        "Disp": disp,
        "DispText": disp_text,
        "Curs": 1,
        "FormEducation": 0,
        "CountLine": 0,
        "CountGroups": 0,
        "CountGroupsSub": 0,
        "CountStudent_lecture": 0,
        "CountStudent_practical": 0,
        "CountStudent_laboratory": 0,
        "CountStudentAlien": 0,
        "Clock_lecture_a": 0,
        "Clock_lecture_b": 0,
        "Clock_practical_a": 0,
        "Clock_practical_b": 0,
        "Clock_laboratory_a": 0,
        "Clock_laboratory_b": 0,
        "Clock_ucr_a": 0,
        "Clock_ucr_b": 0,
        "Collocvium": 0,
        "Help_now": 0,
        "Help_personal": 0,
        "Help_group": 0,
        "Check_control": 0,
        "Exam": 0,
        "Credit": 0,
        "Description": "",
    }
    row.update(overrides)
    return row


def _empty_all_year_row(vl: str, label: str, value: float = 0) -> dict[str, Any]:
    return {
        "vl": vl,
        "Label": label,
        "Faculty": "101",
        "FacultyText": "Факультет прикладной математики (демо)",
        "Spec": "201",
        "SpecText": "Прикладная информатика (демо)",
        "FormEducation": 0,
        "Curs": 0,
        "CountLine": 0,
        "CountGroups": 0,
        "CountGroupsSub": 0,
        "CountStudent": 0,
        "CountStudentAlien": 0,
        "Value": value,
        "ValueResult": 0,
        "Description": "",
    }


def _normalize_card_item(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": str(item.get("title", "")),
        "group": str(item.get("group", "")),
        "groupCount": str(item.get("groupCount", "")),
        "dt": str(item.get("dt", "")),
        "time": str(item.get("time", "")),
        "hours": _num_out(_parse_decimal(item.get("hours", 0), default=Decimal(0))),
        "ready": bool(item.get("ready", False)),
        "dl": bool(item.get("dl", False)),
        "statusHelp": str(item.get("statusHelp", "")),
        "statusCheck": str(item.get("statusCheck", "")),
        "check": str(item.get("check", "")),
        "statusExamA": str(item.get("statusExamA", "")),
        "statusExamB": str(item.get("statusExamB", "")),
        "student": str(item.get("student", "")),
        "normTime": _num_out(_parse_decimal(item.get("normTime", 0), default=Decimal(0))),
        "note": str(item.get("note", "")),
    }


def default_initial_state() -> dict[str, Any]:
    """Return a clean, zero-PII synthetic canonical state for all 5 cabinet modules."""
    return {
        "id_emp": "9001",
        "id_emp_staff": "9101",
        "teacher_name": "Демо Преподаватель И.О.",
        "department": "Кафедра прикладной информатики (демо)",
        "staff_options": [
            {
                "id": "9101",
                "label": "Доцент, Кафедра прикладной информатики (демо, 0.5 ст.)",
            }
        ],
        "faculties": {
            "101": {
                "name": "Факультет прикладной математики (демо)",
                "specs": [
                    {"id": "201", "name": "Прикладная информатика (демо)"},
                    {"id": "202", "name": "Информационные системы (демо)"},
                ],
                "disps": [
                    {"id": "301", "name": "Алгоритмы и структуры данных (демо)"},
                    {"id": "302", "name": "Математическое моделирование (демо)"},
                    {"id": "303", "name": "Базы данных (демо)"},
                ],
            },
            "102": {
                "name": "Факультет вычислительных систем (демо)",
                "specs": [
                    {"id": "203", "name": "Компьютерная инженерия (демо)"},
                ],
                "disps": [
                    {"id": "304", "name": "Системное программирование (демо)"},
                ],
            },
        },
        "plan": {
            "status_plan": 0,
            "next_seq": 100,
            "tbl_0": [
                _empty_semester_row(
                    key="plan-fall-1",
                    semestr=0,
                    faculty="101",
                    faculty_text="Факультет прикладной математики (демо)",
                    spec="201",
                    spec_text="Прикладная информатика (демо)",
                    disp="301",
                    disp_text="Алгоритмы и структуры данных (демо)",
                    Curs=2,
                    FormEducation=0,
                    CountLine=1,
                    CountGroups=2,
                    CountGroupsSub=0,
                    CountStudent_lecture=50,
                    CountStudent_practical=0,
                    CountStudent_laboratory=50,
                    CountStudentAlien=0,
                    Clock_lecture_a=34,
                    Clock_laboratory_a=34,
                    Clock_ucr_a=4,
                    Help_now=2,
                    Help_group=2,
                    Exam=10,
                )
            ],
            "tbl_10": [
                _empty_semester_row(
                    key="plan-spring-1",
                    semestr=1,
                    faculty="101",
                    faculty_text="Факультет прикладной математики (демо)",
                    spec="202",
                    spec_text="Информационные системы (демо)",
                    disp="302",
                    disp_text="Математическое моделирование (демо)",
                    Curs=3,
                    FormEducation=0,
                    CountLine=1,
                    CountGroups=1,
                    CountGroupsSub=2,
                    CountStudent_lecture=30,
                    CountStudent_practical=30,
                    CountStudent_laboratory=0,
                    CountStudentAlien=0,
                    Clock_lecture_a=28,
                    Clock_practical_a=28,
                    Help_now=2,
                    Credit=8,
                )
            ],
            "tbl_20": [
                _empty_all_year_row("r-ucheba", "Руководство учебной практикой", 0),
                _empty_all_year_row("r=proisvodstvo", "Руководство производственной практикой", 0),
                _empty_all_year_row("r-kursov", "Руководство курсовыми работами, проектами", 12),
                _empty_all_year_row("r-diplom", "Руководство дипломными работами", 0),
                _empty_all_year_row("r-magistr", "Руководство магистрантами", 0),
                _empty_all_year_row("r-aspirant", "Руководство аспирантами", 0),
                _empty_all_year_row("resenzii", "Рецензирование квалификационных работ", 0),
                _empty_all_year_row("gek", "Итоговая аттестация (ГЭК)", 0),
                _empty_all_year_row("vartios", "Иные виды учебной работы", 0),
            ],
            "tbl_2": [
                {
                    "Key": "m-1",
                    "Text": "Подготовка учебного пособия (демо)",
                    "DtStart": "01-10-2026",
                    "DtEnd": "20-12-2026",
                }
            ],
            "tbl_3": [
                {
                    "Key": "n-1",
                    "Text": "Научно-исследовательская тема (демо)",
                    "DtStart": "01-09-2026",
                    "DtEnd": "30-06-2027",
                }
            ],
            "tbl_4": [
                {
                    "Key": "c-1",
                    "Text": "Участие в методической комиссии (демо)",
                    "DtStart": "",
                    "DtEnd": "",
                }
            ],
            "tbl_5": [
                {
                    "Key": "i-1",
                    "Text": "Кураторская работа со студентами (демо)",
                    "DtStart": "",
                    "DtEnd": "",
                }
            ],
        },
        "rating": {
            "rate_uch_year": "0.50",
            "section_status": {"0": 0, "1": 0, "2": 0, "4": 0, "3": 0},
            "b3_status_attempts": [],
            "sections": {
                "0": [
                    {
                        "code": "1.1",
                        "key": "1.1.1",
                        "title": "Чтение лекций",
                        "unit": "Кол-во часов",
                        "price": 1,
                        "rate_adjusted": True,
                        "special": "",
                        "value": 0,
                        "anno": "",
                    },
                    {
                        "code": "1.2",
                        "key": "1.1.2",
                        "title": "Проведение практических и семинарских занятий",
                        "unit": "Кол-во часов",
                        "price": 1,
                        "rate_adjusted": True,
                        "special": "",
                        "value": 0,
                        "anno": "",
                    },
                    {
                        "code": "1.3",
                        "key": "1.1.3",
                        "title": "Проведение лабораторных занятий",
                        "unit": "Кол-во часов",
                        "price": 1,
                        "rate_adjusted": True,
                        "special": "",
                        "value": 0,
                        "anno": "",
                    },
                    {
                        "code": "4.2",
                        "key": "1.4.2",
                        "title": "Разработка типовых учебных программ",
                        "unit": "Кол-во программ",
                        "price": 25,
                        "rate_adjusted": False,
                        "special": "",
                        "value": 0,
                        "anno": "",
                    },
                    {
                        "code": "4.3",
                        "key": "1.4.3",
                        "title": "Разработка учебных программ учреждений высшего образования",
                        "unit": "Кол-во программ",
                        "price": 20,
                        "rate_adjusted": False,
                        "special": "",
                        "value": 0,
                        "anno": "",
                    },
                ],
                "1": [
                    {
                        "code": "1.1",
                        "key": "2.1.1",
                        "title": "Статьи в рецензируемых научных журналах",
                        "unit": "Кол-во публикаций",
                        "price": 15,
                        "rate_adjusted": False,
                        "special": "",
                        "value": 1,
                        "anno": "Demo Journal 2026",
                    },
                    {
                        "code": "2.1",
                        "key": "2.2.1",
                        "title": "Доклады на научных конференциях",
                        "unit": "Кол-во докладов",
                        "price": 5,
                        "rate_adjusted": False,
                        "special": "",
                        "value": 0,
                        "anno": "",
                    },
                ],
                "2": [
                    {
                        "code": "1.1",
                        "key": "3.1.1",
                        "title": "Кураторство академической группы",
                        "unit": "Да/Нет",
                        "price": 10,
                        "rate_adjusted": False,
                        "special": "bool",
                        "value": 0,
                        "anno": "",
                    },
                    {
                        "code": "2.1",
                        "key": "3.2.1",
                        "title": "Проведение воспитательных мероприятий",
                        "unit": "Кол-во мероприятий",
                        "price": 3,
                        "rate_adjusted": False,
                        "special": "",
                        "value": 1,
                        "anno": "Демо-мероприятие",
                    },
                ],
                "4": [
                    {
                        "code": "1.1",
                        "key": "4.1.1",
                        "title": "Участие в профориентационной работе",
                        "unit": "Кол-во мероприятий",
                        "price": 5,
                        "rate_adjusted": False,
                        "special": "",
                        "value": 0,
                        "anno": "",
                    },
                    {
                        "code": "15",
                        "key": "4.15.1",
                        "title": "Работа в качестве организатора / педагогического работника на ЦТ / ЦЭ",
                        "unit": "Кол-во мероприятий",
                        "price": 5,
                        "rate_adjusted": False,
                        "special": "",
                        "value": 0,
                        "anno": "",
                    },
                ],
                "3": [
                    {
                        "code": "1.1",
                        "key": "5.1.1",
                        "title": "Дополнительные баллы заведующего кафедрой",
                        "unit": "Баллы",
                        "price": 1,
                        "rate_adjusted": False,
                        "special": "",
                        "value": 0,
                        "anno": "",
                    }
                ],
            },
        },
        "card_one": {
            "remarks": {
                "plan-fall-1": "Демо примечание к осенней дисциплине",
                "plan-spring-1": "",
            },
            "tables": {
                "0": {
                    "plan-fall-1": [
                        _normalize_card_item(
                            {
                                "title": "Лекция 1. Асимптотическая сложность (демо)",
                                "dt": "01-09-2026",
                                "time": "08:15-09:40",
                                "hours": 2,
                                "ready": True,
                                "dl": False,
                                "note": "",
                            }
                        ),
                        _normalize_card_item(
                            {
                                "title": "Лекция 2. Структуры данных (демо)",
                                "dt": "08-09-2026",
                                "time": "08:15-09:40",
                                "hours": 2,
                                "ready": False,
                                "dl": False,
                                "note": "",
                            }
                        ),
                    ],
                    "plan-spring-1": [
                        _normalize_card_item(
                            {
                                "title": "Лекция 1. Основы моделирования (демо)",
                                "dt": "09-02-2027",
                                "time": "10:15-11:40",
                                "hours": 2,
                                "ready": False,
                                "dl": False,
                                "note": "",
                            }
                        )
                    ],
                },
                "1": {
                    "plan-fall-1": [
                        _normalize_card_item(
                            {
                                "title": "Лаб. работа 1. Сортировки (демо)",
                                "group": "1",
                                "dt": "03-09-2026",
                                "time": "10:15-11:40",
                                "hours": 2,
                                "ready": True,
                                "dl": False,
                                "note": "подгр. а",
                            }
                        )
                    ]
                },
                "2": {},
                "3": {},
                "4": {},
                "5": {},
                "6": {},
                "7": {},
                "8": {},
            },
        },
    }


class BsuSimulatorServer:
    """Thread-safe local HTTP mirror simulator of teacher-cabinet.bsu.by."""

    def __init__(
        self,
        initial_state: dict[str, Any] | None = None,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        otp_code: str = "4242",
        credentials: tuple[str, str] = ("demo_teacher", "demo_pass"),
    ) -> None:
        self._lock = threading.RLock()
        base = default_initial_state()
        self._state: dict[str, Any] = _deep_merge(base, initial_state) if initial_state else base
        self._otp_code = str(otp_code)
        self._credentials = (str(credentials[0]), str(credentials[1]))
        self._sessions: dict[str, str] = {}
        self._request_log: list[dict[str, Any]] = []

        self._host = host
        self._thread: threading.Thread | None = None
        self._closed = False

        sim = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                sim._handle_request(self, "GET")

            def do_POST(self) -> None:
                sim._handle_request(self, "POST")

        self._httpd = http.server.ThreadingHTTPServer((host, port), _Handler)
        self._httpd.daemon_threads = True

    @property
    def host(self) -> str:
        return str(self._httpd.server_address[0])

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> BsuSimulatorServer:
        with self._lock:
            if self._closed:
                raise RuntimeError("Cannot start a closed BsuSimulatorServer")
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._httpd.serve_forever,
                    kwargs={"poll_interval": 0.05},
                    daemon=True,
                )
                self._thread.start()
        return self

    def stop(self) -> None:
        thread: threading.Thread | None = None
        with self._lock:
            if self._closed:
                return
            self._closed = True
            thread = self._thread
        if thread is not None:
            self._httpd.shutdown()
            thread.join(timeout=5)
        self._httpd.server_close()

    def close(self) -> None:
        self.stop()

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.stop()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._state)

    def request_log(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._request_log)

    def expire_sessions(self) -> None:
        with self._lock:
            self._sessions.clear()

    # ------------------------------------------------------------------
    # HTTP dispatch
    # ------------------------------------------------------------------

    def _extract_session_id(self, handler: http.server.BaseHTTPRequestHandler) -> str | None:
        cookie_hdr = handler.headers.get("Cookie", "")
        if not cookie_hdr:
            return None
        parsed = http.cookies.SimpleCookie()
        try:
            parsed.load(cookie_hdr)
        except http.cookies.CookieError:
            return None
        morsel = parsed.get("ASP.NET_SessionId")
        return morsel.value if morsel is not None and morsel.value else None

    def _send_response(
        self,
        handler: http.server.BaseHTTPRequestHandler,
        status: int,
        body: bytes,
        *,
        content_type: str = "text/html; charset=utf-8",
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        handler.send_response(status)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Connection", "close")
        for hdr_name, hdr_val in extra_headers or []:
            handler.send_header(hdr_name, hdr_val)
        handler.end_headers()
        if body:
            handler.wfile.write(body)

    def _handle_request(self, handler: http.server.BaseHTTPRequestHandler, method: str) -> None:
        parsed_url = urlsplit(handler.path)
        path = parsed_url.path or "/"
        query = parsed_url.query

        raw_body = b""
        if method == "POST":
            raw_len = handler.headers.get("Content-Length", "0") or "0"
            try:
                length = int(raw_len)
            except ValueError:
                length = -1
            if length < 0:
                err_body = json.dumps({"Status": "ERR", "Title": "Invalid Content-Length"}).encode("utf-8")
                self._send_response(handler, 400, err_body, content_type="application/json; charset=utf-8")
                return
            if length > 0:
                raw_body = handler.rfile.read(length)

        request_text = raw_body.decode("utf-8", errors="replace")
        request_json: Any = None
        json_invalid = False
        if method == "POST" and request_text.strip():
            try:
                request_json = json.loads(request_text)
            except json.JSONDecodeError:
                json_invalid = True

        with self._lock:
            sid = self._extract_session_id(handler)
            authed = bool(sid and self._sessions.get(sid) == "authenticated")

            status = 200
            content_type = "text/html; charset=utf-8"
            extra_headers: list[tuple[str, str]] = []
            response_json: Any = None
            body_bytes = b""

            if method == "GET":
                status, content_type, body_bytes, extra_headers = self._dispatch_get(path, sid, authed)
            else:
                if json_invalid:
                    status = 400
                    content_type = "application/json; charset=utf-8"
                    response_json = {"Status": "ERR", "Title": "Invalid JSON"}
                    body_bytes = json.dumps(response_json, ensure_ascii=False).encode("utf-8")
                else:
                    status, response_json, extra_headers = self._dispatch_post(path, sid, authed, request_json)
                    content_type = "application/json; charset=utf-8"
                    body_bytes = json.dumps(response_json, ensure_ascii=False).encode("utf-8")

            self._request_log.append(
                {
                    "method": method,
                    "path": path,
                    "query": query,
                    "status": status,
                    "request_json": copy.deepcopy(request_json),
                    "request_body": request_text,
                    "response_json": copy.deepcopy(response_json),
                    "session_id": sid,
                    "authenticated": authed,
                    "ts": time.time(),
                }
            )

        self._send_response(handler, status, body_bytes, content_type=content_type, extra_headers=extra_headers)

    def _mint_session(self, existing_sid: str | None) -> tuple[str, list[tuple[str, str]]]:
        if existing_sid and existing_sid in self._sessions:
            return existing_sid, []
        new_sid = secrets.token_hex(16)
        self._sessions[new_sid] = "anonymous"
        return new_sid, [("Set-Cookie", f"ASP.NET_SessionId={new_sid}; Path=/; HttpOnly")]

    # ------------------------------------------------------------------
    # GET routes
    # ------------------------------------------------------------------

    def _dispatch_get(
        self,
        path: str,
        sid: str | None,
        authed: bool,
    ) -> tuple[int, str, bytes, list[tuple[str, str]]]:
        clean = path.rstrip("/") or "/"
        if clean == "/Login":
            _, headers = self._mint_session(sid)
            return 200, "text/html; charset=utf-8", self._render_login_html().encode("utf-8"), headers

        if not authed:
            return 302, "text/html; charset=utf-8", b"", [("Location", "/Login")]

        if clean in ("/", "/PersonalCabinet"):
            return 200, "text/html; charset=utf-8", self._render_cabinet_html().encode("utf-8"), []

        plan_match = _PERSONAL_PLAN_PATH_RE.fullmatch(clean)
        if plan_match:
            staff_id = plan_match.group(1) or self._state["id_emp_staff"]
            return 200, "text/html; charset=utf-8", self._render_personal_plan_html(staff_id).encode("utf-8"), []

        if clean == "/RatingPTS/DataInput":
            return 200, "text/html; charset=utf-8", self._render_rating_html().encode("utf-8"), []

        card_match = _CARD_ONE_PATH_RE.fullmatch(clean)
        if card_match:
            staff_id = card_match.group(1) or self._state["id_emp_staff"]
            return 200, "text/html; charset=utf-8", self._render_card_one_html(staff_id).encode("utf-8"), []

        return 404, "text/html; charset=utf-8", b"<html><body>Not Found</body></html>", []

    # ------------------------------------------------------------------
    # POST routes
    # ------------------------------------------------------------------

    def _dispatch_post(
        self,
        path: str,
        sid: str | None,
        authed: bool,
        payload: Any,
    ) -> tuple[int, Any, list[tuple[str, str]]]:
        clean = path.rstrip("/") or "/"
        data = payload if isinstance(payload, dict) else {}

        # Module 0: Auth endpoints
        if clean == "/Login":
            session_id, headers = self._mint_session(sid)
            username = str(data.get("UserName", ""))
            password = str(data.get("Password", ""))
            if (username, password) != self._credentials:
                return 200, {"Status": "ERR", "Title": "Неверный логин или пароль"}, headers
            self._sessions[session_id] = "sms_pending"
            return 200, {"Status": "SMS", "Title": "00"}, headers

        sms_match = _SMS_PATH_RE.fullmatch(clean)
        if sms_match:
            if not sid or sid not in self._sessions:
                return 200, "NotAuthorize", []
            state = self._sessions[sid]
            if state not in ("sms_pending", "authenticated"):
                return 200, {"Status": "ERR", "Title": "SMS session not initiated"}, []
            if sms_match.group(1) != self._otp_code:
                return 200, {"Status": "ERR", "Title": "Неверный код SMS"}, []
            self._sessions[sid] = "authenticated"
            return 200, {"Status": "OK", "Title": "OK"}, []

        if not authed:
            return 200, "NotAuthorize", []

        if clean == "/SessionReLoad":
            return 200, {"Status": "OK"}, []

        # Modules 1-3: Individual Plan
        if clean == "/Teacher/PersonalPlanTable4/0":
            return 200, {"Status": "OK", "Title": self._render_plan_totals_table()}, []

        if clean == "/Teacher/PersonalPlanSelectFaculty":
            return 200, self._handle_select_faculty(data), []

        if clean == "/Teacher/PersonalPlanExcel/0":
            return 200, {"Status": "OK", "Title": "personal_plan_demo.xlsx"}, []

        if clean == "/Teacher/PersonalPlanMainAdd":
            return 200, self._handle_plan_main_add(data), []

        if clean == "/Teacher/PersonalPlanMainSave":
            return 200, self._handle_plan_main_save(data), []

        if clean == "/Teacher/PersonalPlanMainSaveAll_Plan":
            return 200, self._handle_plan_save_all_plan(data), []

        if clean == "/Teacher/PersonalPlanMainSaveAll":
            return 200, self._handle_plan_save_all(data), []

        if clean == "/Teacher/PersonalPlanSaveTable":
            return 200, self._handle_plan_save_table(data), []

        status_match = _CHANGE_STATUS_RE.fullmatch(clean)
        if status_match:
            return 200, self._handle_plan_change_status(int(status_match.group(1))), []

        # Module 4: Rating PTS
        if clean == "/RatingPTS/DataInputSave":
            return 200, self._handle_rating_save(data), []

        if clean == "/RatingPTS/DataInputStatus":
            return 200, self._handle_rating_status(data), []

        if clean == "/RatingPTS/DataInputSaveRate":
            return 200, self._handle_rating_save_rate(data), []

        if clean == "/RatingPTS/DataInputExcel/0":
            return 200, {"Status": "OK", "Title": "rating_pts_demo.xlsx"}, []

        # Module 5: CardOne / KAR
        if clean == "/Teacher/CardOneSave":
            return 200, self._handle_card_one_save(data), []

        if clean == "/Teacher/CardOneSaveRemark":
            return 200, self._handle_card_one_save_remark(data), []

        if clean == "/Teacher/CardOnePdf":
            return 200, self._handle_card_one_pdf(data), []

        return 404, {"Status": "ERR", "Title": f"Unknown endpoint: {clean}"}, []

    # ------------------------------------------------------------------
    # Modules 1-3 handlers (PersonalPlan)
    # ------------------------------------------------------------------

    def _plan_locked_error(self) -> dict[str, Any] | None:
        if int(self._state["plan"]["status_plan"]) not in (0, 3):
            return {"Status": "ERR", "Title": "Plan locked"}
        return None

    def _next_plan_key(self, prefix: str) -> str:
        plan = self._state["plan"]
        plan["next_seq"] = int(plan.get("next_seq", 100)) + 1
        return f"{prefix}-{plan['next_seq']}"

    def _handle_select_faculty(self, data: dict[str, Any]) -> dict[str, Any]:
        fac_id = str(data.get("Faculty", ""))
        fac = self._state["faculties"].get(fac_id)
        if not fac:
            return {"Status": "OK", "Title": "", "obj": ""}
        specs_html = "".join(
            f'<option value="{_esc(s["id"])}">{_esc(s["name"])}</option>' for s in fac["specs"]
        )
        disps_html = "".join(
            f'<option value="{_esc(d["id"])}">{_esc(d["name"])}</option>' for d in fac["disps"]
        )
        return {"Status": "OK", "Title": specs_html, "obj": disps_html}

    def _handle_plan_main_add(self, data: dict[str, Any]) -> dict[str, Any]:
        if err := self._plan_locked_error():
            return err
        try:
            semestr = _parse_int(data.get("Semestr", 0))
        except ValueError:
            return {"Status": "ERR", "Title": "Invalid Semestr"}
        if semestr not in (0, 1):
            return {"Status": "ERR", "Title": "Semestr must be 0 or 1"}

        key = self._next_plan_key("plan-fall" if semestr == 0 else "plan-spring")
        row = _empty_semester_row(
            key=key,
            semestr=semestr,
            faculty=str(data.get("Faculty", "")),
            faculty_text=str(data.get("FacultyText", "")),
            spec=str(data.get("Spec", "")),
            spec_text=str(data.get("SpecText", "")),
            disp=str(data.get("Disp", "")),
            disp_text=str(data.get("DispText", "")),
        )
        target_tbl = "tbl_0" if semestr == 0 else "tbl_10"
        self._state["plan"][target_tbl].append(row)
        return {
            "Status": "OK",
            "obj": {
                "Key": key,
                "Faculty": row["Faculty"],
                "Disp": row["Disp"],
                "Spec": row["Spec"],
                "Semestr": semestr,
                "FacultyText": row["FacultyText"],
                "DispText": row["DispText"],
                "SpecText": row["SpecText"],
            },
        }

    def _find_semester_row(self, key: str) -> dict[str, Any] | None:
        for tbl_name in ("tbl_0", "tbl_10"):
            for row in self._state["plan"][tbl_name]:
                if row["Key"] == key:
                    return row
        return None

    def _handle_plan_main_save(self, data: dict[str, Any]) -> dict[str, Any]:
        if err := self._plan_locked_error():
            return err
        key = str(data.get("Key", ""))
        row = self._find_semester_row(key)
        if row is None:
            return {"Status": "ERR", "Title": "Row not found"}

        updates: dict[str, Any] = {}
        try:
            for field in _SEMESTER_INT_FIELDS:
                if field in data:
                    updates[field] = _parse_int(data[field], default=0)
            for field in _SEMESTER_HOUR_FIELDS:
                if field in data:
                    updates[field] = _num_out(_parse_decimal(data[field], default=Decimal(0)))
        except ValueError as exc:
            return {"Status": "ERR", "Title": str(exc)}

        if "Description" in data:
            updates["Description"] = str(data["Description"] or "")

        row.update(updates)
        return {"Status": "OK", "obj": copy.deepcopy(row)}

    def _find_all_year_row(self, vl_key: str) -> dict[str, Any] | None:
        for row in self._state["plan"]["tbl_20"]:
            if row["vl"] == vl_key:
                return row
        return None

    def _handle_plan_save_all_plan(self, data: dict[str, Any]) -> dict[str, Any]:
        if err := self._plan_locked_error():
            return err
        vl_key = str(data.get("Key", ""))
        row = self._find_all_year_row(vl_key)
        if row is None:
            return {"Status": "ERR", "Title": "All-year row not found"}
        try:
            val = _num_out(_parse_decimal(data.get("Value", 0), default=Decimal(0)))
        except ValueError as exc:
            return {"Status": "ERR", "Title": str(exc)}
        row["Value"] = val
        return {"Status": "OK", "obj": {"Key": vl_key, "Value": val}}

    def _handle_plan_save_all(self, data: dict[str, Any]) -> dict[str, Any]:
        if err := self._plan_locked_error():
            return err
        vl_key = str(data.get("Key", ""))
        row = self._find_all_year_row(vl_key)
        if row is None:
            return {"Status": "ERR", "Title": "All-year row not found"}

        updates: dict[str, Any] = {}
        for text_field in ("Faculty", "FacultyText", "Spec", "SpecText", "Description"):
            if text_field in data:
                updates[text_field] = str(data[text_field] or "")
        try:
            for int_field in _ALL_YEAR_INT_FIELDS:
                if int_field in data:
                    updates[int_field] = _parse_int(data[int_field], default=0)
            for dec_field in ("Value", "ValueResult"):
                if dec_field in data:
                    updates[dec_field] = _num_out(_parse_decimal(data[dec_field], default=Decimal(0)))
        except ValueError as exc:
            return {"Status": "ERR", "Title": str(exc)}

        row.update(updates)
        return {"Status": "OK", "obj": copy.deepcopy(row)}

    def _handle_plan_save_table(self, data: dict[str, Any]) -> dict[str, Any]:
        if err := self._plan_locked_error():
            return err
        try:
            table_num = _parse_int(data.get("Table"))
        except ValueError:
            return {"Status": "ERR", "Title": "Invalid Table"}
        if table_num not in (2, 3, 4, 5):
            return {"Status": "ERR", "Title": "Table must be in {2, 3, 4, 5}"}

        oper = str(data.get("Oper", "")).strip()
        if oper not in ("add", "edit", "del"):
            return {"Status": "ERR", "Title": "Oper must be add, edit, or del"}

        raw_dt_start = data.get("DtStart")
        raw_dt_end = data.get("DtEnd")
        dt_start = "" if raw_dt_start is None else str(raw_dt_start).strip()
        dt_end = "" if raw_dt_end is None else str(raw_dt_end).strip()
        if not _validate_dd_mm_yyyy(dt_start) or not _validate_dd_mm_yyyy(dt_end):
            return {"Status": "ERR", "Title": "Invalid date format; expected dd-mm-yyyy"}

        rows: list[dict[str, Any]] = self._state["plan"][f"tbl_{table_num}"]
        key = str(data.get("Key", "")).strip()

        if oper == "del":
            for idx, item in enumerate(rows):
                if item["Key"] == key:
                    rows.pop(idx)
                    return {"Status": "OK", "obj": {"Key": key}}
            return {"Status": "ERR", "Title": "Row not found"}

        text = str(data.get("Text", "")).strip()
        if not text:
            return {"Status": "ERR", "Title": "Text is required"}

        if oper == "add":
            new_row = {
                "Key": self._next_plan_key(f"t{table_num}"),
                "Text": text,
                "DtStart": dt_start,
                "DtEnd": dt_end,
            }
            rows.append(new_row)
            return {"Status": "OK", "obj": copy.deepcopy(new_row)}

        for item in rows:
            if item["Key"] == key:
                item["Text"] = text
                item["DtStart"] = dt_start
                item["DtEnd"] = dt_end
                return {"Status": "OK", "obj": copy.deepcopy(item)}
        return {"Status": "ERR", "Title": "Row not found"}

    def _handle_plan_change_status(self, target_status: int) -> dict[str, Any]:
        if err := self._plan_locked_error():
            return err
        if target_status not in range(7):
            return {"Status": "ERR", "Title": "Invalid StatusPlan value"}
        self._state["plan"]["status_plan"] = target_status
        return {"Status": "OK", "StatusPlan": target_status}

    # ------------------------------------------------------------------
    # Module 4 handlers (RatingPTS)
    # ------------------------------------------------------------------

    def _compute_rating_item_points(self, item: dict[str, Any]) -> Decimal:
        val = _parse_decimal(item.get("value", 0), default=Decimal(0))
        price = _parse_decimal(item.get("price", 0), default=Decimal(0))
        if item.get("rate_adjusted"):
            rate = _parse_decimal(self._state["rating"]["rate_uch_year"], default=Decimal(1))
            return val * price * rate
        return val * price

    def _compute_rating_section_total(self, section: int) -> Decimal:
        items = self._state["rating"]["sections"].get(str(section), [])
        total = Decimal(0)
        for item in items:
            total += self._compute_rating_item_points(item)
        return total

    def _find_rating_item(self, key: str) -> tuple[int, dict[str, Any]] | None:
        for sec in _RATING_SECTION_ORDER:
            for item in self._state["rating"]["sections"].get(str(sec), []):
                if item["key"] == key:
                    return sec, item
        return None

    def _handle_rating_save(self, data: dict[str, Any]) -> dict[str, Any]:
        key = str(data.get("Key", "")).strip()
        found = self._find_rating_item(key)
        if found is None:
            return {"Status": "ERR", "Title": f"Unknown criterion key: {key}"}
        section, item = found

        if int(self._state["rating"]["section_status"].get(str(section), 0)) != 0:
            return {"Status": "ERR", "Title": f"Section {section} locked"}

        raw_val = data.get("Value", 0)
        try:
            if item.get("special") == "bool":
                val_dec = Decimal(1) if _parse_int(raw_val) else Decimal(0)
            else:
                val_dec = _parse_decimal(raw_val)
                if val_dec < 0:
                    return {"Status": "ERR", "Title": "Value must be non-negative"}
        except ValueError as exc:
            return {"Status": "ERR", "Title": str(exc)}

        item["value"] = _num_out(val_dec)
        if "Anno" in data:
            item["anno"] = str(data["Anno"] or "")

        itogo = self._compute_rating_item_points(item)
        table_value = self._compute_rating_section_total(section)
        return {
            "Status": "OK",
            "obj": {
                "value": item["value"],
                "itogo": _num_out(itogo),
                "table": section,
                "table_value": _num_out(table_value),
            },
        }

    def _handle_rating_status(self, data: dict[str, Any]) -> dict[str, Any]:
        table_str = str(data.get("table", "")).strip()
        if table_str not in ("0", "1", "2", "4", "3"):
            return {"Status": "ERR", "Title": f"Invalid rating section: {table_str}"}

        try:
            new_status = _parse_int(data.get("status", 1), default=1)
        except ValueError:
            return {"Status": "ERR", "Title": "Invalid status"}

        if table_str == "3":
            self._state["rating"]["b3_status_attempts"].append(
                {
                    "table": "3",
                    "status": str(new_status),
                    "user": str(data.get("user", "")),
                    "remark": str(data.get("remark", "")),
                    "ts": time.time(),
                }
            )

        current_status = int(self._state["rating"]["section_status"].get(table_str, 0))
        if current_status != 0:
            return {"Status": "ERR", "Title": f"Section {table_str} already locked"}

        self._state["rating"]["section_status"][table_str] = new_status
        fragments = [self._render_rating_event_inner(sec) for sec in range(5)]
        return {"Status": "OK", "obj": fragments}

    def _handle_rating_save_rate(self, data: dict[str, Any]) -> dict[str, Any]:
        if int(self._state["rating"]["section_status"].get("0", 0)) != 0:
            return {"Status": "ERR", "Title": "Section 0 locked"}
        try:
            dec = _parse_decimal(data.get("Key", ""))
        except ValueError:
            return {"Status": "ERR", "Title": "Invalid RateUchYear value"}
        norm = _VALID_RATES.get(dec.quantize(Decimal("0.01")))
        if norm is None:
            return {"Status": "ERR", "Title": "RateUchYear must be one of 0.25, 0.50, 0.75, 1.00"}
        self._state["rating"]["rate_uch_year"] = norm
        sec0_total = self._compute_rating_section_total(0)
        return {"Status": "OK", "obj": {"rate": norm, "table_value": _num_out(sec0_total)}}

    # ------------------------------------------------------------------
    # Module 5 handlers (CardOne)
    # ------------------------------------------------------------------

    def _handle_card_one_save(self, data: dict[str, Any]) -> dict[str, Any]:
        key = str(data.get("Key", "")).strip()
        if not key:
            return {"Status": "ERR", "Title": "Key is required"}
        raw_status = data.get("Status")
        if raw_status is None or raw_status == "":
            return {"Status": "ERR", "Title": "Invalid Status"}
        try:
            status = _parse_int(raw_status)
        except ValueError:
            return {"Status": "ERR", "Title": "Invalid Status"}
        if status not in range(9):
            return {"Status": "ERR", "Title": "Status must be in 0..8"}
        items = data.get("Items")
        if not isinstance(items, list):
            return {"Status": "ERR", "Title": "Items must be a list"}

        normalized: list[dict[str, Any]] = []
        for entry in items:
            if not isinstance(entry, dict):
                return {"Status": "ERR", "Title": "Each item must be an object"}
            try:
                normalized.append(_normalize_card_item(entry))
            except ValueError as exc:
                return {"Status": "ERR", "Title": str(exc)}

        # Exact full-table overwrite for (Key, Status): omitted rows for this pair are removed.
        status_tables = self._state["card_one"]["tables"].setdefault(str(status), {})
        status_tables[key] = normalized
        return {"Status": "OK", "obj": {"Key": key, "Status": status, "Count": len(normalized)}}

    def _handle_card_one_save_remark(self, data: dict[str, Any]) -> dict[str, Any]:
        key = str(data.get("Key", "")).strip()
        if not key:
            return {"Status": "ERR", "Title": "Key is required"}
        remark = str(data.get("Remark", "") or "")
        self._state["card_one"]["remarks"][key] = remark
        return {"Status": "OK", "obj": {"Key": key, "Remark": remark}}

    def _handle_card_one_pdf(self, data: dict[str, Any]) -> dict[str, Any]:
        key = str(data.get("Key", "") or "")
        try:
            status = _parse_int(data.get("Status", 0), default=0)
        except ValueError:
            status = 0
        rows = self._state["card_one"]["tables"].get(str(status), {}).get(key, [])
        return {
            "Status": "OK",
            "Title": f"card_{key or 'all'}_{status}.pdf",
            "obj": {"Key": key, "Status": status, "rows": len(rows)},
        }

    # ------------------------------------------------------------------
    # HTML rendering (compatible with bsu-dump html)
    # ------------------------------------------------------------------

    def _render_staff_select(self, selected_staff: str) -> str:
        opts = []
        for item in self._state["staff_options"]:
            sel = " selected" if item["id"] == selected_staff else ""
            opts.append(f'<option value="{_esc(item["id"])}"{sel}>{_esc(item["label"])}</option>')
        return f'<select id="IdEmpStaff">{"".join(opts)}</select>'

    def _render_login_html(self) -> str:
        digits = "".join(f'<div vl="{d}">{d}</div>' for d in range(10))
        return (
            "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
            "<title>Вход в личный кабинет</title></head><body>"
            "<form class=\"login-form\">"
            "<input class=\"user-name\" type=\"text\" name=\"UserName\" />"
            "<input class=\"user-pwd\" type=\"password\" name=\"Password\" />"
            "<button type=\"button\">Вход</button>"
            f"<div class=\"sms-block\">{digits}</div>"
            "</form></body></html>"
        )

    def _render_cabinet_html(self) -> str:
        return (
            "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
            "<title>Личный кабинет</title></head><body>"
            f"<div class=\"CurrentRole\">{_esc(self._state['teacher_name'])}</div>"
            "<nav>"
            "<a href=\"/Teacher/PersonalPlan\">Индивидуальный план</a>"
            "<a href=\"/RatingPTS/DataInput\">Рейтинг ППС</a>"
            "<a href=\"/Teacher/CardOne\">Карточка занятий</a>"
            "</nav></body></html>"
        )

    def _semester_row_total(self, row: dict[str, Any]) -> Decimal:
        total = Decimal(0)
        for field in _SEMESTER_HOUR_FIELDS:
            total += _parse_decimal(row.get(field, 0), default=Decimal(0))
        return total

    def _plan_totals(self) -> tuple[Decimal, Decimal, Decimal, Decimal]:
        autumn = sum((self._semester_row_total(r) for r in self._state["plan"]["tbl_0"]), Decimal(0))
        spring = sum((self._semester_row_total(r) for r in self._state["plan"]["tbl_10"]), Decimal(0))
        all_year = sum(
            (_parse_decimal(r.get("Value", 0), default=Decimal(0)) for r in self._state["plan"]["tbl_20"]),
            Decimal(0),
        )
        grand = autumn + spring + all_year
        return autumn, spring, all_year, grand

    def _render_semester_table(self, table_id: str, rows: list[dict[str, Any]]) -> str:
        headers = [
            "Дисциплина", "Факультет", "Курс", "Форма обучения", "Специальность",
            "Потоки", "Группы", "Подгруппы",
            "Студ. лекц.", "Студ. практ.", "Студ. лаб.", "Иностр.",
            "Лекции (ауд.)", "Лекции (ДОТ)", "Практ. (ауд.)", "Практ. (ДОТ)",
            "Лаб. (ауд.)", "Лаб. (ДОТ)", "УСР (ауд.)", "УСР (ДОТ)",
            "Коллоквиум", "Конс. тек.", "Конс. инд.", "Конс. гр.",
            "Пров. работ", "Экзамен", "Зачёт", "Итого", "Примечание",
        ]
        head_html = "".join(f"<th>{h}</th>" for h in headers)
        body_rows: list[str] = []
        sem_total = Decimal(0)
        for row in rows:
            row_sum = self._semester_row_total(row)
            sem_total += row_sum
            fo_label = "Очная" if int(row.get("FormEducation", 0)) == 0 else "Заочная"
            cells = [
                f'<td>{_esc(row["DispText"])}</td>',
                f'<td>{_esc(row["FacultyText"])}</td>',
                f'<td class="Curs">{_esc(row["Curs"])}</td>',
                f'<td class="FormEducation" vl="{_esc(row["FormEducation"])}">{fo_label}</td>',
                f'<td>{_esc(row["SpecText"])}</td>',
                f'<td class="CountLine">{_esc(row["CountLine"])}</td>',
                f'<td class="CountGroups">{_esc(row["CountGroups"])}</td>',
                f'<td class="CountGroupsSub">{_esc(row["CountGroupsSub"])}</td>',
                f'<td class="CountStudent_lecture">{_esc(row["CountStudent_lecture"])}</td>',
                f'<td class="CountStudent_practical">{_esc(row["CountStudent_practical"])}</td>',
                f'<td class="CountStudent_laboratory">{_esc(row["CountStudent_laboratory"])}</td>',
                f'<td class="CountStudentAlien">{_esc(row["CountStudentAlien"])}</td>',
            ]
            for field in _SEMESTER_HOUR_FIELDS:
                cells.append(f'<td class="{field} to-sum">{_fmt_num(row.get(field, 0))}</td>')
            cells.append(f'<td class="sum">{row_sum:.2f}</td>')
            cells.append(f'<td class="Description">{_esc(row.get("Description", ""))}</td>')
            body_rows.append(f'<tr key="{_esc(row["Key"])}">{"".join(cells)}</tr>')

        body_rows.append(
            f'<tr class="res-a"><td>Всего за семестр запланировано</td><td class="sum-itog">{sem_total:.2f}</td></tr>'
        )
        return (
            f'<table id="{table_id}" class="table-plan">'
            f"<thead><tr>{head_html}</tr></thead>"
            f'<tbody>{"".join(body_rows)}</tbody>'
            "</table>"
        )

    def _render_all_year_table(self) -> str:
        headers = [
            "Вид работы", "Факультет", "Специальность", "Форма обучения", "Курс",
            "Потоки", "Группы", "Подгруппы", "Студенты", "Иностр.",
            "Запланировано", "Выполнено", "Примечание",
        ]
        head_html = "".join(f"<th>{h}</th>" for h in headers)
        body_rows: list[str] = []
        total_plan = Decimal(0)
        total_result = Decimal(0)
        for idx, row in enumerate(self._state["plan"]["tbl_20"]):
            val = _parse_decimal(row.get("Value", 0), default=Decimal(0))
            val_res = _parse_decimal(row.get("ValueResult", 0), default=Decimal(0))
            total_plan += val
            total_result += val_res
            fo_label = "Очная" if int(row.get("FormEducation", 0)) == 0 else "Заочная"
            body_rows.append(
                f'<tr vl="{_esc(row["vl"])}">'
                f'<td>{_esc(row["Label"])}</td>'
                f'<td class="Faculty" vl="{_esc(row.get("Faculty", ""))}">{_esc(row.get("FacultyText", ""))}</td>'
                f'<td class="Spec" vl="{_esc(row.get("Spec", ""))}">{_esc(row.get("SpecText", ""))}</td>'
                f'<td class="FormEducation" vl="{_esc(row.get("FormEducation", 0))}">{fo_label}</td>'
                f'<td class="Curs">{_esc(row.get("Curs", 0))}</td>'
                f'<td class="CountLine">{_esc(row.get("CountLine", 0))}</td>'
                f'<td class="CountGroups">{_esc(row.get("CountGroups", 0))}</td>'
                f'<td class="CountGroupsSub">{_esc(row.get("CountGroupsSub", 0))}</td>'
                f'<td class="CountStudent">{_esc(row.get("CountStudent", 0))}</td>'
                f'<td class="CountStudentAlien">{_esc(row.get("CountStudentAlien", 0))}</td>'
                f'<td class="Value" pos="{idx}">{_fmt_num(val)}</td>'
                f'<td class="ValueResult" pos="{idx}">{_fmt_num(val_res)}</td>'
                f'<td class="Description">{_esc(row.get("Description", ""))}</td>'
                "</tr>"
            )
        body_rows.append(
            f'<tr class="itog-a"><td>Всего в течение года запланировано</td>'
            f'<td class="sum-itog">{total_plan:.2f}</td><td>{total_result:.2f}</td></tr>'
        )
        return (
            '<table id="tbl-20" class="table-plan">'
            f"<thead><tr>{head_html}</tr></thead>"
            f'<tbody>{"".join(body_rows)}</tbody>'
            "</table>"
        )

    def _render_plan_totals_table(self) -> str:
        autumn, spring, all_year, grand = self._plan_totals()
        return (
            '<table id="tbl-30" class="table-plan-totals">'
            "<thead><tr><th>Раздел</th><th>Запланировано</th><th>Выполнено</th></tr></thead>"
            "<tbody>"
            f'<tr key="autumn"><td>Осенний семестр</td><td>{autumn:.2f}</td><td>0.00</td></tr>'
            f'<tr key="spring"><td>Весенний семестр</td><td>{spring:.2f}</td><td>0.00</td></tr>'
            f'<tr key="allyear"><td>В течение года</td><td>{all_year:.2f}</td><td>0.00</td></tr>'
            f'<tr key="total"><td>Всего за учебный год</td><td>{grand:.2f}</td><td>0.00</td></tr>'
            "</tbody></table>"
        )

    def _render_var_table(self, table_num: int) -> str:
        rows = self._state["plan"][f"tbl_{table_num}"]
        if table_num in (2, 3):
            head = "<tr><th>Содержание работы</th><th>Начало</th><th>Конец</th></tr>"
            body = "".join(
                f'<tr key="{_esc(r["Key"])}"><td>{_esc(r["Text"])}</td>'
                f'<td>{_esc(r.get("DtStart", ""))}</td><td>{_esc(r.get("DtEnd", ""))}</td></tr>'
                for r in rows
            )
        else:
            head = "<tr><th>Содержание работы</th></tr>"
            body = "".join(
                f'<tr key="{_esc(r["Key"])}"><td>{_esc(r["Text"])}</td></tr>' for r in rows
            )
        return f'<table id="tbl-{table_num}"><thead>{head}</thead><tbody>{body}</tbody></table>'

    def _render_personal_plan_html(self, staff_id: str) -> str:
        status_plan = int(self._state["plan"]["status_plan"])
        return (
            "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
            "<title>Индивидуальный план</title>"
            "<script src=\"/Views/Teacher/PersonalPlan.js\"></script>"
            "<script src=\"/Views/Teacher/PersonalPlan-ur-semestr.js\"></script>"
            "<script src=\"/Views/Teacher/PersonalPlan-ur-all.js\"></script>"
            "<script src=\"/Views/Teacher/PersonalPlan-var.js\"></script>"
            "</head><body>"
            f"<script>window.StatusPlan = {status_plan};</script>"
            f"{self._render_staff_select(staff_id)}"
            f"{self._render_semester_table('tbl-0', self._state['plan']['tbl_0'])}"
            f"{self._render_semester_table('tbl-10', self._state['plan']['tbl_10'])}"
            f"{self._render_all_year_table()}"
            f'<div class="res_4">{self._render_plan_totals_table()}</div>'
            f"{self._render_var_table(2)}"
            f"{self._render_var_table(3)}"
            f"{self._render_var_table(4)}"
            f"{self._render_var_table(5)}"
            "</body></html>"
        )

    def _render_rating_event_inner(self, section: int) -> str:
        sec_status = int(self._state["rating"]["section_status"].get(str(section), 0))
        if sec_status == 0:
            return (
                '<div class="pts-event-list">'
                f'<span table="{section}" status="1" user="teacher">Отправить на утверждение</span>'
                "</div>"
            )
        return f'<div class="text"><span st="yellow">На утверждении (статус {sec_status})</span></div>'

    def _render_rating_html(self) -> str:
        id_emp = self._state["id_emp"]
        rate = self._state["rating"]["rate_uch_year"]
        rate_status = 0 if int(self._state["rating"]["section_status"].get("0", 0)) == 0 else 1

        section_blocks: list[str] = []
        grand_total = Decimal(0)
        sum_spans: list[str] = []

        for sec in _RATING_SECTION_ORDER:
            sec_status = int(self._state["rating"]["section_status"].get(str(sec), 0))
            edit_cls = "pp-edit" if sec_status == 0 else "pp-no-edit"
            sec_total = self._compute_rating_section_total(sec)
            grand_total += sec_total
            sum_spans.append(f'<span class="for-sum for-sum-{sec}">{_fmt_num(sec_total)}</span>')

            rows_html: list[str] = []
            for item in self._state["rating"]["sections"].get(str(sec), []):
                pts = self._compute_rating_item_points(item)
                special_attr = f' special="{_esc(item["special"])}"' if item.get("special") else ""
                rows_html.append(
                    f'<tr key="{_esc(item["key"])}">'
                    f'<td>{_esc(item["code"])}</td>'
                    f'<td>{_esc(item["title"])}</td>'
                    f'<td>{_esc(item["unit"])}</td>'
                    f'<td>{_fmt_num(item["price"])}</td>'
                    f'<td class="{edit_cls}" key="{_esc(item["key"])}" unit="{_esc(item["unit"])}" '
                    f'price="{_fmt_num(item["price"])}"{special_attr}>{_fmt_num(item["value"])}</td>'
                    f'<td>{_fmt_num(pts)}</td>'
                    f'<td><pre>{_esc(item.get("anno", ""))}</pre></td>'
                    "</tr>"
                )

            section_blocks.append(
                f'<div class="pts-section" vl="{sec}">'
                f'<h3>{_esc(_RATING_SECTION_TITLES[sec])}</h3>'
                f'<table id="pts-{sec}" class="table-pts" a="{_esc(id_emp)}" b="{sec}">'
                "<thead><tr><th>№</th><th>Критерий</th><th>Ед. изм.</th><th>Цена</th>"
                "<th>Значение</th><th>Баллы</th><th>Примечание</th></tr></thead>"
                f'<tbody>{"".join(rows_html)}</tbody></table>'
                f'<div class="pts-event" b="{sec}" status="{sec_status}">'
                f"{self._render_rating_event_inner(sec)}</div>"
                "</div>"
            )

        return (
            "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
            "<title>Рейтинг ППС</title>"
            "<script src=\"/Views/RatingPTS/DataInput.js\"></script>"
            "<script src=\"/Views/RatingPTS/DataInputBase.js\"></script>"
            "<script src=\"/Views/RatingPTS/DataEvents.js\"></script>"
            "</head><body>"
            f'<div class="rate-block"><span id="RateUchYear" status="{rate_status}">{_esc(rate)}</span></div>'
            f'<div class="rating-summary">{"".join(sum_spans)}'
            f'<span class="for-sum-all">{_fmt_num(grand_total)}</span></div>'
            f'<div class="table-list">{"".join(section_blocks)}</div>'
            "</body></html>"
        )

    def _render_card_one_table(self, status: int) -> str:
        by_key = self._state["card_one"]["tables"].get(str(status), {})
        if status == 0:
            headers = ["Тема", "ДО", "Дата", "Время", "Часы", "Выполнено", "Примечание"]
        elif status == 3:
            headers = ["Тема", "Вид конс.", "Группа", "Дата", "Время", "Часы", "Выполнено", "Примечание"]
        elif status == 6:
            headers = ["Тема", "Вид проверки", "Группа", "Кол-во групп", "Дата", "Работ", "Норма", "Часы", "Выполнено", "Примечание"]
        elif status == 7:
            headers = ["Тема", "Вид атт.", "Форма атт.", "Группа", "Кол-во групп", "Студентов", "Дата", "Часы", "Выполнено", "Примечание"]
        else:
            headers = ["Тема", "ДО", "Группа", "Дата", "Время", "Часы", "Выполнено", "Примечание"]

        head_html = "".join(f"<th>{h}</th>" for h in headers)
        rows_html: list[str] = []
        for key, items in by_key.items():
            for item in items:
                dl_cls = "checkbox-on" if item.get("dl") else "checkbox-off"
                ready_cls = "checkbox-on" if item.get("ready") else "checkbox-off"
                if status == 0:
                    cells = (
                        f'<td>{_esc(item["title"])}</td>'
                        f'<td class="a-dl"><span class="{dl_cls}"></span></td>'
                        f'<td class="a-dt">{_esc(item["dt"])}</td>'
                        f'<td class="a-time">{_esc(item["time"])}</td>'
                        f'<td class="a-hours">{_fmt_num(item["hours"])}</td>'
                        f'<td class="a-ready"><span class="{ready_cls}"></span></td>'
                        f'<td class="a-note">{_esc(item["note"])}</td>'
                    )
                elif status == 3:
                    cells = (
                        f'<td>{_esc(item["title"])}</td>'
                        f'<td class="a-statusHelp" vl="{_esc(item["statusHelp"])}">{_esc(item["statusHelp"])}</td>'
                        f'<td class="a-group">{_esc(item["group"])}</td>'
                        f'<td class="a-dt">{_esc(item["dt"])}</td>'
                        f'<td class="a-time">{_esc(item["time"])}</td>'
                        f'<td class="a-hours">{_fmt_num(item["hours"])}</td>'
                        f'<td class="a-ready"><span class="{ready_cls}"></span></td>'
                        f'<td class="a-note">{_esc(item["note"])}</td>'
                    )
                elif status == 6:
                    cells = (
                        f'<td>{_esc(item["title"])}</td>'
                        f'<td class="a-statusCheck" vl="{_esc(item["statusCheck"])}">{_esc(item["statusCheck"])}</td>'
                        f'<td class="a-group">{_esc(item["group"])}</td>'
                        f'<td class="a-groupCount">{_esc(item["groupCount"])}</td>'
                        f'<td class="a-dt">{_esc(item["dt"])}</td>'
                        f'<td class="a-check">{_esc(item["check"])}</td>'
                        f'<td class="a-normTime">{_fmt_num(item["normTime"])}</td>'
                        f'<td class="a-hours">{_fmt_num(item["hours"])}</td>'
                        f'<td class="a-ready"><span class="{ready_cls}"></span></td>'
                        f'<td class="a-note">{_esc(item["note"])}</td>'
                    )
                elif status == 7:
                    cells = (
                        f'<td>{_esc(item["title"])}</td>'
                        f'<td class="a-statusExamA" vl="{_esc(item["statusExamA"])}">{_esc(item["statusExamA"])}</td>'
                        f'<td class="a-statusExamB" vl="{_esc(item["statusExamB"])}">{_esc(item["statusExamB"])}</td>'
                        f'<td class="a-group">{_esc(item["group"])}</td>'
                        f'<td class="a-groupCount">{_esc(item["groupCount"])}</td>'
                        f'<td class="a-student">{_esc(item["student"])}</td>'
                        f'<td class="a-dt">{_esc(item["dt"])}</td>'
                        f'<td class="a-hours">{_fmt_num(item["hours"])}</td>'
                        f'<td class="a-ready"><span class="{ready_cls}"></span></td>'
                        f'<td class="a-note">{_esc(item["note"])}</td>'
                    )
                else:
                    cells = (
                        f'<td>{_esc(item["title"])}</td>'
                        f'<td class="a-dl"><span class="{dl_cls}"></span></td>'
                        f'<td class="a-group">{_esc(item["group"])}</td>'
                        f'<td class="a-dt">{_esc(item["dt"])}</td>'
                        f'<td class="a-time">{_esc(item["time"])}</td>'
                        f'<td class="a-hours">{_fmt_num(item["hours"])}</td>'
                        f'<td class="a-ready"><span class="{ready_cls}"></span></td>'
                        f'<td class="a-note">{_esc(item["note"])}</td>'
                    )
                rows_html.append(f'<tr vl="{_esc(key)}">{cells}</tr>')

        return (
            f'<table id="tbl-{status}" class="table-card">'
            f"<thead><tr>{head_html}</tr></thead>"
            f'<tbody>{"".join(rows_html)}</tbody>'
            "</table>"
        )

    def _render_card_one_html(self, staff_id: str) -> str:
        tree_items: list[str] = []
        all_keys: list[str] = []
        for sem_label, tbl_name in (("осень", "tbl_0"), ("весна", "tbl_10")):
            for row in self._state["plan"][tbl_name]:
                key = row["Key"]
                all_keys.append(key)
                tree_items.append(
                    f'<div vl="{_esc(key)}">{_esc(row["DispText"])} ({sem_label})</div>'
                )
        tree_items.append('<div vl="ALLYEAR">В течение года</div>')
        all_keys.append("ALLYEAR")

        status_opts = "".join(
            f'<option value="{st}"{" selected" if st == 0 else ""}>{_esc(label)}</option>'
            for st, label in _CARD_STATUS_LABELS.items()
        )
        remarks_html = "".join(
            f'<div class="sp-block" vl="{_esc(k)}">'
            f'<span id="remark-{_esc(k)}">{_esc(self._state["card_one"]["remarks"].get(k, ""))}</span>'
            "</div>"
            for k in all_keys
        )
        tables_html = "".join(self._render_card_one_table(st) for st in range(9))
        return (
            "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
            "<title>Карточка занятий</title>"
            "<script src=\"/Views/Teacher/CardOne.js\"></script>"
            "</head><body>"
            f"{self._render_staff_select(staff_id)}"
            f'<div class="main-tree">{"".join(tree_items)}</div>'
            f'<select id="l_status">{status_opts}</select>'
            f"{remarks_html}"
            f'<div class="main-zone">{tables_html}</div>'
            "</body></html>"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m bsu_cabinet.simulator",
        description="Run a PII-free local stateful mirror simulator of teacher-cabinet.bsu.by",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080; 0 for ephemeral)")
    parser.add_argument("--otp-code", default="4242", help="4-digit SMS code (default: 4242)")
    parser.add_argument("--username", default="demo_teacher", help="Demo login username")
    parser.add_argument("--password", default="demo_pass", help="Demo login password")
    args = parser.parse_args(argv)

    stop_event = threading.Event()

    def _on_signal(_signum: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    with BsuSimulatorServer(
        host=args.host,
        port=args.port,
        otp_code=args.otp_code,
        credentials=(args.username, args.password),
    ) as srv:
        print(json.dumps({"url": srv.url, "host": srv.host, "port": srv.port}, ensure_ascii=False), flush=True)
        try:
            while not stop_event.is_set():
                stop_event.wait(0.2)
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
