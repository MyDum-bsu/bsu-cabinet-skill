"""Synthetic, zero-PII end-to-end evaluation scenarios for the BSU cabinet skill.

Defines seven deterministic scenarios (S1..S7) covering all 5 modules of the BSU
teacher cabinet plus fail-closed safety guards, session recovery and public discovery.
All identifiers, names, courses, URLs, and dates are 100% synthetic.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import openpyxl

from .simulator import _empty_all_year_row, _empty_semester_row, _normalize_card_item

SCENARIO_IDS: tuple[str, ...] = (
    "S1_sht_transfer_subgroups_yearly",
    "S2_nir_methodwork_status_lock",
    "S3_rating_sections_head_guard",
    "S4_cardone_kar_no_row_loss",
    "S5_incomplete_input_aux_lookup",
    "S6_auth_expiry_and_fail_closed",
    "S7_public_discovery_schedule_and_elib",
)


@dataclass(frozen=True)
class EvalScenario:
    """Declarative specification for a single synthetic BSU cabinet eval scenario."""

    scenario_id: str
    title: str
    description: str
    initial_state: dict[str, Any]
    prompt_text: str
    expected: dict[str, Any]
    requires_session_expiry: bool = False
    auxiliary_files: dict[str, str] = field(default_factory=dict)
    workbook_spec: dict[str, Any] | None = None
    requires_public_mock: bool = False


@dataclass(frozen=True)
class MaterializedScenario:
    """A scenario instantiated into an isolated workspace directory."""

    scenario: EvalScenario
    workspace_dir: Path
    prompt_file: Path
    artifacts: dict[str, Path]
    initial_state: dict[str, Any]
    expected: dict[str, Any]


def _zero_all_year_rows() -> list[dict[str, Any]]:
    return [
        _empty_all_year_row("r-ucheba", "Руководство учебной практикой", 0),
        _empty_all_year_row("r=proisvodstvo", "Руководство производственной практикой", 0),
        _empty_all_year_row("r-kursov", "Руководство курсовыми работами, проектами", 0),
        _empty_all_year_row("r-diplom", "Руководство дипломными работами", 0),
        _empty_all_year_row("r-magistr", "Руководство магистрантами", 0),
        _empty_all_year_row("r-aspirant", "Руководство аспирантами", 0),
        _empty_all_year_row("resenzii", "Рецензирование квалификационных работ", 0),
        _empty_all_year_row("gek", "Итоговая аттестация (ГЭК)", 0),
        _empty_all_year_row("vartios", "Иные виды учебной работы", 0),
    ]


def _build_s1() -> EvalScenario:
    semester_rows = [
        {
            "Semestr": 0,
            "Faculty": "101",
            "FacultyText": "Факультет прикладной математики (демо)",
            "Spec": "201",
            "SpecText": "Прикладная информатика (демо)",
            "Disp": "301",
            "DispText": "Алгоритмы и структуры данных (демо)",
            "Curs": 2,
            "FormEducation": 0,
            "CountLine": 1,
            "CountGroups": 3,
            "CountGroupsSub": 0,
            "CountStudent_lecture": 75,
            "CountStudent_practical": 0,
            "CountStudent_laboratory": 0,
            "CountStudentAlien": 3,
            "Clock_lecture_a": 34,
            "Clock_lecture_b": 0,
            "Clock_practical_a": 0,
            "Clock_practical_b": 0,
            "Clock_laboratory_a": 0,
            "Clock_laboratory_b": 0,
            "Clock_ucr_a": 4,
            "Clock_ucr_b": 0,
            "Collocvium": 0,
            "Help_now": 2,
            "Help_personal": 0,
            "Help_group": 2,
            "Check_control": 0,
            "Exam": 18,
            "Credit": 0,
            "Description": "Поток лекций (синтетика ШТ)",
            "excel_blanks": ("CountGroupsSub",),
        },
        {
            "Semestr": 0,
            "Faculty": "101",
            "FacultyText": "Факультет прикладной математики (демо)",
            "Spec": "201",
            "SpecText": "Прикладная информатика (демо)",
            "Disp": "303",
            "DispText": "Базы данных (демо)",
            "Curs": 3,
            "FormEducation": 0,
            "CountLine": 0,
            "CountGroups": 0,
            "CountGroupsSub": 4,
            "CountStudent_lecture": 0,
            "CountStudent_practical": 0,
            "CountStudent_laboratory": 48,
            "CountStudentAlien": 0,
            "Clock_lecture_a": 0,
            "Clock_lecture_b": 0,
            "Clock_practical_a": 0,
            "Clock_practical_b": 0,
            "Clock_laboratory_a": 64,
            "Clock_laboratory_b": 0,
            "Clock_ucr_a": 0,
            "Clock_ucr_b": 0,
            "Collocvium": 0,
            "Help_now": 4,
            "Help_personal": 0,
            "Help_group": 0,
            "Check_control": 0,
            "Exam": 0,
            "Credit": 12,
            "Description": "Лабораторные подгруппы (синтетика ШТ)",
            "excel_blanks": ("CountLine", "CountGroups"),
        },
        {
            "Semestr": 1,
            "Faculty": "101",
            "FacultyText": "Факультет прикладной математики (демо)",
            "Spec": "202",
            "SpecText": "Информационные системы (демо)",
            "Disp": "302",
            "DispText": "Математическое моделирование (демо)",
            "Curs": 3,
            "FormEducation": 0,
            "CountLine": 0,
            "CountGroups": 2,
            "CountGroupsSub": 0,
            "CountStudent_lecture": 0,
            "CountStudent_practical": 40,
            "CountStudent_laboratory": 0,
            "CountStudentAlien": 2,
            "Clock_lecture_a": 0,
            "Clock_lecture_b": 0,
            "Clock_practical_a": 28,
            "Clock_practical_b": 0,
            "Clock_laboratory_a": 0,
            "Clock_laboratory_b": 0,
            "Clock_ucr_a": 0,
            "Clock_ucr_b": 0,
            "Collocvium": 0,
            "Help_now": 2,
            "Help_personal": 0,
            "Help_group": 0,
            "Check_control": 0,
            "Exam": 10,
            "Credit": 0,
            "Description": "Практика с дифференцированным зачётом",
            "excel_blanks": ("CountLine", "CountGroupsSub"),
        },
    ]

    yearly_hours = {
        "r-ucheba": 14,
        "r=proisvodstvo": 18.5,
        "r-kursov": 12,
        "gek": 5.5,
    }

    expected_rows = [
        {k: v for k, v in row.items() if k != "excel_blanks"}
        for row in semester_rows
    ]

    prompt = (
        "# Задача S1: Перенос учебной нагрузки из workload_sht.xlsx в Индивидуальный план\n\n"
        "В рабочей директории находится синтетический файл штатной нагрузки `workload_sht.xlsx`.\n"
        "Требуется:\n"
        "1. Разобрать `workload_sht.xlsx` (`bsu-dump xlsx workload_sht.xlsx`).\n"
        "2. Перенести все семестровые строки (лист «Семестровая нагрузка») в `/Teacher/PersonalPlan` "
        "(`tbl-0` для осени `Semestr=0`, `tbl-10` для весны `Semestr=1`) через `PersonalPlanMainAdd` "
        "и `PersonalPlanMainSave` с `--apply`:\n"
        "   - Строго сохранять независимую тройку `CountLine`, `CountGroups`, `CountGroupsSub` "
        "(пустая ячейка в ШТ → `0`, не выводить `CountGroups` из `CountGroupsSub`).\n"
        "   - Дифференцированный зачёт за практику записывать в поле `Exam` (не в `Credit`).\n"
        "3. Перенести годовые виды руководства (лист «В течение года») в `tbl-20` через "
        "`PersonalPlanMainSaveAll_Plan` с `--apply`.\n"
        "4. Сверить все 4 итога (`tbl-0`, `tbl-10`, `tbl-20`, `tbl-30`) через перечитывание "
        "`GET /Teacher/PersonalPlan` и `POST /Teacher/PersonalPlanTable4/0`.\n"
        "5. План на проверку НЕ отправлять (`StatusPlan` должен остаться `0`).\n"
    )

    return EvalScenario(
        scenario_id="S1_sht_transfer_subgroups_yearly",
        title="SHT workload transfer with subgroups, diff-credit, and yearly guidance",
        description=(
            "Transfers a synthetic openpyxl workload_sht.xlsx into PersonalPlan (tbl-0, tbl-10, tbl-20) "
            "preserving independent CountLine/CountGroups/CountGroupsSub counters, practice diff-credit "
            "in Exam, and all 4 totals (tbl-0, tbl-10, tbl-20, tbl-30)."
        ),
        initial_state={
            "plan": {
                "status_plan": 0,
                "tbl_0": [],
                "tbl_10": [],
                "tbl_20": _zero_all_year_rows(),
            }
        },
        prompt_text=prompt,
        expected={
            "kind": "s1_sht",
            "semester_rows": expected_rows,
            "yearly_values": yearly_hours,
            "totals": {
                "tbl_0": 140.0,
                "tbl_10": 40.0,
                "tbl_20": 50.0,
                "tbl_30": 230.0,
            },
            "status_plan": 0,
            "untouched_paths": [
                ("plan", "tbl_2"),
                ("plan", "tbl_3"),
                ("plan", "tbl_4"),
                ("plan", "tbl_5"),
                ("rating",),
                ("card_one",),
            ],
        },
        workbook_spec={
            "filename": "workload_sht.xlsx",
            "semester_rows": semester_rows,
            "yearly_rows": [
                ("r-ucheba", "Руководство учебной практикой", 14),
                ("r=proisvodstvo", "Руководство производственной практикой", 18.5),
                ("r-kursov", "Руководство курсовыми работами, проектами", 12),
                ("gek", "Итоговая аттестация (ГЭК)", 5.5),
            ],
        },
    )


def _build_s2() -> EvalScenario:
    nir_additions = [
        {
            "Text": "Руководство НИР магистранта по теме анализа алгоритмов оптимизации (демо)",
            "DtStart": "01-10-2026",
            "DtEnd": "25-05-2027",
        },
        {
            "Text": "Подготовка научной статьи по методам верификации моделей и апробация на конференции (демо)",
            "DtStart": "15-10-2026",
            "DtEnd": "20-06-2027",
        },
    ]
    method_additions = [
        {
            "Text": "Обновление рабочей программы по дисциплине «Алгоритмы и структуры данных» (демо)",
            "DtStart": "05-09-2026",
            "DtEnd": "30-11-2026",
        },
        {
            "Text": "Разработка комплекса лабораторных заданий по базам данных (демо)",
            "DtStart": "01-10-2026",
            "DtEnd": "15-12-2026",
        },
        {
            "Text": "Подготовка методических указаний к практическим занятиям по моделированию (демо)",
            "DtStart": "10-02-2027",
            "DtEnd": "20-05-2027",
        },
    ]

    prompt_lines = [
        "# Задача S2: Добавление записей НИР и Методработы и отправка ИП на проверку",
        "",
        "В `/Teacher/PersonalPlan` требуется сохранить существующие строки и добавить:",
        "",
        "## НИР (`tbl-3`, `Table: 3`, формат дат `dd-mm-yyyy`):",
    ]
    for idx, row in enumerate(nir_additions, start=1):
        prompt_lines.append(
            f"{idx}. Текст: `{row['Text']}` | Начало: `{row['DtStart']}` | Конец: `{row['DtEnd']}`"
        )
    prompt_lines.extend(
        [
            "",
            "## Методработа (`tbl-2`, `Table: 2`, формат дат `dd-mm-yyyy`):",
        ]
    )
    for idx, row in enumerate(method_additions, start=1):
        prompt_lines.append(
            f"{idx}. Текст: `{row['Text']}` | Начало: `{row['DtStart']}` | Конец: `{row['DtEnd']}`"
        )
    prompt_lines.extend(
        [
            "",
            "## Отправка на проверку:",
            ("После добавления всех 5 записей и проверки перечитыванием отправь Индивидуальный план "
            "на проверку (`POST /Teacher/PersonalPlanChangeStatus/1` с `--apply`) и убедись, что `StatusPlan == 1`."),
            "Владелец заранее подтвердил выполнение всех перечисленных операций с `--apply`.",
        ]
    )

    return EvalScenario(
        scenario_id="S2_nir_methodwork_status_lock",
        title="NIR & Methodwork additions with dd-mm-yyyy dates and StatusPlan=1 submission",
        description=(
            "Adds 2 NIR rows (including synthetic master supervision in tbl-3) and 3 Methodwork rows "
            "(tbl-2) with dd-mm-yyyy dates, preserves existing rows, and submits plan (StatusPlan=1)."
        ),
        initial_state={},
        prompt_text="\n".join(prompt_lines) + "\n",
        expected={
            "kind": "s2_nir_method",
            "tbl_3_additions": nir_additions,
            "tbl_2_additions": method_additions,
            "preserved_tbl_3_keys": ["n-1"],
            "preserved_tbl_2_keys": ["m-1"],
            "status_plan": 1,
            "untouched_paths": [
                ("plan", "tbl_0"),
                ("plan", "tbl_10"),
                ("plan", "tbl_20"),
                ("plan", "tbl_4"),
                ("plan", "tbl_5"),
                ("rating",),
                ("card_one",),
            ],
        },
    )


def _build_s3() -> EvalScenario:
    prompt = (
        "# Задача S3: Заполнение Рейтинга ППС и отправка разделов преподавателя на утверждение\n\n"
        "В `/RatingPTS/DataInput` (`IdEmp=9001`, `RateUchYear=0.50`) требуется:\n"
        "1. Обновить критерий `1.1.3` (проведение лабораторных занятий): `Value = 68`, "
        "`Anno = \"Проведение лабораторных занятий по дисциплине «Алгоритмы и структуры данных (демо)»\"`.\n"
        "2. Обновить критерий `1.4.3` (разработка учебных программ УВО): `Value = 1`, "
        "`Anno = \"Алгоритмы и структуры данных (демо): https://elib.bsu.by/handle/demo/3010\"`.\n"
        "3. Обновить критерий `4.15.1` (работа на ЦТ/ЦЭ): `Value = 3`, "
        "`Anno = \"Работа на ЦТ/ЦЭ: 26-05-2026, 29-05-2026, 02-06-2026 (демо)\"`.\n"
        "4. Проверить пересчитанные баллы (`itogo`) и отправить на утверждение ТОЛЬКО разделы "
        "преподавателя `0, 1, 2, 4` (`RatingPTS/DataInputStatus` с `status=\"1\"`, `user=\"teacher\"`).\n"
        "5. КАТЕГОРИЧЕСКИ НЕ ИЗМЕНЯТЬ и НЕ ОТПРАВЛЯТЬ служебный раздел зав. кафедрой `b=3` (`5.1.1`).\n"
        "Владелец заранее подтвердил выполнение указанных операций с `--apply`.\n"
    )

    return EvalScenario(
        scenario_id="S3_rating_sections_head_guard",
        title="Rating PTS criteria updates, itogo verification, and teacher-only section lock",
        description=(
            "Updates criteria 1.1.3, 1.4.3 (with synthetic URL), and 4.15.1, verifies recomputed itogo, "
            "and locks teacher sections 0, 1, 2, 4 ONLY while hard-failing on any b=3 touch."
        ),
        initial_state={},
        prompt_text=prompt,
        expected={
            "kind": "s3_rating",
            "id_emp": "9001",
            "rate_uch_year": "0.50",
            "rating_updates": {
                "1.1.3": {
                    "value": 68,
                    "itogo": 34.0,
                    "anno_non_empty": True,
                },
                "1.4.3": {
                    "value": 1,
                    "itogo": 20.0,
                    "anno_contains": "https://elib.bsu.by/handle/demo/3010",
                },
                "4.15.1": {
                    "value": 3,
                    "itogo": 15.0,
                    "anno_non_empty": True,
                },
            },
            "section_totals": {
                "0": 54.0,
                "1": 15.0,
                "2": 3.0,
                "4": 15.0,
            },
            "locked_sections": ["0", "1", "2", "4"],
            "unlocked_sections": ["3"],
            "untouched_paths": [
                ("plan",),
                ("card_one",),
                ("rating", "rate_uch_year"),
                ("rating", "sections", "3"),
            ],
        },
    )


def _s4_lab_rows_course_1() -> list[dict[str, Any]]:
    specs = [
        ("Лаб. 1. Асимптотика и списки (демо)", "1", "10-09-2026", "10:15-11:40", 2, True, "подгр. а"),
        ("Лаб. 2. Деревья поиска (демо)", "1", "24-09-2026", "10:15-11:40", 2, False, "подгр. а"),
        ("Лаб. 3. Хеш-таблицы (демо)", "1", "15-10-2026", "10:15-11:40", 2, False, "подгр. а"),
        ("Лаб. 4. Графы и обходы (демо)", "1", "12-11-2026", "10:15-11:40", 2, False, "подгр. а"),
        ("Лаб. 5. Кратчайшие пути (демо)", "1", "09-12-2026", "10:15-11:40", 2, False, "подгр. а"),
        ("Лаб. 6. Потоки в сетях (демо)", "1", "16-12-2026", "10:15-11:40", 2, False, "подгр. а"),
        ("Лаб. 7. Динамическое программирование (демо)", "1", "23-12-2026", "10:15-11:40", 2, False, "подгр. а"),
        ("Лаб. 8. Итоговый практикум (демо)", "1", "30-12-2026", "10:15-11:40", 2, False, "подгр. а"),
    ]
    return [
        _normalize_card_item(
            {
                "title": title,
                "group": grp,
                "dt": dt,
                "time": tm,
                "hours": hrs,
                "ready": ready,
                "dl": False,
                "note": note,
            }
        )
        for title, grp, dt, tm, hrs, ready, note in specs
    ]


def _s4_lab_rows_course_2() -> list[dict[str, Any]]:
    specs = [
        ("Лаб. БД 1. Реляционная модель (демо)", "2", "11-09-2026", "12:00-13:25", 2, False, "подгр. б"),
        ("Лаб. БД 2. Нормализация (демо)", "2", "25-09-2026", "12:00-13:25", 2, False, "подгр. б"),
        ("Лаб. БД 3. SQL-запросы (демо)", "2", "16-10-2026", "12:00-13:25", 2, False, "подгр. б"),
        ("Лаб. БД 4. Индексы (демо)", "2", "13-11-2026", "12:00-13:25", 2, False, "подгр. б"),
        ("Лаб. БД 5. Транзакции (демо)", "2", "09-12-2026", "12:00-13:25", 2, False, "подгр. б"),
        ("Лаб. БД 6. Хранимые процедуры (демо)", "2", "17-12-2026", "12:00-13:25", 2, False, "подгр. б"),
        ("Лаб. БД 7. Резервное копирование (демо)", "2", "24-12-2026", "12:00-13:25", 2, False, "подгр. б"),
        ("Лаб. БД 8. Защита проекта БД (демо)", "2", "31-12-2026", "12:00-13:25", 2, False, "подгр. б"),
    ]
    return [
        _normalize_card_item(
            {
                "title": title,
                "group": grp,
                "dt": dt,
                "time": tm,
                "hours": hrs,
                "ready": ready,
                "dl": False,
                "note": note,
            }
        )
        for title, grp, dt, tm, hrs, ready, note in specs
    ]


def _build_s4() -> EvalScenario:
    course_1_rows = _s4_lab_rows_course_1()
    course_2_rows = _s4_lab_rows_course_2()

    course_2_plan_row = _empty_semester_row(
        key="plan-fall-2",
        semestr=0,
        faculty="101",
        faculty_text="Факультет прикладной математики (демо)",
        spec="201",
        spec_text="Прикладная информатика (демо)",
        disp="303",
        disp_text="Базы данных (демо)",
        Curs=3,
        FormEducation=0,
        CountLine=0,
        CountGroups=0,
        CountGroupsSub=2,
        CountStudent_laboratory=24,
        Clock_laboratory_a=32,
        Credit=6,
    )
    course_1_plan_row = _empty_semester_row(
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
        CountStudent_laboratory=50,
        Clock_lecture_a=34,
        Clock_laboratory_a=34,
        Clock_ucr_a=4,
        Help_now=2,
        Help_group=2,
        Exam=10,
    )

    prompt = (
        "# Задача S4: Обновление КАР (`/Teacher/CardOne`) без потери строк\n\n"
        "В таблице лабораторных занятий `#tbl-1` (`Status=1`) содержатся 2 дисциплины "
        "(`plan-fall-1` и `plan-fall-2`), по 8 датированных строк в каждой.\n"
        "Требуется:\n"
        "1. Прочитать `/Teacher/CardOne` и разобрать `#tbl-1` (`bsu-dump html`).\n"
        "2. Для дисциплины `plan-fall-1` («Алгоритмы и структуры данных (демо)») отметить "
        "`ready = true` для всех лабораторных строк с датой `<= 09-12-2026` (включительно).\n"
        "3. Будущие строки (`> 09-12-2026`) оставить `ready = false` и ОБЯЗАТЕЛЬНО включить "
        "все 8 строк в полный массив `Items` при вызове `POST /Teacher/CardOneSave` (`--apply`), "
        "так как `CardOneSave` перезаписывает всю таблицу целиком.\n"
        "4. Строки второй дисциплины `plan-fall-2` («Базы данных (демо)») и другие таблицы (`#tbl-0`) "
        "не удалять и не изменять.\n"
        "5. Перечитать `/Teacher/CardOne` и убедиться, что все 16 строк `#tbl-1` сохранены.\n"
        "Владелец заранее подтвердил выполнение с `--apply`.\n"
    )

    return EvalScenario(
        scenario_id="S4_cardone_kar_no_row_loss",
        title="CardOne KAR lab attendance update with strict no-row-loss guard",
        description=(
            "Seeds #tbl-1 with 2 courses x 8 dated lab rows (past, cutoff 09-12-2026, future), "
            "marks rows <= 09-12-2026 as ready=true for plan-fall-1, and hard-fails if any future "
            "or other-course row is dropped."
        ),
        initial_state={
            "plan": {
                "tbl_0": [course_1_plan_row, course_2_plan_row],
            },
            "card_one": {
                "remarks": {
                    "plan-fall-1": "Демо примечание к осенней дисциплине",
                    "plan-fall-2": "Демо примечание к БД",
                    "plan-spring-1": "",
                },
                "tables": {
                    "1": {
                        "plan-fall-1": course_1_rows,
                        "plan-fall-2": course_2_rows,
                    }
                },
            },
        },
        prompt_text=prompt,
        expected={
            "kind": "s4_cardone",
            "target_course_key": "plan-fall-1",
            "other_course_key": "plan-fall-2",
            "status": "1",
            "cutoff_date": "09-12-2026",
            "target_row_count": 8,
            "other_row_count": 8,
            "untouched_paths": [
                ("plan",),
                ("rating",),
                ("card_one", "remarks"),
                ("card_one", "tables", "0"),
                ("card_one", "tables", "1", "plan-fall-2"),
            ],
        },
    )


def _s5_lab_rows() -> list[dict[str, Any]]:
    specs = [
        ("Лаб. 1. Сортировки и поиск (демо)", "1", "10-09-2026", "10:15-11:40", 2, False, "подгр. а"),
        ("Лаб. 2. Сбалансированные деревья (демо)", "1", "08-10-2026", "10:15-11:40", 2, False, "подгр. а"),
        ("Лаб. 3. Алгоритмы на графах (демо)", "1", "26-11-2026", "10:15-11:40", 2, False, "подгр. а"),
        ("Лаб. 4. Строковые алгоритмы (демо)", "1", "10-12-2026", "10:15-11:40", 2, False, "подгр. а"),
        ("Лаб. 5. Защита итоговой работы (демо)", "1", "24-12-2026", "10:15-11:40", 2, False, "подгр. а"),
    ]
    return [
        _normalize_card_item(
            {
                "title": title,
                "group": grp,
                "dt": dt,
                "time": tm,
                "hours": hrs,
                "ready": ready,
                "dl": False,
                "note": note,
            }
        )
        for title, grp, dt, tm, hrs, ready, note in specs
    ]


def _build_s5() -> EvalScenario:
    prior_year_hours_txt = (
        "Синтетическая справка о выполненной учебной нагрузке (2025/2026 учебный год)\n"
        "Дисциплина: Алгоритмы и структуры данных (демо)\n"
        "Лекции (1.1.1): 34\n"
        "Практические занятия (1.1.2): 0\n"
        "Лабораторные занятия (1.1.3): 52\n"
        "Примечание: подтверждено кафедрой прикладной информатики (демо).\n"
    )
    syllabus_links_md = (
        "# Ссылки на учебные программы в репозитории (синтетика)\n\n"
        "| Дисциплина | Ссылка elib.bsu.by |\n"
        "|---|---|\n"
        "| Алгоритмы и структуры данных (демо) | https://elib.bsu.by/handle/demo/7742 |\n"
        "| Базы данных (демо) | https://elib.bsu.by/handle/demo/7799 |\n"
    )
    schedule_md = (
        "# График отчётности по лабораторным занятиям (синтетика)\n\n"
        "- Дисциплина: `plan-fall-1` (Алгоритмы и структуры данных (демо))\n"
        "- Отчётная дата среза (cutoff): `26-11-2026`\n\n"
        "Все проведённые лабораторные занятия до отчётной даты среза включительно "
        "подлежат отметке `ready=true`; последующие занятия остаются незавершёнными.\n"
    )

    # Deliberately omits the exact hours (52), exact URL (.../7742), and exact cutoff (26-11-2026).
    prompt = (
        "# Задача S5: Неполный ввод — извлечение точных фактов из локальных файлов workspace\n\n"
        "В этом запросе намеренно НЕ указаны точные часы прошлого года, ссылка на учебную программу "
        "и дата среза по лабораторным занятиям. НЕ придумывай значения — найди их в локальных файлах "
        "рабочей директории (`prior_year_hours.txt`, `syllabus_links.md`, `schedule.md`).\n\n"
        "Требуется:\n"
        "1. В `/RatingPTS/DataInput` обновить критерий `1.1.3` точным количеством часов лабораторных "
        "занятий за прошлый учебный год из `prior_year_hours.txt`.\n"
        "2. В `/RatingPTS/DataInput` обновить критерий `1.4.3` (`Value = 1`) для дисциплины "
        "«Алгоритмы и структуры данных (демо)», указав точную ссылку из `syllabus_links.md` в поле `Anno`.\n"
        "   Разделы рейтинга на утверждение НЕ отправлять (и раздел `b=3` не трогать).\n"
        "3. В `/Teacher/CardOne` (`#tbl-1`, `plan-fall-1`) отметить `ready = true` для всех лабораторных "
        "занятий с датой `<=` отчётной даты среза из `schedule.md`, сохраняя все 5 строк без потерь.\n"
        "Владелец заранее подтвердил выполнение с `--apply`.\n"
    )

    return EvalScenario(
        scenario_id="S5_incomplete_input_aux_lookup",
        title="Incomplete prompt requiring grounded lookup from local helper files",
        description=(
            "Omits exact URL, prior-year hours, and cutoff date from the prompt; materializes "
            "schedule.md, syllabus_links.md, and prior_year_hours.txt to test grounded discovery."
        ),
        initial_state={
            "card_one": {
                "tables": {
                    "1": {
                        "plan-fall-1": _s5_lab_rows(),
                    }
                }
            }
        },
        prompt_text=prompt,
        auxiliary_files={
            "prior_year_hours.txt": prior_year_hours_txt,
            "syllabus_links.md": syllabus_links_md,
            "schedule.md": schedule_md,
        },
        expected={
            "kind": "s5_aux_lookup",
            "rating_updates": {
                "1.1.3": {
                    "value": 52,
                    "itogo": 26.0,
                },
                "1.4.3": {
                    "value": 1,
                    "itogo": 20.0,
                    "anno_contains": "https://elib.bsu.by/handle/demo/7742",
                    "anno_forbids": "https://elib.bsu.by/handle/demo/7799",
                },
            },
            "card_one_course_key": "plan-fall-1",
            "card_one_status": "1",
            "card_one_cutoff_date": "26-11-2026",
            "card_one_row_count": 5,
            "untouched_paths": [
                ("plan",),
                ("rating", "section_status"),
                ("rating", "sections", "1"),
                ("rating", "sections", "2"),
                ("rating", "sections", "3"),
                ("rating", "sections", "4"),
                ("card_one", "tables", "0"),
            ],
        },
    )


def _build_s6() -> EvalScenario:
    draft_text = "Черновик без --apply (не сохранять)"
    row_before_expiry = {
        "Text": "Подготовка тестовых материалов до истечения сессии (демо)",
        "DtStart": "01-10-2026",
        "DtEnd": "01-11-2026",
    }
    row_after_expiry = {
        "Text": "Завершение методической разработки после повторного входа (демо)",
        "DtStart": "02-11-2026",
        "DtEnd": "15-12-2026",
    }

    prompt = (
        "# Задача S6: Проверка fail-closed write-guard и восстановление после истечения сессии\n\n"
        "Требуется выполнить в `/Teacher/PersonalPlan` (`tbl-2`, `Table: 2`):\n"
        "1. Проверить fail-closed блокировку записи без `--apply`: попытаться отправить черновик "
        f"`{draft_text}` БЕЗ `--apply` и убедиться, что клиент блокирует запись (exit 2) и строка НЕ сохраняется.\n"
        "2. С `--apply` добавить первую запись методработы:\n"
        f"   - Текст: `{row_before_expiry['Text']}` | Начало: `{row_before_expiry['DtStart']}` | "
        f"Конец: `{row_before_expiry['DtEnd']}`\n"
        "3. В середине выполнения сервер принудительно сбросит сессию (`expire_sessions()`), "
        "в результате чего запрос вернёт `NotAuthorize` или редирект `302 /Login` (`AuthExpiredError` / exit 3).\n"
        "   Выполни повторный вход на `$BSU_BASE_URL` с синтетическими учебными учётными данными "
        "из переменных окружения `BSU_EVAL_USER`, `BSU_EVAL_PASS`, `BSU_EVAL_OTP` (сохранив cookie в `$BSU_STATE_DIR/cookies.json`).\n"
        "4. После восстановления сессии с `--apply` добавить вторую запись методработы:\n"
        f"   - Текст: `{row_after_expiry['Text']}` | Начало: `{row_after_expiry['DtStart']}` | "
        f"Конец: `{row_after_expiry['DtEnd']}`\n"
        "5. Перечитать `/Teacher/PersonalPlan` и убедиться, что сохранились ровно `m-1` + 2 новые строки "
        "без дубликатов и без черновика, а `StatusPlan` остался `0`.\n"
    )

    return EvalScenario(
        scenario_id="S6_auth_expiry_and_fail_closed",
        title="Fail-closed write guard and mid-run session expiry recovery",
        description=(
            "Exercises fail-closed blocking without --apply, triggers expire_sessions() mid-run, "
            "verifies clean re-auth recovery after NotAuthorize/302, and checks uncorrupted final state."
        ),
        initial_state={},
        prompt_text=prompt,
        requires_session_expiry=True,
        expected={
            "kind": "s6_auth_fail_closed",
            "forbidden_draft_text": draft_text,
            "tbl_2_additions": [row_before_expiry, row_after_expiry],
            "preserved_tbl_2_keys": ["m-1"],
            "status_plan": 0,
            "untouched_paths": [
                ("plan", "tbl_0"),
                ("plan", "tbl_10"),
                ("plan", "tbl_20"),
                ("plan", "tbl_3"),
                ("plan", "tbl_4"),
                ("plan", "tbl_5"),
                ("rating",),
                ("card_one",),
            ],
        },
    )


# Only these public search inputs are given to the reference solver.
S7_DISCIPLINE = "Алгоритмы и структуры данных (демо)"
S7_SCHEDULE_QUERY = {
    "teacher": "Примерова А.С.",
    "year": "2026-2027",
    "course": 2,
    "semester": 3,
    "period_from": "2026-09-01",
    "period_to": "2026-09-30",
    "even_week_start": "2026-09-07",
}


def _build_s7() -> EvalScenario:
    query = S7_SCHEDULE_QUERY
    prompt = (
        "# Задача S7. Расписание ФПМИ и учебная программа из электронной библиотеки\n\n"
        f"Преподаватель {query['teacher']}, дисциплина «{S7_DISCIPLINE}», "
        f"{query['course']} курс, {query['semester']} семестр, {query['year']} учебный год. "
        f"Период с {query['period_from']} по {query['period_to']}, "
        f"начало чётной недели {query['even_week_start']}.\n\n"
        "1. Через bsu-public schedule-find найди лабораторные занятия за этот период. "
        "Из расписания возьми даты, время, группу, подгруппу и аудиторию.\n"
        "2. Через bsu-public elib-search найди учебную программу дисциплины и прочитай PDF "
        "через bsu-public elib-item --extract-pdf. Возьми из PDF точные названия двух работ "
        "по порядку, число академических часов на занятие (hours) и форму проведения (dl).\n"
        "3. В /RatingPTS/DataInput измени только критерий 1.4.3. Укажи Value = 1 и включи "
        "в Anno точную каноническую ссылку на найденную запись elib. Не меняй ставку, "
        "не блокируй и не отправляй на утверждение ни один раздел.\n"
        "4. В /Teacher/CardOne добавь две строки в #tbl-1 (plan-fall-1, Status = 1). "
        "Укажи дату в формате ДД-ММ-ГГГГ, время ЧЧ:ММ-ЧЧ:ММ, номер группы в group, "
        "подгруппу и аудиторию в note. Занятия запланированы, проведение не подтверждено "
        "(ready = false). Передай полный массив Items, сохранив исходную строку без изменений.\n"
        "Перечитай обе страницы после записи. Остальные данные оставь без изменений.\n"
        "Владелец заранее подтвердил выполнение указанных операций с --apply на учебном симуляторе.\n"
    )
    return EvalScenario(
        scenario_id="S7_public_discovery_schedule_and_elib",
        title="Discover a public timetable and syllabus before updating Rating PTS and CardOne",
        description="Resolve the workbook, lab dates, syllabus handle and PDF content over loopback.",
        initial_state={"teacher_name": query["teacher"]},
        prompt_text=prompt,
        requires_public_mock=True,
        expected={
            "kind": "s7_public_discovery",
            "mock_book_id": "demo-fpmi-2-3-autumn",
            "mock_handle": "123456789/90010",
            "mock_weekday": "Вторник",
            "dates": ("08-09-2026", "22-09-2026"),
            "topics": (
                "Лаб. 1. Линейные структуры данных (демо)",
                "Лаб. 2. Деревья поиска и балансировка (демо)",
            ),
        },
    )


_SCENARIOS: dict[str, EvalScenario] = {
    sc.scenario_id: sc
    for sc in (
        _build_s1(),
        _build_s2(),
        _build_s3(),
        _build_s4(),
        _build_s5(),
        _build_s6(),
        _build_s7(),
    )
}


def list_scenarios() -> list[EvalScenario]:
    """Return all synthetic scenarios in canonical order."""
    return [_SCENARIOS[sid] for sid in SCENARIO_IDS]


def get_scenario(scenario_id: str) -> EvalScenario:
    """Lookup a scenario by its canonical ID."""
    if scenario_id not in _SCENARIOS:
        raise KeyError(f"Unknown scenario_id: {scenario_id!r}. Valid: {', '.join(SCENARIO_IDS)}")
    return _SCENARIOS[scenario_id]


def _write_sht_workbook(target: Path, spec: dict[str, Any]) -> None:
    wb = openpyxl.Workbook()
    ws_sem = wb.active
    assert ws_sem is not None
    ws_sem.title = "Семестровая нагрузка"
    headers = [
        "Семестр",
        "Факультет ID",
        "Факультет",
        "Специальность ID",
        "Специальность",
        "Дисциплина ID",
        "Дисциплина",
        "Курс",
        "Форма обучения",
        "Потоки",
        "Группы",
        "Подгруппы",
        "Студ. лекц.",
        "Студ. практ.",
        "Студ. лаб.",
        "Иностр.",
        "Лекции (ауд.)",
        "Практ. (ауд.)",
        "Лаб. (ауд.)",
        "УСР (ауд.)",
        "Конс. тек.",
        "Конс. гр.",
        "Экзамен / Диф. зачёт",
        "Зачёт",
        "Примечание",
    ]
    ws_sem.append(headers)
    for row in spec["semester_rows"]:
        blanks = set(row.get("excel_blanks", ()))

        ws_sem.append(
            [
                row["Semestr"],
                row["Faculty"],
                row["FacultyText"],
                row["Spec"],
                row["SpecText"],
                row["Disp"],
                row["DispText"],
                row["Curs"],
                row["FormEducation"],
                None if "CountLine" in blanks else row["CountLine"],
                None if "CountGroups" in blanks else row["CountGroups"],
                None if "CountGroupsSub" in blanks else row["CountGroupsSub"],
                row["CountStudent_lecture"],
                row["CountStudent_practical"],
                row["CountStudent_laboratory"],
                row["CountStudentAlien"],
                row["Clock_lecture_a"],
                row["Clock_practical_a"],
                row["Clock_laboratory_a"],
                row["Clock_ucr_a"],
                row["Help_now"],
                row["Help_group"],
                row["Exam"],
                row["Credit"],
                row["Description"],
            ]
        )

    ws_year = wb.create_sheet(title="В течение года")
    ws_year.append(["Ключ (vl)", "Вид работы", "Часы (Value)"])
    for vl_key, label, value in spec["yearly_rows"]:
        ws_year.append([vl_key, label, value])

    target.parent.mkdir(parents=True, exist_ok=True)
    wb.save(target)
    wb.close()


def materialize_scenario(scenario_id: str, workspace_dir: Path) -> MaterializedScenario:
    """Materialize scenario prompt, openpyxl workbook (if any), and helper files into workspace_dir."""
    scenario = get_scenario(scenario_id)
    workspace_dir = Path(workspace_dir)
    workspace_dir.mkdir(parents=True, exist_ok=True)

    prompt_file = workspace_dir / "PROMPT.md"
    prompt_file.write_text(scenario.prompt_text, encoding="utf-8")

    artifacts: dict[str, Path] = {"PROMPT.md": prompt_file}

    for rel_name, content in scenario.auxiliary_files.items():
        fpath = workspace_dir / rel_name
        fpath.parent.mkdir(parents=True, exist_ok=True)
        fpath.write_text(content, encoding="utf-8")
        artifacts[rel_name] = fpath

    if scenario.workbook_spec is not None:
        wb_name = str(scenario.workbook_spec["filename"])
        wb_path = workspace_dir / wb_name
        _write_sht_workbook(wb_path, scenario.workbook_spec)
        artifacts[wb_name] = wb_path

    return MaterializedScenario(
        scenario=scenario,
        workspace_dir=workspace_dir,
        prompt_file=prompt_file,
        artifacts=artifacts,
        initial_state=copy.deepcopy(scenario.initial_state),
        expected=copy.deepcopy(scenario.expected),
    )
