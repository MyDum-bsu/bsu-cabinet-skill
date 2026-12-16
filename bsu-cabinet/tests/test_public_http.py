"""Offline transport, credential isolation, cache and source registry contracts."""

import hashlib
import json
import os
import socket
import ssl
import subprocess
from unittest.mock import Mock

import pytest
from fixtures import public_server

from bsu_cabinet import public_http as http
from bsu_cabinet.public_cli import main
from bsu_cabinet.schema import status_from_issues, status_of

ELIB = "https://elib.bsu.by"
DRIVE = "https://drive.google.com"


def get(client, url, limit=1000, ttl=60):
    return client.get(url, max_bytes=limit, ttl=ttl)


def test_status_precedence():
    assert status_from_issues([], []) == "ok"
    assert status_from_issues([], [{}]) == "partial"
    assert status_from_issues([{}], [{}]) == "blocked"
    assert status_of([], "unknown") == "unknown"


@pytest.mark.parametrize(
    "url",
    [
        "file:///dev/null",
        "http://169.254.169.254",
        "http://elib.bsu.by",
        "https://elib.bsu.by.bad.invalid/",
        "https://@elib.bsu.by/",
        "https://elib.bsu.by:1234",
        DRIVE,
        "http://127.0.0.1",
        "https://[bad",
    ],
)
def test_block_before_io(monkeypatch, url):
    monkeypatch.delenv("BSU_PUBLIC_ELIB_BASE_URL", raising=False)
    connect = Mock(side_effect=AssertionError)
    monkeypatch.setattr(socket, "create_connection", connect)
    with http.PublicHttpClient("elib") as client, pytest.raises(http.DisallowedUrlError):
        get(client, url)
    connect.assert_not_called()


@pytest.mark.parametrize("base", [ELIB, "file://localhost", "http://127.0.0.2", "http://localhost:bad"])
def test_invalid_override(monkeypatch, base):
    monkeypatch.setenv("BSU_PUBLIC_ELIB_BASE_URL", base)
    with pytest.raises(http.DisallowedUrlError, match="override-not-loopback"):
        http.effective_url("elib", ELIB)


@pytest.mark.parametrize(
    "kind,canonical,redirect",
    [
        ("schedule", DRIVE, "https://drive.usercontent.google.com"),
        ("elib", ELIB, ELIB),
    ],
)
def test_exclusive_rewrite_reuse_and_redirects(tmp_path, monkeypatch, kind, canonical, redirect):
    routes = {
        "/first": (302, redirect + "/next?q=2"),
        "/next": (200, b"abc"),
        "/bad": (301, "/second"),
        "/second": (307, "https://unrelated.invalid/"),
        "/loop": (302, "/loop"),
    }
    monkeypatch.setenv("BSU_USE_PROXY", "1")
    monkeypatch.setenv("HTTP_PROXY", "http://bad.invalid")
    monkeypatch.setenv("HTTPS_PROXY", "http://bad.invalid")
    monkeypatch.setenv("BSU_BASE_URL", "https://bad.invalid")
    monkeypatch.setattr(http.PublicHttpClient, "_proxy", Mock(side_effect=AssertionError))
    connect = socket.create_connection
    with public_server(monkeypatch, tmp_path, routes) as (origin, seen):

        def isolated(address, *args, **kwargs):
            assert address == ("127.0.0.1", int(origin.rsplit(":", 1)[1]))
            return connect(address, *args, **kwargs)

        monkeypatch.setattr(socket, "create_connection", isolated)
        with http.PublicHttpClient(kind, no_cache=True) as client:
            assert get(client, canonical + "/first?q=1") == b"abc"
            assert get(client, origin + "/next") == b"abc"
            assert [r[0] for r in seen] == ["/first?q=1", "/next?q=2", "/next"]
            assert seen[1][1] == seen[2][1]
            assert all("Cookie" not in r[2] and "Authorization" not in r[2] for r in seen)
            for url in [canonical + "/bad", "http://localhost:1", origin.replace("http:", "https:")]:
                with pytest.raises(http.DisallowedUrlError):
                    get(client, url)
            assert [r[0] for r in seen[-2:]] == ["/bad", "/second"]
            with pytest.raises(http.FetchError):
                get(client, canonical + "/loop")
            assert len([r for r in seen if r[0] == "/loop"]) == 6


def test_retries_limits_tls_and_pacing(tmp_path, monkeypatch):
    attempts = iter([(503, b""), (200, b"ok")])
    routes = {"/retry": lambda: next(attempts), "/large": (200, b"1234"), "/no": (403, b"")}
    with public_server(monkeypatch, tmp_path, routes) as (_, seen), http.PublicHttpClient("elib") as client:
        assert get(client, ELIB + "/retry") == b"ok"
        with pytest.raises(http.PayloadTooLarge):
            get(client, ELIB + "/large", limit=3)
        with pytest.raises(http.FetchError) as exc:
            get(client, ELIB + "/no")
        assert exc.value.status == 403
        assert [r[0] for r in seen] == ["/retry", "/retry", "/large", "/no"]

    monkeypatch.delenv("BSU_PUBLIC_ELIB_BASE_URL")
    monkeypatch.delenv("BSU_USE_PROXY", raising=False)
    monkeypatch.setattr(http.time, "monotonic", lambda: 100)
    sleep = Mock()
    monkeypatch.setattr(http.time, "sleep", sleep)
    request = Mock(side_effect=[TimeoutError, TimeoutError, TimeoutError])
    monkeypatch.setattr(http.PublicHttpClient, "_direct", request)
    with http.PublicHttpClient("elib") as client, pytest.raises(http.FetchError):
        assert client._tls.verify_mode == ssl.CERT_REQUIRED and client._tls.check_hostname
        get(client, ELIB)
    assert request.call_count == 3
    assert [c.args[0] for c in sleep.call_args_list] == [2, 1.5, 5, 1.5]
    request.reset_mock(side_effect=True)
    request.side_effect = http.http.RemoteDisconnected
    with http.PublicHttpClient("elib") as client, pytest.raises(http.FetchError):
        get(client, ELIB)
    assert request.call_count == 2


def test_cache_origin_permissions_refresh_and_ttl(tmp_path, monkeypatch):
    routes = {"/x": (200, b"one")}
    with public_server(monkeypatch, tmp_path, routes) as (base, seen):
        with http.PublicHttpClient("elib") as client:
            assert get(client, ELIB + "/x", limit=3) == b"one"
            folder = tmp_path / "state/cache/public"
            path = folder / hashlib.sha256(f"elib:{base}/x".encode()).hexdigest()
            if os.name == "posix":
                assert folder.stat().st_mode & 0o777 == 0o700
                assert path.stat().st_mode & 0o777 == 0o600
            routes["/x"] = (200, b"two")
            assert get(client, ELIB + "/x") == b"one"
            os.utime(path, (1, 1))
            assert get(client, ELIB + "/x") == b"two"
        routes["/x"] = (200, b"new")
        with http.PublicHttpClient("elib", no_cache=True) as client:
            assert get(client, ELIB + "/x") == b"new"
        assert path.read_bytes() == b"new"
        assert len(seen) == 3
        assert list(folder.iterdir()) == [path]


@pytest.mark.parametrize("link", [False, True])
def test_cache_refuses_git_and_symlink(tmp_path, monkeypatch, capsys, link):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    root = repo
    if link:
        root = tmp_path / "alias"
        try:
            root.symlink_to(repo, target_is_directory=True)
        except OSError:
            if os.name == "posix":
                raise
            pytest.skip("symlinks unavailable without privilege on Windows")
    with public_server(monkeypatch, tmp_path, {"/x": (200, b"ok")}) as (_, seen):
        monkeypatch.setenv("BSU_STATE_DIR", str(root / "absent/state"))
        with http.PublicHttpClient("elib") as client:
            for _ in range(2):
                assert get(client, ELIB + "/x") == b"ok"
        assert len(seen) == 2
    assert list(repo.iterdir()) == [repo / ".git"]
    assert capsys.readouterr().err.splitlines() == [
        "bsu-public: cache disabled because BSU_STATE_DIR resolves inside a Git repository"
    ]


def test_sources_contract(monkeypatch, capsys):
    monkeypatch.setattr(socket, "create_connection", Mock(side_effect=AssertionError))
    assert main(["sources"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert main(["sources", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == doc
    assert doc["schema"] == "bsu.sources/1" and doc["status"] == "ok" and not doc["issues"]
    data = doc["data"]
    assert {s["category"] for s in data["sources"]} == {
        "schedules",
        "elib",
        "curricula",
        "calendar",
        "regulations",
        "departments",
    }
    for s in data["sources"]:
        assert all(
            s[k]
            for k in (
                "id",
                "category",
                "title",
                "url",
                "access",
                "command_hint",
                "verified_on",
                "disposition",
            )
        )
        assert s["access"] in {"cli_automated", "browser_only_tls", "manual_disposition"}
    assert len(data["departments"]) == 11
    assert {d["short_code"] for d in data["departments"]} == {
        "БМИ",
        "ВМ",
        "ДМА",
        "ИСУ",
        "КТС",
        "ММАД",
        "МОУ",
        "МСС",
        "ТВиМС",
        "ТП",
        "ФМиИС",
    }
    for dep in data["departments"]:
        assert dep["id"] and dep["directory_url"] == "https://fpmi.bsu.by/ru/departments"
        assert dep["access"] == "browser_only_tls"
        assert dep["name"] in " ".join(dep["navigation_steps"])
        assert f'--community fpmi --query "{dep["name"]}"' in dep["elib_freetext_hint"]
        assert "publisher" in dep["disposition"] and "elib-item" in dep["disposition"]
    assert main(["sources", "--markdown"]) == 0
    markdown = capsys.readouterr().out
    assert markdown.startswith("|")
    for hint in (
        "01.09.2026",
        "--even-week-start",
        "Кураторский час",
        "08:15–09:40",
        "19:45–21:10",
        "guid=3491",
        "99-od_28022025.pdf",
        "HTTP 404",
        "приказ",
        "price/unit",
        "Keep-Alive",
        "schedule-index",
        "schedule-find",
        "график",
        "КАР",
        "Anno",
    ):
        assert hint in markdown and hint in str(data)
    for number in (84, 6627, 6614, 151317, 326654, 327855, 18851, 6639, 6640, 6644, 6645):
        assert f"123456789/{number}" in markdown
    with pytest.raises(SystemExit) as exc:
        main(["sources", "--json", "--markdown"])
    assert exc.value.code == 2 and not capsys.readouterr().out


def test_proxy_revalidates_redirect_before_second_open(monkeypatch, tmp_path):
    import io
    import urllib.request
    import urllib.response

    monkeypatch.setenv("BSU_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("BSU_USE_PROXY", "1")
    monkeypatch.delenv("BSU_PUBLIC_ELIB_BASE_URL", raising=False)
    response = urllib.response.addinfourl(
        io.BytesIO(b""), {"Location": "https://unrelated.invalid/"}, ELIB + "/start", 302
    )
    response.msg = "Found"
    calls = []

    def reply(self, req, *args, **kwargs):
        calls.append((req.get_method(), req.full_url))
        return response

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", reply)
    with http.PublicHttpClient("elib") as client, pytest.raises(http.DisallowedUrlError):
        get(client, ELIB + "/start")
    assert calls == [("GET", ELIB + "/start")]
