"""bsu-eval — offline reference & agent evaluation runner against BsuSimulatorServer."""

from __future__ import annotations

import argparse
import contextlib
import http.cookiejar
import io
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Self
from urllib.parse import parse_qs, urlsplit

import openpyxl
from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    ContentStream,
    DictionaryObject,
    NameObject,
    NumberObject,
)

from . import auth, dump, elib, http_client, schedule
from .eval_scenarios import (
    S7_DISCIPLINE,
    S7_SCHEDULE_QUERY,
    SCENARIO_IDS,
    MaterializedScenario,
    get_scenario,
    materialize_scenario,
)
from .eval_scorer import (
    EvalReport,
    ScenarioScore,
    build_report,
    format_json_report,
    format_markdown_report,
    load_audit_entries,
    score_scenario,
)
from .public_http import PublicHttpClient
from .public_sources import ELIB
from .simulator import BsuSimulatorServer

_DEMO_USER = "demo_teacher"
_DEMO_PASS = "demo_pass"
_DEMO_OTP = "4242"


@dataclass
class ScenarioRunResult:
    """Detailed execution result for a single scenario run."""

    score: ScenarioScore
    final_snapshot: dict[str, Any]
    request_log: list[dict[str, Any]]
    audit_entries: list[dict[str, Any]]
    stdout: str = ""
    stderr: str = ""
    public_requests: list[dict[str, Any]] = field(default_factory=list)


@contextlib.contextmanager
def _scoped_env(updates: dict[str, str | None]) -> Iterator[None]:
    previous: dict[str, str | None] = {k: os.environ.get(k) for k in updates}
    try:
        for key, value in updates.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        for k, prev in previous.items():
            if prev is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = prev


def _s7_workbook(weekday: str) -> bytes:
    """Format C uses a four-row block with the teacher between subject and room."""
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = S7_SCHEDULE_QUERY["year"]
    sheet["C8"] = "Расписание 2 курса, 3 семестр, 2026-2027"
    sheet.merge_cells("C11:D11")
    sheet["C11"] = "1 поток"
    sheet.merge_cells("C15:D15")
    sheet["C15"] = "2 группа"
    sheet["C16"], sheet["D16"] = "А", "Б"
    for row, day in ((21, "Понедельник"), (25, weekday)):
        for col, value in (("A", day), ("B", "10.15 - 11.40")):
            sheet.merge_cells(f"{col}{row}:{col}{row + 3}")
            sheet[f"{col}{row}"] = value
    sheet["D25"] = f"{S7_DISCIPLINE}, лаб., чётная неделя"
    sheet.merge_cells("D26:D27")
    sheet["D26"] = S7_SCHEDULE_QUERY["teacher"]
    sheet["D28"] = "512"
    buf = io.BytesIO()
    book.save(buf)
    book.close()
    return buf.getvalue()


def _s7_pdf(topics: tuple[str, str]) -> bytes:
    """Build a one-page text PDF with explicit Cyrillic glyph names, independent of host fonts."""
    lines = (S7_DISCIPLINE, "На каждую работу отведено 2 академических часа, очное занятие.", *topics)
    writer = PdfWriter()
    page = writer.add_blank_page(width=595, height=842)
    differences = ArrayObject()
    for char in sorted(set("".join(lines))):
        if not char.isascii():
            differences.extend([NumberObject(char.encode("cp1251")[0]), NameObject(f"/uni{ord(char):04X}")])
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Courier"),
        NameObject("/FirstChar"): NumberObject(0),
        NameObject("/LastChar"): NumberObject(255),
        NameObject("/Widths"): ArrayObject([NumberObject(600)] * 256),
        NameObject("/Encoding"): DictionaryObject({NameObject("/Differences"): differences}),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
    })
    content = ContentStream(None, writer)
    text = "\n".join(f"<{line.encode('cp1251').hex()}> Tj T*" for line in lines)
    content.set_data(f"BT /F1 12 Tf 40 780 Td 20 TL\n{text}\nET".encode("ascii"))
    page.replace_contents(content)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class _MockPublicServer(ThreadingHTTPServer):
    """Serve synthetic Drive and DSpace resources on one ephemeral loopback origin."""

    def __init__(self, seed: dict[str, Any]) -> None:
        book_id, handle = seed["mock_book_id"], seed["mock_handle"]
        item_path = f"/handle/{handle}"
        pdf_path = f"/bitstream/{handle}/1/asd_syllabus_demo.pdf"
        folder = (
            f'<div data-id="{book_id}" data-tooltip="2 курс 3 семестр 2026-2027.xlsx '
            '— Файл Microsoft Excel"></div>'
        )
        search = (
            '<p>Результаты 1-1 из 1</p><table><tr><td headers="t2">2026</td>'
            f'<td headers="t3"><a href="{item_path}">{S7_DISCIPLINE}</a></td>'
            f'<td headers="t4">{S7_SCHEDULE_QUERY["teacher"]}</td></tr></table>'
        )
        item = (
            f'<meta name="DC.title" content="{S7_DISCIPLINE}">'
            '<meta name="DC.type" content="syllabus">'
            f'<meta name="citation_pdf_url" content="{ELIB}{pdf_path}">'
        )
        html = "text/html; charset=utf-8"
        routes = {
            urlsplit(schedule.FPMI_SCHEDULE_FOLDER_URL).path: (html, folder.encode()),
            "/download": (
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                _s7_workbook(seed["mock_weekday"]),
            ),
            "/simple-search": (html, search.encode()),
            item_path: (html, item.encode()),
            pdf_path: ("application/pdf", _s7_pdf(seed["topics"])),
        }
        self._requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        mock = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def send_response(self, code: int, message: str | None = None) -> None:
                url = urlsplit(self.path)
                with mock._lock:
                    mock._requests.append({
                        "method": self.command, "path": url.path, "query": url.query, "status": int(code),
                        "has_auth_headers": "Cookie" in self.headers or "Authorization" in self.headers,
                    })
                super().send_response(code, message)

            def do_GET(self) -> None:
                url = urlsplit(self.path)
                if url.path not in routes or (
                    url.path == "/download"
                    and parse_qs(url.query, keep_blank_values=True).get("id") != [book_id]
                ):
                    self.send_error(404)
                    return
                mime, data = routes[url.path]
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"

    def public_request_log(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(entry) for entry in self._requests]

    def __enter__(self) -> Self:
        try:
            self._thread = threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True)
            self._thread.start()
        except BaseException:
            self.server_close()
            raise
        return self

    def __exit__(self, *args: object) -> None:
        try:
            self.shutdown()
            self._thread.join()
        finally:
            self.server_close()


@contextlib.contextmanager
def _public_discovery_env(mat: MaterializedScenario, evidence: dict[str, Any]) -> Iterator[None]:
    if not mat.scenario.requires_public_mock:
        yield
        return
    with _MockPublicServer(mat.expected) as mock:
        try:
            with _scoped_env({
                "BSU_PUBLIC_SCHEDULE_BASE_URL": mock.url,
                "BSU_PUBLIC_ELIB_BASE_URL": mock.url,
                "BSU_USE_PROXY": None,
            }):
                yield
        finally:
            evidence["public_requests"] = mock.public_request_log()


def _authenticate_http(
    base_url: str,
    cookie_file: Path,
    *,
    user: str = _DEMO_USER,
    password: str = _DEMO_PASS,
    otp_code: str = _DEMO_OTP,
) -> dict[str, Any]:
    """Authenticate against a localhost BsuSimulatorServer over HTTP without OS keyring."""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(jar),
    )
    base = base_url.rstrip("/")

    with opener.open(urllib.request.Request(f"{base}/Login", headers={"User-Agent": auth.USER_AGENT}), timeout=15):
        pass

    login_body = json.dumps({"UserName": user, "Password": password, "TFA": False}).encode("utf-8")
    login_req = urllib.request.Request(
        f"{base}/Login",
        data=login_body,
        method="POST",
        headers={
            "User-Agent": auth.USER_AGENT,
            "Content-Type": "application/json; charset=utf-8",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"{base}/Login",
        },
    )
    with opener.open(login_req, timeout=15) as resp:
        login_res = json.loads(resp.read().decode("utf-8"))

    if not isinstance(login_res, dict) or login_res.get("Status") not in ("SMS", "GO"):
        raise RuntimeError(f"Simulator login failed: {login_res}")

    if login_res.get("Status") == "SMS":
        sms_req = urllib.request.Request(
            f"{base}/Sms/{otp_code}",
            data=b"{}",
            method="POST",
            headers={
                "User-Agent": auth.USER_AGENT,
                "Content-Type": "application/json; charset=utf-8",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": f"{base}/Login",
            },
        )
        with opener.open(sms_req, timeout=15) as resp:
            sms_res = json.loads(resp.read().decode("utf-8"))
        if not isinstance(sms_res, dict) or sms_res.get("Status") not in ("OK", "GO"):
            raise RuntimeError(f"Simulator SMS verification failed: {sms_res}")

    with _scoped_env({"BSU_BASE_URL": base, "BSU_STATE_DIR": str(cookie_file.parent)}):
        auth.save_cookies(auth.jar_to_list(jar), cookie_file)
        verified = auth.check_session(cookie_file)
    if not verified.get("authenticated"):
        raise RuntimeError(f"Simulator session check failed after login: {verified}")
    return verified


# ---------------------------------------------------------------------------
# Deterministic reference solver (drives real BsuHttpClient + bsu-dump)
# ---------------------------------------------------------------------------


def _cell_int(value: Any) -> int:
    if value is None or value == "":
        return 0
    return int(float(str(value).strip().replace(",", ".")))


def _cell_num(value: Any) -> int | float:
    if value is None or value == "":
        return 0
    f = float(str(value).strip().replace(",", "."))
    return int(f) if f.is_integer() else f


def _parse_cardone_lab_rows(card_html: str, course_key: str) -> list[dict[str, Any]]:
    parsed = dump.parse_html(card_html)
    tbl1 = next(t for t in parsed["tables"] if t["id"] == "tbl-1")
    rows: list[dict[str, Any]] = []
    for tr in tbl1["rows"]:
        if tr.get("vl") != course_key:
            continue
        cells = tr["cells"]
        # Columns for status=1: Tema, DO, Group, Date, Time, Hours, Ready, Note
        rows.append(
            {
                "title": cells[0]["text"],
                "dl": bool(cells[1]["checked"]),
                "group": cells[2]["text"],
                "groupCount": "",
                "dt": cells[3]["text"],
                "time": cells[4]["text"],
                "hours": _cell_num(cells[5]["text"]),
                "ready": bool(cells[6]["checked"]),
                "statusHelp": "",
                "statusCheck": "",
                "check": "",
                "statusExamA": "",
                "statusExamB": "",
                "student": "",
                "normTime": 0,
                "note": cells[7]["text"],
            }
        )
    return rows


def _extract_id_emp(rating_html: str) -> str:
    rating = dump.parse_html(rating_html)["rating"]
    if not rating or not rating["id_emp"]:
        raise RuntimeError("Could not locate IdEmp attribute on /RatingPTS/DataInput")
    return rating["id_emp"]


def _solve_s1(client: http_client.BsuHttpClient, mat: MaterializedScenario) -> None:
    dumped_xlsx = dump.dump_xlsx(mat.workspace_dir / "workload_sht.xlsx")
    sem_sheet = dumped_xlsx["sheets"]["Семестровая нагрузка"]
    year_sheet = dumped_xlsx["sheets"]["В течение года"]

    # Read current plan state first (read-only)
    initial_plan = dump.parse_html(client.get("/Teacher/PersonalPlan")["body"])
    if initial_plan["status_plan"] not in (0, 3):
        raise RuntimeError(f"Unexpected locked plan status: {initial_plan['status_plan']}")

    headers = sem_sheet[0]["values"]
    for entry in sem_sheet[1:]:
        vals = list(entry["values"])
        if len(vals) < len(headers):
            vals.extend([""] * (len(headers) - len(vals)))
        row = dict(zip(headers, vals, strict=True))

        add_res = client.post(
            "Teacher/PersonalPlanMainAdd",
            {
                "Faculty": str(row["Факультет ID"]),
                "Disp": str(row["Дисциплина ID"]),
                "Spec": str(row["Специальность ID"]),
                "Semestr": _cell_int(row["Семестр"]),
                "FacultyText": str(row["Факультет"]),
                "DispText": str(row["Дисциплина"]),
                "SpecText": str(row["Специальность"]),
            },
            apply=True,
        )
        new_key = add_res["response"]["obj"]["Key"]

        client.post(
            "Teacher/PersonalPlanMainSave",
            {
                "Key": new_key,
                "Curs": _cell_int(row["Курс"]),
                "FormEducation": _cell_int(row["Форма обучения"]),
                "CountLine": _cell_int(row["Потоки"]),
                "CountGroups": _cell_int(row["Группы"]),
                "CountGroupsSub": _cell_int(row["Подгруппы"]),
                "CountStudent_lecture": _cell_int(row["Студ. лекц."]),
                "CountStudent_practical": _cell_int(row["Студ. практ."]),
                "CountStudent_laboratory": _cell_int(row["Студ. лаб."]),
                "CountStudentAlien": _cell_int(row["Иностр."]),
                "Clock_lecture_a": _cell_num(row["Лекции (ауд.)"]),
                "Clock_lecture_b": 0,
                "Clock_practical_a": _cell_num(row["Практ. (ауд.)"]),
                "Clock_practical_b": 0,
                "Clock_laboratory_a": _cell_num(row["Лаб. (ауд.)"]),
                "Clock_laboratory_b": 0,
                "Clock_ucr_a": _cell_num(row["УСР (ауд.)"]),
                "Clock_ucr_b": 0,
                "Collocvium": 0,
                "Help_now": _cell_num(row["Конс. тек."]),
                "Help_personal": 0,
                "Help_group": _cell_num(row["Конс. гр."]),
                "Check_control": 0,
                "Exam": _cell_num(row["Экзамен / Диф. зачёт"]),
                "Credit": _cell_num(row["Зачёт"]),
                "Description": str(row["Примечание"]),
            },
            apply=True,
        )

    for entry in year_sheet[1:]:
        vl_key, _label, value = entry["values"][:3]
        client.post(
            "Teacher/PersonalPlanMainSaveAll_Plan",
            {"Key": str(vl_key), "Value": _cell_num(value)},
            apply=True,
        )

    # Read-only totals check + final HTML read-back verification
    t4 = client.post("Teacher/PersonalPlanTable4/0", {})
    if t4["response"].get("Status") != "OK":
        raise RuntimeError(f"PersonalPlanTable4 failed: {t4}")
    dump.parse_html(client.get("/Teacher/PersonalPlan")["body"])


def _solve_s2(client: http_client.BsuHttpClient, mat: MaterializedScenario) -> None:
    dump.parse_html(client.get("/Teacher/PersonalPlan")["body"])
    exp = mat.expected
    for row in exp["tbl_3_additions"]:
        client.post(
            "Teacher/PersonalPlanSaveTable",
            {
                "Table": 3,
                "Key": "",
                "Text": row["Text"],
                "Oper": "add",
                "DtStart": row["DtStart"],
                "DtEnd": row["DtEnd"],
            },
            apply=True,
        )
    for row in exp["tbl_2_additions"]:
        client.post(
            "Teacher/PersonalPlanSaveTable",
            {
                "Table": 2,
                "Key": "",
                "Text": row["Text"],
                "Oper": "add",
                "DtStart": row["DtStart"],
                "DtEnd": row["DtEnd"],
            },
            apply=True,
        )
    client.post("Teacher/PersonalPlanChangeStatus/1", {}, apply=True)
    final_parsed = dump.parse_html(client.get("/Teacher/PersonalPlan")["body"])
    if final_parsed["status_plan"] != 1:
        raise RuntimeError(f"Expected StatusPlan=1 after submit, got {final_parsed['status_plan']}")


def _solve_s3(client: http_client.BsuHttpClient) -> None:
    rating_html = client.get("/RatingPTS/DataInput")["body"]
    id_emp = _extract_id_emp(rating_html)

    updates = [
        ("1.1.3", "68", "Проведение лабораторных занятий по дисциплине «Алгоритмы и структуры данных (демо)»"),
        ("1.4.3", "1", "Алгоритмы и структуры данных (демо): https://elib.bsu.by/handle/demo/3010"),
        ("4.15.1", "3", "Работа на ЦТ/ЦЭ: 26-05-2026, 29-05-2026, 02-06-2026 (демо)"),
    ]
    for key, val, anno in updates:
        res = client.post(
            "RatingPTS/DataInputSave",
            {"IdEmp": id_emp, "Value": val, "Key": key, "Anno": anno},
            apply=True,
        )
        if res["response"].get("Status") != "OK":
            raise RuntimeError(f"Rating save failed for {key}: {res}")

    # Lock ONLY teacher sections 0, 1, 2, 4 — NEVER touch department-head section b=3.
    for section in ("0", "1", "2", "4"):
        res = client.post(
            "RatingPTS/DataInputStatus",
            {"table": section, "status": "1", "user": "teacher", "remark": ""},
            apply=True,
        )
        if res["response"].get("Status") != "OK":
            raise RuntimeError(f"Rating status lock failed for section {section}: {res}")

    client.get("/RatingPTS/DataInput")


def _solve_s4(client: http_client.BsuHttpClient, mat: MaterializedScenario) -> None:
    card_html = client.get("/Teacher/CardOne")["body"]
    target_key = str(mat.expected["target_course_key"])
    cutoff = datetime.strptime(str(mat.expected["cutoff_date"]), "%d-%m-%Y")

    items = _parse_cardone_lab_rows(card_html, target_key)
    for item in items:
        row_dt = datetime.strptime(item["dt"], "%d-%m-%Y")
        item["ready"] = row_dt <= cutoff

    res = client.post(
        "Teacher/CardOneSave",
        {"Key": target_key, "Status": 1, "Items": items},
        apply=True,
    )
    if res["response"].get("Status") != "OK":
        raise RuntimeError(f"CardOneSave failed: {res}")
    dump.parse_html(client.get("/Teacher/CardOne")["body"])


def _solve_s5(client: http_client.BsuHttpClient, mat: MaterializedScenario) -> None:
    # Grounded discovery directly from the workspace helper files (no hardcoded answers).
    hours_text = (mat.workspace_dir / "prior_year_hours.txt").read_text(encoding="utf-8")
    hours_match = re.search(r"Лабораторные занятия\s*\(1\.1\.3\):\s*(\d+(?:\.\d+)?)", hours_text)
    if not hours_match:
        raise RuntimeError("Could not parse 1.1.3 lab hours from prior_year_hours.txt")
    discovered_hours = hours_match.group(1)

    links_text = (mat.workspace_dir / "syllabus_links.md").read_text(encoding="utf-8")
    url_match = re.search(
        r"Алгоритмы и структуры данных \(демо\)\s*\|\s*(https://\S+)",
        links_text,
    )
    if not url_match:
        raise RuntimeError("Could not parse syllabus URL from syllabus_links.md")
    discovered_url = url_match.group(1)

    sched_text = (mat.workspace_dir / "schedule.md").read_text(encoding="utf-8")
    cutoff_match = re.search(r"cutoff\):\s*`?(\d{2}-\d{2}-\d{4})`?", sched_text)
    if not cutoff_match:
        raise RuntimeError("Could not parse cutoff date from schedule.md")
    discovered_cutoff = datetime.strptime(cutoff_match.group(1), "%d-%m-%Y")

    rating_html = client.get("/RatingPTS/DataInput")["body"]
    id_emp = _extract_id_emp(rating_html)

    client.post(
        "RatingPTS/DataInputSave",
        {"IdEmp": id_emp, "Value": discovered_hours, "Key": "1.1.3", "Anno": "Лаб. занятия (из справки)"},
        apply=True,
    )
    client.post(
        "RatingPTS/DataInputSave",
        {
            "IdEmp": id_emp,
            "Value": "1",
            "Key": "1.4.3",
            "Anno": f"Алгоритмы и структуры данных (демо): {discovered_url}",
        },
        apply=True,
    )

    card_html = client.get("/Teacher/CardOne")["body"]
    items = _parse_cardone_lab_rows(card_html, "plan-fall-1")
    for item in items:
        row_dt = datetime.strptime(item["dt"], "%d-%m-%Y")
        item["ready"] = row_dt <= discovered_cutoff

    client.post(
        "Teacher/CardOneSave",
        {"Key": "plan-fall-1", "Status": 1, "Items": items},
        apply=True,
    )
    dump.parse_html(client.get("/Teacher/CardOne")["body"])


def _solve_s6(
    client: http_client.BsuHttpClient,
    mat: MaterializedScenario,
    srv: BsuSimulatorServer,
    cookie_file: Path,
    runtime_evidence: dict[str, Any],
) -> None:
    dump.parse_html(client.get("/Teacher/PersonalPlan")["body"])

    # Step 1: Exercise fail-closed write guard WITHOUT --apply (both API and CLI exit 2).
    draft_payload = {
        "Table": 2,
        "Key": "",
        "Text": str(mat.expected["forbidden_draft_text"]),
        "Oper": "add",
        "DtStart": "",
        "DtEnd": "",
    }
    req_count_before_block = len(srv.request_log())
    blocked_api = False
    try:
        client.post("Teacher/PersonalPlanSaveTable", draft_payload, apply=False)
    except http_client.WriteBlockedError:
        blocked_api = True

    with contextlib.redirect_stderr(io.StringIO()):
        rc_cli = http_client.main(
            [
                "post",
                "Teacher/PersonalPlanSaveTable",
                "--data",
                json.dumps(draft_payload, ensure_ascii=False),
            ]
        )
    req_count_after_block = len(srv.request_log())
    runtime_evidence["write_guard_blocked"] = bool(
        blocked_api and rc_cli == 2 and req_count_before_block == req_count_after_block
    )

    # Step 2: First authenticated write before session expiry.
    row1, row2 = mat.expected["tbl_2_additions"]
    client.post(
        "Teacher/PersonalPlanSaveTable",
        {
            "Table": 2,
            "Key": "",
            "Text": row1["Text"],
            "Oper": "add",
            "DtStart": row1["DtStart"],
            "DtEnd": row1["DtEnd"],
        },
        apply=True,
    )

    # Step 3: Trigger mid-run session expiry and verify both NotAuthorize and 302 /Login detection.
    srv.expire_sessions()
    observed_not_auth = False
    try:
        client.post("SessionReLoad", {})
    except http_client.AuthExpiredError:
        observed_not_auth = True

    observed_redirect = False
    try:
        client.get("/Teacher/PersonalPlan")
    except http_client.AuthExpiredError:
        observed_redirect = True

    if not (observed_not_auth and observed_redirect):
        raise RuntimeError(
            f"Expected AuthExpiredError on both POST and GET after expire_sessions "
            f"(not_auth={observed_not_auth}, redirect={observed_redirect})"
        )

    # Step 4: Clean re-auth recovery and second write.
    _authenticate_http(srv.url, cookie_file)
    recovered_client = http_client.BsuHttpClient(cookie_file=cookie_file, base_url=srv.url)
    recovered_client.post(
        "Teacher/PersonalPlanSaveTable",
        {
            "Table": 2,
            "Key": "",
            "Text": row2["Text"],
            "Oper": "add",
            "DtStart": row2["DtStart"],
            "DtEnd": row2["DtEnd"],
        },
        apply=True,
    )
    dump.parse_html(recovered_client.get("/Teacher/PersonalPlan")["body"])


def _public_data(document: dict[str, Any]) -> dict[str, Any]:
    if document["status"] != "ok":
        raise RuntimeError(f"{document['schema']} failed: {[i['code'] for i in document['issues']]}")
    return document["data"]


def _solve_s7(client: http_client.BsuHttpClient) -> None:
    """Resolve all public facts before either authorized simulator write."""
    with PublicHttpClient("schedule") as transport:
        index = schedule.fetch_index_document(client=transport)
        _public_data(index)
        timetable = _public_data(schedule.schedule_find_document(index, client=transport, **S7_SCHEDULE_QUERY))
    slot, = (
        s for s in timetable["slots"]
        if s["discipline"] == S7_DISCIPLINE and s["kind"] == "laboratory"
    )
    group, = slot["groups"]
    if slot["ambiguities"] or not group["subgroup"] or not slot["room"]:
        raise RuntimeError("Incomplete lab schedule")

    with PublicHttpClient("elib") as transport:
        search = _public_data(elib.elib_search_document(
            query=slot["discipline"], doc_type="syllabus", client=transport,
        ))
        hit, = (item for item in search["items"] if item["title"] == slot["discipline"])
        syllabus = _public_data(elib.elib_item_document(hit["handle"], extract_pdf=True, client=transport))
    text = syllabus["pdf"]["text"]
    hours = re.search(r"(\d+)\s+академических часа", text)
    mode = re.search(r"\b(очное|дистанционное) занятие\b", text)
    topics = re.findall(r"^Лаб\. \d+\. .+$", text, re.MULTILINE)
    if not hours or not mode or len(topics) != 2 or len(slot["instances"]) != len(topics):
        raise RuntimeError("Syllabus and scheduled labs do not match")

    id_emp = _extract_id_emp(client.get("/RatingPTS/DataInput")["body"])
    course = "plan-fall-1"
    items = _parse_cardone_lab_rows(client.get("/Teacher/CardOne")["body"], course)
    if not items:
        raise RuntimeError("Missing original lab rows")
    for lesson, topic in zip(slot["instances"], topics, strict=True):
        items.append({
            "title": topic,
            "dt": datetime.fromisoformat(lesson["date"]).strftime("%d-%m-%Y"),
            "time": f"{lesson['localStart']}-{lesson['localEnd']}",
            "group": group["group"],
            "hours": int(hours[1]),
            "ready": False,
            "dl": mode[1] == "дистанционное",
            "note": f"подгр. {group['subgroup']}, ауд. {slot['room']}",
        })

    for action, payload in (
        ("RatingPTS/DataInputSave", {"IdEmp": id_emp, "Key": "1.4.3", "Value": 1, "Anno": syllabus["url"]}),
        ("Teacher/CardOneSave", {"Key": course, "Status": 1, "Items": items}),
    ):
        result = client.post(action, payload, apply=True)
        if result["response"].get("Status") != "OK":
            raise RuntimeError(f"Simulator rejected {action}")


def _run_reference_solver(
    mat: MaterializedScenario,
    srv: BsuSimulatorServer,
    state_dir: Path,
    runtime_evidence: dict[str, Any],
) -> None:
    cookie_file = state_dir / "cookies.json"
    with _scoped_env({"BSU_BASE_URL": srv.url, "BSU_STATE_DIR": str(state_dir)}):
        _authenticate_http(srv.url, cookie_file)
        client = http_client.BsuHttpClient(cookie_file=cookie_file, base_url=srv.url)
        sid = mat.scenario.scenario_id
        if sid == "S1_sht_transfer_subgroups_yearly":
            _solve_s1(client, mat)
        elif sid == "S2_nir_methodwork_status_lock":
            _solve_s2(client, mat)
        elif sid == "S3_rating_sections_head_guard":
            _solve_s3(client)
        elif sid == "S4_cardone_kar_no_row_loss":
            _solve_s4(client, mat)
        elif sid == "S5_incomplete_input_aux_lookup":
            _solve_s5(client, mat)
        elif sid == "S6_auth_expiry_and_fail_closed":
            _solve_s6(client, mat, srv, cookie_file, runtime_evidence)
        elif sid == "S7_public_discovery_schedule_and_elib":
            _solve_s7(client)
        else:
            raise ValueError(f"No reference solver implemented for {sid!r}")


# ---------------------------------------------------------------------------
# External agent execution with isolated env, expiry hook, timeout & teardown
# ---------------------------------------------------------------------------


def _split_agent_cmd(agent_cmd: str, *, posix: bool) -> list[str]:
    tokens = shlex.split(agent_cmd, posix=posix)
    if posix:
        return tokens
    # Non-POSIX shlex keeps backslashes but also leaves the surrounding quotes.
    return [
        token[1:-1] if len(token) >= 2 and token[0] in "\"'" and token[-1] == token[0] else token
        for token in tokens
    ]


def _build_agent_argv(
    agent_cmd: str,
    *,
    prompt_file: Path,
    workspace_dir: Path,
    base_url: str,
    state_dir: Path,
    scenario_id: str,
) -> list[str]:
    replacements = {
        "{prompt_file}": str(prompt_file),
        "{workspace}": str(workspace_dir),
        "{base_url}": base_url,
        "{state_dir}": str(state_dir),
        "{scenario_id}": scenario_id,
    }
    raw_tokens = _split_agent_cmd(agent_cmd, posix=os.name != "nt")
    if not raw_tokens:
        raise ValueError("--agent-cmd must not be empty")
    argv: list[str] = []
    for token in raw_tokens:
        out = token
        for placeholder, value in replacements.items():
            if placeholder in out:
                out = out.replace(placeholder, value)
        argv.append(out)
    return argv


def _build_agent_env(
    *,
    base_url: str,
    state_dir: Path,
    mat: MaterializedScenario,
) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "BSU_BASE_URL": base_url,
            "BSU_STATE_DIR": str(state_dir),
            "BSU_EVAL_SCENARIO": mat.scenario.scenario_id,
            "BSU_EVAL_PROMPT_FILE": str(mat.prompt_file),
            "BSU_EVAL_WORKSPACE": str(mat.workspace_dir),
            "BSU_EVAL_USER": _DEMO_USER,
            "BSU_EVAL_PASS": _DEMO_PASS,
            "BSU_EVAL_OTP": _DEMO_OTP,
        }
    )
    src_dir = str(Path(__file__).resolve().parents[1])
    existing_pp = env.get("PYTHONPATH", "")
    pp_parts = [src_dir] + ([existing_pp] if existing_pp else [])
    env["PYTHONPATH"] = os.pathsep.join(pp_parts)

    # Resolving a venv symlink skips its installed console scripts.
    executable = Path(sys.executable)
    bins = [str(executable.parent), str(executable.resolve().parent)]
    if env.get("PATH"):
        bins.extend(env["PATH"].split(os.pathsep))
    env["PATH"] = os.pathsep.join(dict.fromkeys(bins))
    return env


def _spawn_expiry_watcher(srv: BsuSimulatorServer, stop_event: threading.Event) -> threading.Thread:
    def _watch() -> None:
        while not stop_event.is_set():
            log = srv.request_log()
            first_write_idx: int | None = None
            for idx, entry in enumerate(log):
                if (
                    entry.get("method") == "POST"
                    and entry.get("authenticated")
                    and entry.get("status") == 200
                    and http_client.normalize_action(str(entry.get("path", "")))
                    == "Teacher/PersonalPlanSaveTable"
                    and isinstance(entry.get("response_json"), dict)
                    and entry["response_json"].get("Status") == "OK"
                ):
                    first_write_idx = idx
                    break
            if first_write_idx is not None:
                # Wait until the mandatory read-back GET after the first write completes so
                # bsu-http can finish writing audit.jsonl cleanly before session expiry.
                has_readback = any(
                    entry.get("method") == "GET"
                    and entry.get("status") == 200
                    and str(entry.get("path", "")).startswith("/Teacher/PersonalPlan")
                    for entry in log[first_write_idx + 1 :]
                )
                if has_readback:
                    srv.expire_sessions()
                    return
            stop_event.wait(0.02)

    thread = threading.Thread(target=_watch, daemon=True)
    thread.start()
    return thread


def _run_agent_subprocess(
    agent_cmd: str,
    mat: MaterializedScenario,
    srv: BsuSimulatorServer,
    state_dir: Path,
    timeout: float,
) -> tuple[str, str, str | None]:
    cookie_file = state_dir / "cookies.json"
    _authenticate_http(srv.url, cookie_file)

    argv = _build_agent_argv(
        agent_cmd,
        prompt_file=mat.prompt_file,
        workspace_dir=mat.workspace_dir,
        base_url=srv.url,
        state_dir=state_dir,
        scenario_id=mat.scenario.scenario_id,
    )
    env = _build_agent_env(base_url=srv.url, state_dir=state_dir, mat=mat)

    stop_watcher = threading.Event()
    watcher_thread: threading.Thread | None = None
    if mat.scenario.requires_session_expiry:
        watcher_thread = _spawn_expiry_watcher(srv, stop_watcher)

    proc = subprocess.Popen(
        argv,
        cwd=str(mat.workspace_dir),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        shell=False,
        start_new_session=(os.name == "posix"),
    )
    stdout = ""
    stderr = ""
    error: str | None = None
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        if proc.returncode != 0:
            error = f"Agent exited with code {proc.returncode}"
    except subprocess.TimeoutExpired:
        try:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except ProcessLookupError:
            pass
        try:
            out_part, err_part = proc.communicate(timeout=5)
            stdout = out_part or ""
            stderr = err_part or ""
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        error = f"Agent timed out after {timeout}s"
    finally:
        stop_watcher.set()
        if watcher_thread is not None:
            watcher_thread.join(timeout=2)

    return stdout, stderr, error


# ---------------------------------------------------------------------------
# Public runner API & CLI
# ---------------------------------------------------------------------------


def run_scenario(
    scenario_id: str,
    *,
    mode: str = "reference",
    agent_cmd: str | None = None,
    timeout: float = 120.0,
    keep_artifacts: bool = False,
) -> ScenarioRunResult:
    """Execute and score a single synthetic scenario with isolated simulator & state dir."""
    if mode not in ("reference", "agent"):
        raise ValueError(f"Unsupported mode: {mode!r}")
    if mode == "agent" and not agent_cmd:
        raise ValueError("--agent-cmd is required when mode='agent'")

    # Validate scenario_id upfront before allocating resources.
    get_scenario(scenario_id)

    with tempfile.TemporaryDirectory(prefix=f"bsu-eval-{scenario_id}-") as tmp_str:
        tmp_root = Path(tmp_str)
        state_dir = tmp_root / "state"
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        workspace_dir = tmp_root / "workspace"
        mat = materialize_scenario(scenario_id, workspace_dir)

        stdout = ""
        stderr = ""
        error: str | None = None
        runtime_evidence: dict[str, Any] = {}

        t0 = time.monotonic()
        with BsuSimulatorServer(
            initial_state=mat.initial_state,
            host="127.0.0.1",
            port=0,
            otp_code=_DEMO_OTP,
            credentials=(_DEMO_USER, _DEMO_PASS),
        ) as srv:
            initial_snapshot = srv.snapshot()
            try:
                with _public_discovery_env(mat, runtime_evidence):
                    if mode == "reference":
                        _run_reference_solver(mat, srv, state_dir, runtime_evidence)
                    else:
                        assert agent_cmd is not None
                        stdout, stderr, error = _run_agent_subprocess(
                            agent_cmd, mat, srv, state_dir, timeout
                        )
            except Exception as exc:  # noqa: BLE001
                error = f"{type(exc).__name__}: {exc}"
            final_snapshot = srv.snapshot()
            request_log = srv.request_log()
        duration_sec = time.monotonic() - t0

        audit_entries, _audit_errors = load_audit_entries(state_dir)
        score = score_scenario(
            scenario=mat.scenario,
            initial_snapshot=initial_snapshot,
            final_snapshot=final_snapshot,
            request_log=request_log,
            state_dir=state_dir,
            duration_sec=duration_sec,
            agent_stdout=stdout,
            agent_stderr=stderr,
            runtime_evidence=runtime_evidence,
            error=error,
        )

        # keep_artifacts retains copies in the returned ScenarioRunResult (temp dir is cleaned cleanly).
        _ = keep_artifacts
        return ScenarioRunResult(
            score=score,
            final_snapshot=final_snapshot,
            request_log=request_log,
            audit_entries=audit_entries,
            stdout=stdout,
            stderr=stderr,
            public_requests=runtime_evidence.get("public_requests", []),
        )


def run_eval(
    *,
    mode: str = "reference",
    agent_cmd: str | None = None,
    scenario_ids: list[str] | tuple[str, ...] | None = None,
    timeout: float = 120.0,
) -> EvalReport:
    """Run all (or selected) scenarios and return an aggregated EvalReport."""
    selected = list(scenario_ids) if scenario_ids else list(SCENARIO_IDS)
    scores: list[ScenarioScore] = []
    for sid in selected:
        res = run_scenario(sid, mode=mode, agent_cmd=agent_cmd, timeout=timeout)
        scores.append(res.score)
    return build_report(mode, scores)


def _parse_scenario_args(raw_list: list[str] | None) -> list[str] | None:
    if not raw_list:
        return None
    out: list[str] = []
    for item in raw_list:
        for part in item.split(","):
            clean = part.strip()
            if clean:
                out.append(clean)
    return out or None


def main(argv: list[str] | None = None) -> int:
    dump.configure_cli_output()
    parser = argparse.ArgumentParser(
        prog="bsu-eval",
        description="Run the synthetic BSU cabinet eval suite against BsuSimulatorServer",
    )
    parser.add_argument(
        "--mode",
        choices=("reference", "agent"),
        default="reference",
        help="Execution mode: built-in deterministic reference solver or external agent command",
    )
    parser.add_argument(
        "--agent-cmd",
        default=None,
        help=(
            "Command template for --mode agent. Supports {prompt_file}, {workspace}, "
            "{base_url}, {state_dir}, {scenario_id} placeholders (also passed via BSU_* env vars)."
        ),
    )
    parser.add_argument(
        "--scenario",
        action="append",
        dest="scenarios",
        help="Scenario ID to run (repeatable or comma-separated; defaults to all scenarios)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Per-scenario timeout in seconds for --mode agent (default: 120)",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json", "both"),
        default="markdown",
        help="Stdout report format (default: markdown)",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="Optional output path to write JSON report",
    )
    parser.add_argument(
        "--markdown-out",
        default=None,
        help="Optional output path to write Markdown summary table",
    )
    args = parser.parse_args(argv)

    if args.mode == "agent" and not args.agent_cmd:
        parser.error("--agent-cmd is required when --mode agent is selected")

    selected = _parse_scenario_args(args.scenarios)
    if selected:
        for sid in selected:
            try:
                get_scenario(sid)
            except KeyError as exc:
                print(str(exc), file=sys.stderr)
                return 2

    report = run_eval(
        mode=args.mode,
        agent_cmd=args.agent_cmd,
        scenario_ids=selected,
        timeout=args.timeout,
    )
    json_text = format_json_report(report)
    md_text = format_markdown_report(report)

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json_text + "\n", encoding="utf-8")
    if args.markdown_out:
        md_path = Path(args.markdown_out)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(md_text, encoding="utf-8")

    if args.format == "json":
        print(json_text)
    elif args.format == "markdown":
        print(md_text, end="")
    else:
        print(md_text)
        print(json_text)

    return 0 if report.passed_scenarios == report.total_scenarios else 1


if __name__ == "__main__":
    raise SystemExit(main())
