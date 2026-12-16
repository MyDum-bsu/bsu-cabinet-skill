"""Tests for bsu-auth and bsu-http fail-closed guard, cookie storage, and read-back."""

from __future__ import annotations

import http.server
import io
import json
import os
import stat
import sys
import threading
from pathlib import Path
from typing import ClassVar

import pytest

from bsu_cabinet import auth, http_client


class _FakeCabinetHandler(http.server.BaseHTTPRequestHandler):
    log_requests: ClassVar[list[tuple[str, str, bytes]]] = []
    auth_ok: ClassVar[bool] = True
    not_authorize: ClassVar[bool] = False

    def log_message(self, format: str, *args) -> None:
        return

    def do_GET(self) -> None:
        self.log_requests.append(("GET", self.path, b""))
        if not self.auth_ok and self.path != "/Login":
            self.send_response(302)
            self.send_header("Location", "/Login")
            self.end_headers()
            return
        body = f"<html><body>page:{self.path}</body></html>".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Set-Cookie", "ASP.NET_SessionId=fake123; Path=/; HttpOnly")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        self.log_requests.append(("POST", self.path, raw))
        if self.not_authorize:
            body = json.dumps("NotAuthorize").encode()
        else:
            body = json.dumps({"Status": "OK", "Title": "ok", "obj": {"Key": "k1"}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture()
def fake_server():
    _FakeCabinetHandler.log_requests = []
    _FakeCabinetHandler.auth_ok = True
    _FakeCabinetHandler.not_authorize = False
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeCabinetHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{port}", _FakeCabinetHandler
    finally:
        srv.shutdown()
        srv.server_close()


def test_save_cookies_chmod_600(tmp_path: Path):
    cookie_file = tmp_path / "cookies.json"
    auth.save_cookies([{"name": "ASP.NET_SessionId", "value": "abc", "domain": "127.0.0.1"}], cookie_file)
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(cookie_file).st_mode) == 0o600
    jar = auth.load_cookie_jar(cookie_file)
    assert len(jar) == 1


@pytest.mark.parametrize(
    "action",
    [
        "Teacher/PersonalPlanSaveTable",
        "Teacher/PersonalPlanMainAdd",
        "Teacher/PersonalPlanMainSave",
        "Teacher/PersonalPlanChangeStatus/1",
        "Teacher/CardOneSave",
        "Teacher/UnknownEndpoint",
    ],
)
def test_mutating_post_blocked_without_apply(tmp_path: Path, fake_server, action: str):
    base_url, handler = fake_server
    client = http_client.BsuHttpClient(cookie_file=tmp_path / "cookies.json", base_url=base_url)
    with pytest.raises(http_client.WriteBlockedError):
        client.post(action, {"Key": "1"})
    assert handler.log_requests == []


def test_readonly_post_allowed_without_apply(tmp_path: Path, fake_server):
    base_url, handler = fake_server
    client = http_client.BsuHttpClient(cookie_file=tmp_path / "cookies.json", base_url=base_url)
    res = client.post("Teacher/PersonalPlanTable4/0", {})
    assert res["mutating"] is False
    assert res["response"]["Status"] == "OK"
    assert len(handler.log_requests) == 1


def test_mutating_post_with_apply_does_mandatory_readback_and_audit(tmp_path: Path, fake_server, monkeypatch):
    monkeypatch.setenv("BSU_STATE_DIR", str(tmp_path))
    base_url, handler = fake_server
    client = http_client.BsuHttpClient(cookie_file=tmp_path / "cookies.json", base_url=base_url)
    res = client.post("Teacher/PersonalPlanSaveTable", {"Table": 2, "Oper": "add", "Text": "x"}, apply=True)
    assert res["mutating"] is True
    assert res["verify_get"]["status"] == 200
    assert res["verify_get"]["path"] == "/Teacher/PersonalPlan"
    assert [m for m, _, _ in handler.log_requests] == ["POST", "GET"]
    audit = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(audit) == 1
    assert json.loads(audit[0])["action"] == "Teacher/PersonalPlanSaveTable"
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(tmp_path / "audit.jsonl").st_mode) == 0o600


def test_not_authorize_raises_auth_expired(tmp_path: Path, fake_server):
    base_url, handler = fake_server
    handler.not_authorize = True
    client = http_client.BsuHttpClient(cookie_file=tmp_path / "cookies.json", base_url=base_url)
    with pytest.raises(http_client.AuthExpiredError):
        client.post("Teacher/PersonalPlanTable4/0", {})


def test_redirect_to_login_raises_auth_expired(tmp_path: Path, fake_server):
    base_url, handler = fake_server
    handler.auth_ok = False
    client = http_client.BsuHttpClient(cookie_file=tmp_path / "cookies.json", base_url=base_url)
    with pytest.raises(http_client.AuthExpiredError):
        client.get("/Teacher/PersonalPlan")


def test_rating_default_verify_path_and_error_access_detection():
    assert http_client.default_verify_path("RatingPTS/DataInputSave") == "/RatingPTS/DataInput"
    assert http_client.default_verify_path("RatingPTS/DataInputStatus") == "/RatingPTS/DataInput"
    assert http_client.default_verify_path("Teacher/CardOneSave") == "/Teacher/CardOne"
    assert http_client._is_auth_expired_path("/ErrorAccess") is True
    assert http_client._is_auth_expired_path("/TimeOut/ErrorTimeOut") is True
    assert http_client._is_auth_expired_path("/PersonalCabinet") is False


def test_redirected_utf8_payload(monkeypatch):
    text = '{"план":"тест"}'
    for stream in (io.StringIO(text), io.TextIOWrapper(io.BytesIO(text.encode()), encoding="cp1252")):
        monkeypatch.setattr(sys, "stdin", stream)
        assert http_client._load_payload(None, "-") == {"план": "тест"}


@pytest.mark.parametrize("raw", [b"\xff\xfe", b'{"Text":"\xff"}', b'{"incomplete":'])
def test_invalid_payload_blocks_post(raw, tmp_path, fake_server, monkeypatch, capsys):
    base_url, handler = fake_server
    monkeypatch.setenv("BSU_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("BSU_BASE_URL", base_url)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw), encoding="cp1252"))
    assert http_client.main(["post", "RatingPTS/DataInputSave", "--data-file", "-", "--apply"]) == 2
    error = json.loads(capsys.readouterr().err)
    assert error["blocked"] and error["error"]
    assert not handler.log_requests


def test_finish_sms_reads_utf8_pipe(monkeypatch):
    # Unicode whitespace must be stripped after UTF-8 decoding, not as cp1252.
    raw = "\u20034242\n".encode()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw), encoding="cp1252"))
    codes = []
    monkeypatch.setattr(auth, "finish_sms_http", codes.append)
    assert auth.main(["finish-sms", "--stdin"]) == 0
    assert codes == ["4242"]


def test_cli_blocks_write_with_exit_code_2(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BSU_STATE_DIR", str(tmp_path))
    rc = http_client.main(["post", "RatingPTS/DataInputSave", "--data", '{"Key":"1.1.3"}'])
    assert rc == 2


def test_base_url_helper_resolves_env_dynamically(monkeypatch):
    monkeypatch.delenv("BSU_BASE_URL", raising=False)
    assert hasattr(auth, "DEFAULT_BASE_URL")
    assert hasattr(auth, "base_url")
    assert auth.DEFAULT_BASE_URL == "https://teacher-cabinet.bsu.by"
    assert auth.base_url() == "https://teacher-cabinet.bsu.by"

    monkeypatch.setenv("BSU_BASE_URL", "http://127.0.0.1:8123/")
    assert auth.base_url() == "http://127.0.0.1:8123"

    monkeypatch.setenv("BSU_BASE_URL", "https://mirror.bsu.local:8443///")
    assert auth.base_url() == "https://mirror.bsu.local:8443"


def test_cookie_fallback_domain_derived_from_base_url(tmp_path: Path, monkeypatch):
    cookie_file = tmp_path / "cookies.json"
    monkeypatch.setenv("BSU_BASE_URL", "http://127.0.0.1:8123/")
    auth.save_cookies([{"name": "ASP.NET_SessionId", "value": "tok123"}], cookie_file)
    saved = json.loads(cookie_file.read_text(encoding="utf-8"))
    assert saved["base_url"] == "http://127.0.0.1:8123"

    jar = auth.load_cookie_jar(cookie_file)
    cookies = list(jar)
    assert len(cookies) == 1
    assert cookies[0].domain == "127.0.0.1"
    assert cookies[0].secure is False

    monkeypatch.setenv("BSU_BASE_URL", "https://portal.example.test:8443")
    jar_https = auth.load_cookie_jar(cookie_file)
    cookies_https = list(jar_https)
    assert len(cookies_https) == 1
    assert cookies_https[0].domain == "portal.example.test"
    assert cookies_https[0].secure is True


def test_http_client_uses_dynamic_bsu_base_url_when_none(tmp_path: Path, fake_server, monkeypatch):
    base_url, handler = fake_server
    monkeypatch.setenv("BSU_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("BSU_BASE_URL", f"{base_url}/")

    client = http_client.BsuHttpClient(base_url=None)
    assert client.base_url == base_url
    res = client.get("/PersonalCabinet")
    assert res["status"] == 200
    assert handler.log_requests[-1][1] == "/PersonalCabinet"


def test_card_one_pdf_readonly_while_writes_still_blocked(tmp_path: Path, fake_server, monkeypatch):
    base_url, _handler = fake_server
    monkeypatch.setenv("BSU_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("BSU_BASE_URL", base_url)
    client = http_client.BsuHttpClient()

    pdf_res = client.post("Teacher/CardOnePdf", {"Key": "plan-fall-1", "Status": 0})
    assert pdf_res["mutating"] is False
    assert pdf_res["response"]["Status"] == "OK"

    for write_action in (
        "Teacher/CardOneSave",
        "Teacher/CardOneSaveRemark",
        "RatingPTS/DataInputSave",
        "RatingPTS/DataInputStatus",
        "RatingPTS/DataInputSaveRate",
    ):
        with pytest.raises(http_client.WriteBlockedError):
            client.post(write_action, {"Key": "1"})
