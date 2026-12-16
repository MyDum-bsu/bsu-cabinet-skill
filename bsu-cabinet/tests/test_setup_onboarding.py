"""Offline setup, installer, and public source guide checks."""

import json
import os
import re
import socket
import stat
import subprocess
import sys
import threading
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urlencode

import pytest

from bsu_cabinet import auth, creds, onboarding
from bsu_cabinet.simulator import BsuSimulatorServer

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs/bsu-cabinet"
SKILL = ROOT / ".agents/skills/bsu-cabinet"
LOGIN = {"login": "demo_teacher", "password": "demo_pass"}


@pytest.fixture
def wizard(tmp_path, monkeypatch):
    monkeypatch.setenv("BSU_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(creds, "STATE_DIR", tmp_path)
    monkeypatch.setattr(creds, "LOGIN_FILE", tmp_path / "login")
    backend = Mock()
    backend.get_password.return_value = LOGIN["password"]
    monkeypatch.setattr(creds, "_system_keyring", lambda: backend)
    with BsuSimulatorServer() as portal, onboarding.SetupServer() as server:
        monkeypatch.setenv("BSU_BASE_URL", portal.url)
        assert server.server_address == ("127.0.0.1", server.server_port)
        thread = threading.Thread(target=server.serve)
        thread.start()

        def request(data=None, host=None, status=200):
            conn = HTTPConnection(*server.server_address, timeout=5)
            headers = {"Content-Type": "application/x-www-form-urlencoded"}
            if host is not None:
                headers["Host"] = host
            try:
                conn.request(
                    "GET" if data is None else "POST",
                    "/",
                    None if data is None else urlencode(data),
                    headers,
                )
                response = conn.getresponse()
                body = response.read().decode()
                assert response.status == status
                if status == 200:
                    assert response.getheader("Cache-Control") == "no-store"
                    assert "frame-ancestors 'none'" in response.getheader(
                        "Content-Security-Policy"
                    )
                assert all(value not in body for value in LOGIN.values())
                return body
            finally:
                conn.close()

        try:
            yield request, server, backend, portal, thread
        finally:
            if thread.is_alive():
                server.done = True
                with socket.create_connection(server.server_address):
                    pass
                thread.join(5)


def token(body):
    return re.search(r'name="csrf" value="([\w-]{43})"', body)[1]


def test_host_and_csrf(wizard):
    request, server, backend, portal, _ = wizard
    page = request(host=f"localhost:{server.server_port}")
    assert "http://" not in page and "https://" not in page
    valid = token(page)
    for host in ("", "localhost", "127.0.0.1:0", f"evil.test:{server.server_port}"):
        request(host=host, status=403)
        request(dict(LOGIN, csrf=valid), host=host, status=403)
    request(LOGIN, status=403)
    request(dict(LOGIN, csrf="invalid"), status=403)
    backend.set_password.assert_not_called()
    assert not portal.request_log()


def test_sms_login_and_replay(wizard, capsys):
    request, _, backend, portal, thread = wizard
    creds.LOGIN_FILE.write_text("old")
    creds.LOGIN_FILE.chmod(0o644)
    initial = dict(LOGIN, csrf=token(request()))
    sms = request(initial)
    backend.set_password.assert_called_once_with(
        creds.SERVICE, LOGIN["login"], LOGIN["password"]
    )
    assert creds.stored_login() == LOGIN["login"]
    assert stat.S_IMODE(creds.LOGIN_FILE.stat().st_mode) == 0o600
    assert "Код из SMS" in sms
    request(initial, status=403)
    request({"code": "4242"}, status=403)
    error = request({"csrf": token(sms), "code": "１２３４"})
    assert "ровно четыре" in error
    assert [r["path"] for r in portal.request_log()] == ["/Login", "/Login"]
    retry = request({"csrf": token(error), "code": "0000"})
    assert "0000" not in retry and "не подтверждён" in retry
    success = request({"csrf": token(retry), "code": "4242"})
    assert (
        "Сессия активна!" in success
        and "4242" not in success
        and "<form" not in success
    )
    thread.join(2)
    assert not thread.is_alive()
    assert auth.check_session()["authenticated"]
    assert not any(capsys.readouterr())


def test_redacts_errors(wizard, monkeypatch):
    request, _, backend, portal, _ = wizard
    backend.set_password.side_effect = RuntimeError(LOGIN)
    error = request(dict(LOGIN, csrf=token(request())))
    assert "хранилище" in error
    assert not portal.request_log()
    backend.set_password.side_effect = None
    monkeypatch.setattr(auth, "start_sms_http", Mock(side_effect=RuntimeError(LOGIN)))
    error = request(dict(LOGIN, csrf=token(error)))
    assert "Не удалось войти" in error
    monkeypatch.setattr(
        auth, "start_sms_http", lambda: {"status": "GO", "authenticated": False}
    )
    assert "Не удалось войти" in request(dict(LOGIN, csrf=token(error)))


def test_cli_timeout(monkeypatch, capsys):
    monkeypatch.setattr(onboarding, "IDLE_SECONDS", 0.05)
    browser = Mock()
    monkeypatch.setattr(onboarding.webbrowser, "open", browser)
    assert auth.main(["setup", "--port", "0", "--no-browser"]) == 1
    browser.assert_not_called()
    out = capsys.readouterr().out
    assert re.search(r"http://127\.0\.0\.1:[1-9]\d+/", out)
    assert "истекло" in out


def test_terminal_creds(monkeypatch):
    assert "bsu-" + "browser setup" not in Path(creds.__file__).read_text()
    save = Mock()
    monkeypatch.setattr(creds, "save_credentials", save)
    monkeypatch.setattr(creds.getpass, "getpass", lambda _: LOGIN["password"])
    assert auth.main(["creds", LOGIN["login"]]) == 0
    save.assert_called_once_with(LOGIN["login"], LOGIN["password"])


def test_installer(tmp_path):
    script = tmp_path / "install.sh"
    script.write_bytes((ROOT / "install.sh").read_bytes())
    script.chmod(0o755)
    subprocess.run(["bash", "-n", script], check=True)
    home = tmp_path / "test home"
    bin_dir = home / ".local/bin"
    skills = home / ".agents/skills"
    login = home / ".bsu-cabinet/login"
    source = tmp_path / ".agents/skills/bsu-cabinet"
    for path in (bin_dir, skills, login.parent, source, tmp_path / "bsu-cabinet"):
        path.mkdir(parents=True)
    login.write_text("unchanged")
    legacy = [bin_dir / ("bsu-" + name) for name in ("browser", "cabinet")]
    legacy.extend(
        skills / ("bsu-cabinet-" + name)
        for name in ("login", "individual-plan", "lesson-card")
    )
    for path in legacy:
        path.symlink_to(login)
    uv = bin_dir / "uv"
    uv.write_text("""#!/bin/bash
set -eu
[[ $1 == sync && $PWD == */bsu-cabinet ]]
mkdir -p .venv/bin
printf '%s\\n' '#!/bin/bash' '[[ $1 == check ]] && exit "$CHECK"' > .venv/bin/bsu-auth
chmod +x .venv/bin/bsu-auth
touch .venv/bin/bsu-{http,dump,public}
""")
    uv.chmod(0o755)
    env = dict(os.environ, HOME=str(home), PATH=f"{bin_dir}:/usr/bin:/bin", CHECK="1")

    public = bin_dir / "bsu-public"
    public.write_text("keep")
    conflict = subprocess.run(
        [script], check=False, env=env, capture_output=True, text=True
    )
    assert conflict.returncode == 1 and str(public) in conflict.stderr
    assert not public.is_symlink() and public.read_text() == "keep"
    assert not (tmp_path / "bsu-cabinet/.venv").exists()
    assert all(path.is_symlink() for path in legacy)
    public.unlink()

    assert (
        subprocess.check_output([script], env=env, text=True)
        .strip()
        .endswith("bsu-auth setup")
    )
    assert all(not path.is_symlink() for path in legacy)
    legacy[0].write_text("keep")
    legacy[2].mkdir()
    env["CHECK"] = "0"
    assert "Сессия активна!" in subprocess.check_output([script], env=env, text=True)
    assert login.read_text() == "unchanged"
    assert legacy[0].read_text() == "keep" and legacy[2].is_dir()
    assert (skills / "bsu-cabinet").resolve() == source
    for name in ("bsu-auth", "bsu-dump", "bsu-http", "bsu-public"):
        link = bin_dir / name
        assert link.is_symlink()
        assert link.resolve(strict=True) == tmp_path / "bsu-cabinet/.venv/bin" / name


@pytest.mark.parametrize("filename", ["cabinet-map.md", "public-sources.md"])
def test_skill_mirrors(filename):
    guide = (DOCS / filename).read_bytes()
    assert guide and guide == (SKILL / filename).read_bytes()


def test_no_retired_workflows():
    retired = re.compile(rb"mo-cabinet\s+card-plan|row_to_plan_fields", re.IGNORECASE)
    for tree in (ROOT / "docs", ROOT / ".agents"):
        for path in tree.rglob("*"):
            if path.is_file():
                assert not retired.search(path.read_bytes()), path.relative_to(ROOT)
    lessons = (DOCS / "lesson-card-guide.md").read_text()
    for term in (
        "bsu-public schedule-index",
        "bsu-public schedule-find",
        "explicitDates",
        "--exceptions",
        "exception-collision",
        "ordinal",
    ):
        assert term in lessons
    assert "bsu-dump xlsx" in (DOCS / "individual-plan-guide.md").read_text()


def test_documented_entry_points():
    skill = (SKILL / "SKILL.md").read_text()
    for text in (
        skill,
        (DOCS / "runbook.md").read_text(),
        (ROOT / "README.md").read_text(),
    ):
        for name in (
            "bsu-auth",
            "bsu-http",
            "bsu-dump",
            "bsu-public",
            "public-sources.md",
        ):
            assert name in text
    for path in (
        SKILL / "cabinet-map.md",
        SKILL / "public-sources.md",
        DOCS / "individual-plan-guide.md",
        DOCS / "lesson-card-guide.md",
    ):
        assert f"({os.path.relpath(path, SKILL)})" in skill
    for term in ("BSU_STATE_DIR", "cache/public/", "Git", "--no-cache"):
        assert term in skill


@pytest.fixture(scope="module")
def inventory():
    cli = Path(sys.executable).with_name("bsu-public")
    doc = json.loads(subprocess.check_output([cli, "sources"]))
    assert doc["schema"] == "bsu.sources/1" and doc["status"] == "ok"
    data = doc["data"]
    sources = {entry["id"]: entry for entry in data["sources"]}
    assert len(sources) == len(data["sources"])
    assert {entry["category"] for entry in sources.values()} == {
        "schedules",
        "elib",
        "curricula",
        "calendar",
        "regulations",
        "departments",
    }
    guide = (DOCS / "public-sources.md").read_text()
    for entry in sources.values():
        for field in ("url", "access", "verified_on"):
            assert entry[field] and entry[field] in guide
        assert (
            entry["id"]
            and entry["title"]
            and entry["command_hint"]
            and entry["disposition"]
        )
    return guide, sources, data["departments"]


def check_details(guide, entry, *terms):
    details = " ".join((entry["title"], entry["command_hint"], entry["disposition"]))
    for term in terms:
        assert term in guide
        assert term in details, entry["id"]


def test_schedules_and_browser_routes(inventory):
    guide, sources, _ = inventory
    drive = sources["drive"]
    assert drive["category"] == "schedules" and drive["access"] == "cli_automated"
    assert (
        drive["url"]
        == "https://drive.google.com/drive/folders/1VBpxem-8KE3CBgEG5l0AI9PGAuojAl_P"
    )
    check_details(
        guide,
        drive,
        "1–4",
        "HTTP 200",
        "bsu-public schedule-index",
        "bsu-public schedule-find",
    )

    routes = {
        "bells": ("schedules", "main/students/schedules"),
        "courses": ("curricula", "main/students/content"),
        "semester": ("calendar", "main/education/process"),
        "directory": ("departments", "departments"),
    }
    for key, (category, path) in routes.items():
        entry = sources[key]
        assert entry["category"] == category and entry["access"] == "browser_only_tls"
        assert entry["url"] == f"https://fpmi.bsu.by/ru/{path}"
        for term in ("GlobalSign RSA OV SSL CA 2018", "AIA", "TLS", "браузер"):
            assert term in guide and term in entry["disposition"]

    check_details(
        guide,
        sources["bells"],
        "Магистратура",
        "рус./англ.",
        "звонки",
        "2026–2027",
        "08:15–09:40",
        "09:50–11:15",
        "11:25–12:50",
        "13:15–14:40",
        "14:50–16:15",
        "16:25–17:50",
        "18:10–19:35",
        "19:45–21:10",
    )


def test_elib_communities_and_curricula(inventory):
    guide, sources, _ = inventory
    elib = sources["elib"]
    assert elib["category"] == "elib" and elib["access"] == "cli_automated"
    assert elib["url"] == "https://elib.bsu.by"
    check_details(
        guide,
        elib,
        "DSpace 6 JSPUI",
        "Keep-Alive",
        "1,5 с",
        "кэш",
        "bsu-public elib-search",
        "--author",
        "--year",
        "--type",
        "bsu-public elib-item",
        "--extract-pdf",
    )

    communities = {
        "fpmi": 84,
        "fpmi-edu": 6627,
        "fpmi-pub": 6614,
        "fpmi-mag": 151317,
        "fpmi-practice": 326654,
        "fpmi-gek": 327855,
        "niippmi": 18851,
    }
    specialties = {
        "6639": "Прикладная математика",
        "6640": "Информатика",
        "6644": "Прикладная информатика",
        "6645": "Кибербезопасность",
    }
    for key in (*communities, *specialties):
        entry = sources[key]
        handle = f"123456789/{communities.get(key, key)}"
        url = f"https://elib.bsu.by/handle/{handle}"
        assert entry["url"] == url and entry["access"] == "cli_automated"
        assert "HTTP 200" in entry["disposition"]
        (row,) = [line for line in guide.splitlines() if f"({url})" in line]
        assert entry["title"] in row
        if key in communities:
            assert entry["category"] == "elib" and f"`{key}`" in row
            assert (
                f"bsu-public elib-search --community {key} --query"
                in entry["command_hint"]
            )
        else:
            assert (
                entry["category"] == "curricula" and entry["title"] == specialties[key]
            )
            assert (
                f"bsu-public elib-search --community {handle} --query"
                in entry["command_hint"]
            )
            assert entry["command_hint"] in row


def test_calendar_and_regulations(inventory):
    guide, sources, _ = inventory
    check_details(
        guide,
        sources["semester"],
        "Кураторский час 01.09.2026",
        "не определяет границы семестра или чётность недели",
        "сессий и каникул",
        "одним вопросом",
        "--from",
        "--to",
        "--even-week-start",
    )

    rules = sources["rules"]
    assert (
        rules["category"] == "regulations" and rules["access"] == "manual_disposition"
    )
    assert rules["url"] == "https://bsu.by/" and rules["verified_on"] == "2026-12-16"
    check_details(
        guide,
        rules,
        "https://bsu.by/employee/",
        "https://elib.bsu.by/handle/123456789/208133",
        'bsu-public elib-search --query "индивидуальный план преподавателя"',
        "ШТ",
        "cabinet-map.md",
        "individual-plan-guide.md",
        "price/unit",
        "/RatingPTS/DataInput",
        "bsu-dump html",
        "HTTP 200",
        "HTTP 404",
        "приказ ректора",
        "на портале БГУ",
        "запросите PDF у преподавателя",
    )
    for path in ("main.aspx?guid=3491", "upload/infocenter/99-od_28022025.pdf"):
        url = f"https://bsu.by/{path}"
        assert url in rules["disposition"]
        assert any(url in line and "HTTP 404" in line for line in guide.splitlines())


def test_department_navigation_and_freetext(inventory):
    guide, sources, departments = inventory
    for term in (
        "https://bsu.by/structure/faculties/",
        "https://edufpmi.bsu.by",
        "Moodle",
    ):
        assert term in guide and term in sources["directory"]["disposition"]
    assert (
        "полнотекстовый поиск" in guide and "нет отдельного фасета `publisher`" in guide
    )
    assert "поле `publisher` через `bsu-public elib-item <handle>`" in guide
    expected = {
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
    directory = "https://fpmi.bsu.by/ru/departments"
    assert len(departments) == len({d["id"] for d in departments}) == 11
    assert {d["short_code"] for d in departments} == expected.keys()
    for dept in departments:
        code = dept["short_code"]
        name = f"Кафедра {expected[code]}"
        query = f'bsu-public elib-search --community fpmi --query "{name}"'
        assert dept["name"] == name and dept["directory_url"] == directory
        assert (
            dept["access"] == "browser_only_tls" and dept["elib_freetext_hint"] == query
        )
        steps = " ".join(dept["navigation_steps"])
        assert directory in steps and "браузере" in steps and name in steps
        for term in (
            "AIA",
            "TLS",
            "Поиск по тексту",
            "фильтра publisher нет",
            "Сверьте publisher через bsu-public elib-item",
        ):
            assert term in dept["disposition"]
        (row,) = [line for line in guide.splitlines() if line.startswith(f"| {code} |")]
        assert f"[{name}]({directory})" in row and query in row
