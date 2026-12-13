"""Tests for bsu-dump HTML and XLSX parsers."""

from __future__ import annotations

from pathlib import Path

import openpyxl

from bsu_cabinet.dump import dump_xlsx, parse_html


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
