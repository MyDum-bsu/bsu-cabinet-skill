"""Tests for bsu-dump HTML and XLSX parsers."""

from __future__ import annotations

import io
import sys
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest

from bsu_cabinet import dump
from bsu_cabinet.dump import dump_xlsx, parse_html
from bsu_cabinet.eval_runner import _extract_id_emp
from bsu_cabinet.simulator import BsuSimulatorServer


def test_html_pipe_is_utf8(monkeypatch):
    html = "<td>план занятий</td>"
    for suffix in (b"", b"\xff"):
        raw = io.BytesIO(html.encode() + suffix)
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(raw, encoding="cp1252"))
        assert dump._read_input("-") == html + suffix.decode(errors="replace")
    monkeypatch.setattr(sys, "stdin", io.StringIO(html))
    assert dump._read_input("-") == html


def test_windows_output_handles_custom_streams(monkeypatch):
    monkeypatch.setattr(dump, "os", SimpleNamespace(name="nt"))
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    err = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(dump, "sys", SimpleNamespace(stdout=out, stderr=err))
    dump.configure_cli_output()
    assert out.encoding == err.encoding == "utf-8"
    dump.sys.stdout = io.StringIO()
    err.close()
    dump.configure_cli_output()


def test_parse_html_extracts_tables_status_selects_and_checkboxes():
    sample = """
    <html><head><title>Личный кабинет</title><script src="/Views/Teacher/PersonalPlan.js"></script></head>
    <body>
      <script>var StatusPlan = 0;</script>
      <select id="IdEmpStaff"><option value="42" selected>Доцент</option></select>
      <div class="main-tree"><div vl="k1">Дисциплина А</div></div>
      <table id="tbl-2">
        <thead><tr><th>Текст</th><th>Выполнено</th></tr></thead>
        <tbody>
          <tr key="row1" vl="k1">
            <td>Пункт 1</td>
            <td class="a-ready"><span class="checkbox-on"></span></td>
          </tr>
        </tbody>
      </table>
    </body></html>
    """
    out = parse_html(sample)
    assert out["status_plan"] == 0
    assert out["selects"]["IdEmpStaff"] == [{"value": "42", "selected": True, "text": "Доцент"}]
    assert out["tree"][0]["vl"] == "k1"
    assert out["tables"][0]["id"] == "tbl-2"
    row = out["tables"][0]["rows"][0]
    assert row["key"] == "row1"
    assert row["cells"][0]["text"] == "Пункт 1"
    assert row["cells"][1]["checked"] is True


def test_dump_xlsx_skips_blank_rows_and_trailing_empty_cells(tmp_path: Path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Load"
    ws.append(["Дисциплина", "Часы", None])
    ws.append([None, None, None])
    ws.append(["МО", 36, None])
    xlsx = tmp_path / "load.xlsx"
    wb.save(xlsx)

    out = dump_xlsx(xlsx)
    assert out["file"] == "load.xlsx"
    assert out["sheets"]["Load"] == [
        {"row": 1, "values": ["Дисциплина", "Часы"]},
        {"row": 3, "values": ["МО", 36]},
    ]


def test_rating_simulator_summary_and_editable_submit_target():
    with BsuSimulatorServer() as sim:
        out = parse_html(sim._render_rating_html())

    table = out["tables"][2]
    assert (table["a"], table["b"]) == ("9001", "2")
    cell = table["rows"][0]["cells"][4]
    assert (cell["key"], cell["unit"], cell["price"], cell["special"]) == (
        "3.1.1", "Да/Нет", "10", "bool",
    )
    assert "special" not in table["rows"][1]["cells"][4]

    rating = out["rating"]
    assert rating["id_emp"] == "9001"
    assert rating["rate_uch_year"] == "0.50"
    assert rating["rate_status"] == "0"
    assert rating["grand_total"] == "18"
    assert rating["section_totals"] == {"0": "0", "1": "15", "2": "3", "4": "0", "3": "0"}
    sections = rating["sections"]
    assert [section["b"] for section in sections] == ["0", "1", "2", "4", "3"]
    assert sections[0]["section_status"] == "0"
    assert sections[0]["submit"] == {"table": "0", "status": "1", "user": "teacher"}
    assert sections[0]["locked"] is False
    assert sections[1]["items"][0] == {
        "code": "1.1", "key": "2.1.1", "title": "Статьи в рецензируемых научных журналах",
        "unit": "Кол-во публикаций", "price": "15", "special": "", "editable": True,
        "value": "1", "points": "15", "anno": "Demo Journal 2026",
    }
    assert sections[2]["items"][0]["special"] == "bool"


def test_rating_simulator_submission_locks_only_its_section():
    with BsuSimulatorServer() as sim:
        assert sim._handle_rating_status({"table": "0", "status": "1", "user": "teacher"})["Status"] == "OK"
        rating = parse_html(sim._render_rating_html())["rating"]

    assert rating["rate_status"] == "1"
    locked, editable = rating["sections"][:2]
    assert locked["section_status"] == "1"
    assert locked["status_text"] == "На утверждении (статус 1)"
    assert locked["submit"] is None
    assert locked["locked"] is True
    assert len(locked["items"]) == 5
    assert all(item["editable"] is False for item in locked["items"])
    assert editable["locked"] is False
    assert editable["submit"] == {"table": "1", "status": "1", "user": "teacher"}


def test_rating_portal_without_outer_status_matches_events_by_section():
    html = """
    <div class="pts-event" b="4">
      <div class="text"><span st="yellow"></span> На <b>утверждении</b></div>
      <div class="pts-event-list"><span table="4">History</span></div>
      <div class="pts-event-tabs"><span table="4" status="1">History</span></div>
    </div>
    <div b="0" class="pts-event">
      <div class="pts-event-list"><span user="teacher" status="1" table="0">Submit</span></div>
    </div>
    <table a='demo' b='0' class='grid table-pts'><tr>
      <td key="label">4.3</td><td>Short title</td>
      <td class="value pp-edit" key="1.4.3" tt="Full title" unit="programs" price="20">2</td>
      <td tt="Points">40</td><td><pre>A &amp; B</pre></td>
    </tr></table>
    <table a="demo" b="4" class="table-pts"><tr>
      <td>15</td><td>Events</td><td class="pp-no-edit" key="4.15.1">1</td><td>5</td><td></td>
    </tr></table>
    """
    assert _extract_id_emp(html) == "demo"
    editable, locked = parse_html(html)["rating"]["sections"]
    assert editable["b"] == "0" and editable["section_status"] is None
    assert editable["submit"] == {"table": "0", "status": "1", "user": "teacher"}
    assert editable["locked"] is False
    assert editable["items"] == [{
        "code": "4.3", "key": "1.4.3", "title": "Full title", "unit": "programs",
        "price": "20", "special": "", "editable": True, "value": "2", "points": "40",
        "anno": "A & B",
    }]
    assert locked["b"] == "4" and locked["section_status"] is None
    assert locked["submit"] is None
    assert locked["status_text"] == "На утверждении"
    assert locked["locked"] is True
    assert locked["items"][0]["editable"] is False


@pytest.mark.parametrize("editable, submit, locked", [
    (True, False, False),
    (False, True, False),
    (False, False, True),
])
def test_rating_lock_depends_on_any_editable_item_or_submit(editable, submit, locked):
    value_class = "pp-edit" if editable else "pp-no-edit"
    control = '<span table="2" status="1" user="teacher">Submit</span>' if submit else ""
    html = f"""
    <table class="table-pts" b="2">
      <tr><td class="pp-no-edit" key="3.1.1">1</td></tr>
      <tr><td class="{value_class}" key="3.2.1">0</td></tr>
    </table>
    <div class="pts-event" b="2" status="0"><div class="pts-event-list">{control}</div></div>
    """
    section = parse_html(html)["rating"]["sections"][0]
    assert [item["editable"] for item in section["items"]] == [False, editable]
    assert (section["submit"] is not None) is submit
    assert section["locked"] is locked


def test_rating_rate_only_page_has_no_employee_id():
    html = '<span id="RateUchYear" status="0">0.25</span>'
    rating = parse_html(html)["rating"]
    assert rating["rate_uch_year"] == "0.25"
    assert rating["sections"] == []
    with pytest.raises(RuntimeError, match="Could not locate IdEmp"):
        _extract_id_emp(html)


def test_non_rating_pages_and_optional_attributes():
    with BsuSimulatorServer() as sim:
        assert parse_html(sim._render_personal_plan_html("9101"))["rating"] is None
        assert parse_html(sim._render_card_one_html("9101"))["rating"] is None
    out = parse_html('<table><tr><th key="x" unit="" price="2" special="bool">Label</th><td>1</td></tr></table>')
    assert out["rating"] is None
    table = out["tables"][0]
    assert "a" not in table and "b" not in table
    header, value = table["rows"][0]["cells"]
    assert (header["key"], header["unit"], header["price"], header["special"]) == ("x", "", "2", "bool")
    assert "key" not in value


@pytest.mark.parametrize("value_class", ["pp-edit", "pp-no-edit", ""])
def test_rating_keyed_value_survives_unkeyed_noneditable_points(value_class):
    html = f"""
    <table class="table-pts" b="0"><tr>
      <td>4.3</td><td>Program</td><td class="pp-no-edit">units</td>
      <td class="{value_class}" key="1.4.3" tt="Syllabus" price="20">2</td>
      <td class="pp-no-edit">40</td><td class="pp-no-edit">Demo</td>
    </tr></table>
    """
    section, = parse_html(html)["rating"]["sections"]
    item, = section["items"]
    assert (item["key"], item["value"], item["points"], item["anno"]) == ("1.4.3", "2", "40", "Demo")
    assert item["editable"] == (value_class == "pp-edit")
    assert item["title"] == "Syllabus" and item["price"] == "20"
