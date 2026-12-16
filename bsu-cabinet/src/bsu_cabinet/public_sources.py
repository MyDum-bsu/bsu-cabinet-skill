"""Offline public source inventory. Verification dates refer to the source audit."""

from .schedule import FPMI_SCHEDULE_FOLDER_URL
from .schema import STATUS_OK, envelope

ELIB = "https://elib.bsu.by"
COMMUNITIES = {
    "fpmi": ("123456789/84", "Факультет прикладной математики и информатики"),
    "fpmi-edu": ("123456789/6627", "Учебные материалы ФПМИ (программы, ЭУМК, УМК)"),
    "fpmi-pub": ("123456789/6614", "Научные публикации ФПМИ"),
    "fpmi-mag": ("123456789/151317", "Программы магистратуры ФПМИ"),
    "fpmi-practice": ("123456789/326654", "Программы практики ФПМИ"),
    "fpmi-gek": ("123456789/327855", "Программы государственных экзаменов ФПМИ"),
    "niippmi": ("123456789/18851", "НИИ прикладных проблем математики и информатики БГУ"),
}
_CURRICULA = {
    "6639": "Прикладная математика",
    "6640": "Информатика",
    "6644": "Прикладная информатика",
    "6645": "Кибербезопасность",
}
_DIRECTORY = "https://fpmi.bsu.by/ru/departments"
_DEPARTMENTS = {
    "БМИ": "биомедицинской информатики",
    "ВМ": "вычислительной математики",
    "ДМА": "дискретной математики и алгоритмики",
    "ИСУ": "информационных систем управления",
    "КТС": "компьютерных технологий и систем",
    "ММАД": "математического моделирования и анализа данных",
    "МОУ": "математических основ управления",
    "МСС": "многопроцессорных систем и сетей",
    "ТВиМС": "теории вероятностей и математической статистики",
    "ТП": "технологий программирования",
    "ФМиИС": "фундаментальной математики и интеллектуальных систем",
}
_BROWSER = "browser_only_tls"
_CLI = "cli_automated"
_TLS = (
    "Сервер не присылает промежуточный сертификат GlobalSign RSA OV SSL CA 2018. "
    "Откройте в браузере с AIA. Проверка TLS в CLI обязательна."
)
_PUBLISHER = (
    "Поиск по тексту. Отдельного фильтра publisher нет. "
    "Сверьте publisher через bsu-public elib-item <handle>."
)
_TASKS = {
    "КАР": "schedule-find для дат и групп, затем elib-search и elib-item --extract-pdf для тем.",
    "Рейтинг ППС (Anno)": "Найдите публикацию через elib-search и возьмите url из elib-item.",
    "ИП и семестр": "Сверьте ШТ, календарь ФПМИ и действующие нормы до расчёта.",
}


def _source(key, category, title, url, access, hint, disposition):
    return {
        "id": key,
        "category": category,
        "title": title,
        "url": url,
        "access": access,
        "command_hint": hint,
        "verified_on": "2026-12-16",
        "disposition": disposition,
    }


def _department(code, name):
    title = f"Кафедра {name}"
    return {
        "id": f"fpmi-{code}",
        "short_code": code,
        "name": title,
        "directory_url": _DIRECTORY,
        "access": _BROWSER,
        "navigation_steps": [f"Откройте {_DIRECTORY} в браузере.", f"Выберите «{title}» ({code})."],
        "elib_freetext_hint": f'bsu-public elib-search --community fpmi --query "{title}"',
        "disposition": ("В расписании также встречается код ВчМ. " if code == "ВМ" else "")
        + _PUBLISHER
        + " "
        + _TLS,
    }


def sources_document() -> dict:
    sources = [
        _source(
            "drive",
            "schedules",
            "Бакалавриат ФПМИ, курсы 1–4",
            FPMI_SCHEDULE_FOLDER_URL,
            _CLI,
            "bsu-public schedule-index → bsu-public schedule-find",
            "HTTP 200, книги XLSX.",
        ),
        _source(
            "bells",
            "schedules",
            "Магистратура (рус./англ.) и звонки",
            "https://fpmi.bsu.by/ru/main/students/schedules",
            _BROWSER,
            "Откройте расписание в браузере. Время по книгам 2026–2027 — "
            "08:15–09:40, 09:50–11:15, 11:25–12:50, 13:15–14:40, "
            "14:50–16:15, 16:25–17:50, 18:10–19:35, 19:45–21:10.",
            _TLS,
        ),
        _source(
            "elib",
            "elib",
            "Электронная библиотека БГУ",
            ELIB,
            _CLI,
            'bsu-public elib-search --community fpmi --author "<автор>" --year 2024 --type syllabus'
            " → bsu-public elib-item <handle> --extract-pdf",
            "HTTP 200, DSpace 6 JSPUI. Keep-Alive, пауза 1,5 с и локальный кэш.",
        ),
        _source(
            "courses",
            "curricula",
            "Каталог дисциплин ФПМИ",
            "https://fpmi.bsu.by/ru/main/students/content",
            _BROWSER,
            "Откройте дисциплину в браузере и сверьте с программой в ЭБ.",
            _TLS,
        ),
        _source(
            "semester",
            "calendar",
            "Сроки обучения, сессий и каникул",
            "https://fpmi.bsu.by/ru/main/education/process",
            _BROWSER,
            "Возьмите --from и --to из графика. Если график недоступен, одним вопросом "
            "уточните у преподавателя недостающие --from, --to и --even-week-start.",
            "Кураторский час 01.09.2026 г. не определяет границы семестра или чётность недели. " + _TLS,
        ),
        _source(
            "rules",
            "regulations",
            "Нормы времени, ИП и рейтинг ППС",
            "https://bsu.by/",
            "manual_disposition",
            'bsu-public elib-search --query "индивидуальный план преподавателя" → '
            "https://elib.bsu.by/handle/123456789/208133. Для расчёта сверьте ШТ, "
            "cabinet-map.md, individual-plan-guide.md и price/unit из /RatingPTS/DataInput "
            "через bsu-dump html.",
            "Портал, https://bsu.by/employee/ и публикация доступны (HTTP 200). "
            "https://bsu.by/main.aspx?guid=3491 и https://bsu.by/upload/infocenter/99-od_28022025.pdf "
            "вернули HTTP 404. Стабильная публичная ссылка на актуальный приказ и положение "
            "не найдена. Для нестандартной нормы найдите приказ ректора на портале БГУ "
            "в браузере или запросите PDF у преподавателя.",
        ),
        _source(
            "directory",
            "departments",
            "Кафедры ФПМИ",
            _DIRECTORY,
            _BROWSER,
            "Выберите кафедру по коду из книги 3–4 курса. " + _PUBLISHER,
            "https://bsu.by/structure/faculties/ доступен (HTTP 200). Страницы кафедр и "
            "https://edufpmi.bsu.by (Moodle, нужна авторизация) вне списка разрешённых "
            "адресов CLI. " + _TLS,
        ),
    ]
    for alias, (handle, title) in COMMUNITIES.items():
        sources.append(
            _source(
                alias,
                "elib",
                title,
                f"{ELIB}/handle/{handle}",
                _CLI,
                f'bsu-public elib-search --community {alias} --query "<тема>"',
                "Сообщество ЭБ БГУ, HTTP 200.",
            )
        )
    for number, title in _CURRICULA.items():
        handle = f"123456789/{number}"
        sources.append(
            _source(
                number,
                "curricula",
                title,
                f"{ELIB}/handle/{handle}",
                _CLI,
                f'bsu-public elib-search --community {handle} --query "программа"',
                "Планы и программы специальности, HTTP 200.",
            )
        )
    return envelope(
        "bsu.sources/1",
        STATUS_OK,
        {
            "sources": sources,
            "tasks": _TASKS,
            "departments": [_department(k, v) for k, v in _DEPARTMENTS.items()],
        },
    )


def sources_markdown(data: dict) -> str:
    rows = ["| Источник | Доступ | Действие | Проверка |", "|---|---|---|---|"]
    for s in data["sources"]:
        rows.append(
            f"| [{s['title']}]({s['url']}) | {s['access']} | {s['command_hint']} "
            f"| {s['verified_on']} — {s['disposition']} |"
        )
    rows.extend(["", "| Код | Кафедра | Поиск по тексту |", "|---|---|---|"])
    for d in data["departments"]:
        rows.append(
            f"| {d['short_code']} | [{d['name']}]({d['directory_url']}) | `{d['elib_freetext_hint']}` |"
        )
    rows.extend(["", "| Задача | До обращения к преподавателю |", "|---|---|"])
    rows.extend(f"| {k} | {v} |" for k, v in data["tasks"].items())
    return "\n".join(rows)
