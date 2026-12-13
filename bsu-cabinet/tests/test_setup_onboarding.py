"""Offline browser protocol and v0.1 migration checks."""

import os
import re
import socket
import stat
import subprocess
import threading
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urlencode

import pytest

from bsu_cabinet import auth, creds, onboarding
from bsu_cabinet.simulator import BsuSimulatorServer

ROOT = Path(__file__).resolve().parents[2]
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
touch .venv/bin/bsu-{http,dump}
""")
    uv.chmod(0o755)
    env = dict(os.environ, HOME=str(home), PATH=f"{bin_dir}:/usr/bin:/bin", CHECK="1")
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
    for name in ("bsu-auth", "bsu-dump", "bsu-http"):
        assert (bin_dir / name).resolve() == tmp_path / "bsu-cabinet/.venv/bin" / name
