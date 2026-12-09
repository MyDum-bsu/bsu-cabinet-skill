"""Tests for bsu-auth and bsu-http fail-closed guard, cookie storage, and read-back."""

from __future__ import annotations

import http.server
import json
import os
import stat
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
    mode = stat.S_IMODE(os.stat(cookie_file).st_mode)
    assert mode == 0o600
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


def test_browser_fallback_passes_window_size_1280_900():
    src = Path(auth.__file__).read_text(encoding="utf-8")
    assert "--window-size=1280,900" in src
    assert "--no-proxy-server" in src


def test_rating_default_verify_path_and_error_access_detection():
    assert http_client.default_verify_path("RatingPTS/DataInputSave") == "/RatingPTS/DataInput"
    assert http_client.default_verify_path("RatingPTS/DataInputStatus") == "/RatingPTS/DataInput"
    assert http_client.default_verify_path("Teacher/CardOneSave") == "/Teacher/CardOne"
    assert http_client._is_auth_expired_path("/ErrorAccess") is True
    assert http_client._is_auth_expired_path("/TimeOut/ErrorTimeOut") is True
    assert http_client._is_auth_expired_path("/PersonalCabinet") is False


def test_cli_blocks_write_with_exit_code_2(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BSU_STATE_DIR", str(tmp_path))
    rc = http_client.main(["post", "RatingPTS/DataInputSave", "--data", '{"Key":"1.1.3"}'])
    assert rc == 2
