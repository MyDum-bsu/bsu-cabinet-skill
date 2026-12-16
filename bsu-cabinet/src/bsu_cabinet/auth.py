"""bsu-auth — obtain and verify ASP.NET cookie session for teacher-cabinet.bsu.by."""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .creds import get_password, prompt_and_save, stored_login
from .dump import configure_cli_output, read_stdin_utf8

DEFAULT_BASE_URL = "https://teacher-cabinet.bsu.by"
BASE_URL = DEFAULT_BASE_URL
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/128.0 Safari/537.36"


def base_url() -> str:
    raw = os.environ.get("BSU_BASE_URL", "").strip()
    return (raw or DEFAULT_BASE_URL).rstrip("/")


def _cookie_defaults(url: str | None = None) -> tuple[str, bool]:
    parsed = urlsplit(url or base_url())
    domain = parsed.hostname or "teacher-cabinet.bsu.by"
    secure = parsed.scheme == "https"
    return domain, secure


def state_dir() -> Path:
    return Path(os.environ.get("BSU_STATE_DIR", Path.home() / ".bsu-cabinet"))


def cookies_path() -> Path:
    return state_dir() / "cookies.json"


def _opener(jar: http.cookiejar.CookieJar | None = None) -> urllib.request.OpenerDirector:
    handlers: list[Any] = []
    if os.environ.get("BSU_USE_PROXY") != "1":
        handlers.append(urllib.request.ProxyHandler({}))
    if jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(jar))
    return urllib.request.build_opener(*handlers)


def save_cookies(items: list[dict[str, Any]], path: Path | None = None) -> Path:
    target = path or cookies_path()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"base_url": base_url(), "saved_at": int(time.time()), "cookies": items}, fh, indent=2)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.chmod(tmp, 0o600)
    tmp.replace(target)
    os.chmod(target, 0o600)
    return target


def load_cookie_jar(path: Path | None = None, *, default_base_url: str | None = None) -> http.cookiejar.CookieJar:
    jar = http.cookiejar.CookieJar()
    target = path or cookies_path()
    if not target.exists():
        return jar
    data = json.loads(target.read_text(encoding="utf-8"))
    fallback_domain, default_secure = _cookie_defaults(default_base_url)
    for c in data.get("cookies", []):
        domain = c.get("domain") or fallback_domain
        jar.set_cookie(
            http.cookiejar.Cookie(
                version=0,
                name=c["name"],
                value=c["value"],
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=bool(domain),
                domain_initial_dot=domain.startswith("."),
                path=c.get("path", "/"),
                path_specified=True,
                secure=bool(c.get("secure", default_secure)),
                expires=c.get("expires"),
                discard=c.get("expires") is None,
                comment=None,
                comment_url=None,
                rest={"HttpOnly": None} if c.get("httpOnly") else {},
                rfc2109=False,
            )
        )
    return jar


def jar_to_list(jar: http.cookiejar.CookieJar) -> list[dict[str, Any]]:
    return [
        {
            "name": c.name,
            "value": c.value,
            "domain": c.domain,
            "path": c.path,
            "secure": c.secure,
            "expires": c.expires,
            "httpOnly": c.has_nonstandard_attr("HttpOnly"),
        }
        for c in jar
    ]


def check_session(path: Path | None = None, timeout: int = 15) -> dict[str, Any]:
    target = path or cookies_path()
    if not target.exists():
        return {"authenticated": False, "reason": "no_cookies_file"}
    jar = load_cookie_jar(target)
    if not len(jar):
        return {"authenticated": False, "reason": "empty_cookies"}
    req = urllib.request.Request(f"{base_url()}/PersonalCabinet", headers={"User-Agent": USER_AGENT})
    try:
        with _opener(jar).open(req, timeout=timeout) as resp:
            final_path = urlsplit(resp.geturl()).path
            ok = resp.status == 200 and final_path.rstrip("/") == "/PersonalCabinet"
            if ok:
                save_cookies(jar_to_list(jar), target)
            return {"authenticated": ok, "status": resp.status, "path": final_path}
    except urllib.error.HTTPError as exc:
        return {"authenticated": False, "status": exc.code, "reason": "http_error"}
    except Exception as exc:  # noqa: BLE001
        return {"authenticated": False, "reason": f"{type(exc).__name__}: {exc}"}


def _http_post_json(jar: http.cookiejar.CookieJar, path: str, payload: Any | None = None, timeout: int = 60) -> Any:
    body = b"{}" if payload is None else json.dumps(payload).encode("utf-8")
    current_base = base_url()
    req = urllib.request.Request(
        f"{current_base}/{path.lstrip('/')}",
        data=body,
        method="POST",
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Content-Type": "application/json; charset=utf-8",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": current_base,
            "Referer": f"{current_base}/Login",
        },
    )
    with _opener(jar).open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace").strip()
        return json.loads(raw) if raw else {}


def start_sms_http(path: Path | None = None) -> dict[str, Any]:
    """Authenticate credentials via POST /Login and save pending session cookie for SMS."""
    user = stored_login()
    password = get_password(user)
    jar = http.cookiejar.CookieJar()
    with _opener(jar).open(urllib.request.Request(f"{base_url()}/Login", headers={"User-Agent": USER_AGENT}), timeout=15):
        pass
    res = _http_post_json(jar, "Login", {"UserName": user, "Password": password, "TFA": False})
    save_cookies(jar_to_list(jar), path)
    status = res.get("Status") if isinstance(res, dict) else None
    if status == "GO":
        verified = check_session(path)
        return {"status": "GO", **verified}
    if status == "SMS":
        return {"status": "SMS", "phone_hint": f"***-**-{res.get('Title', '')}"}
    raise RuntimeError(f"Unexpected /Login status: {res}")


def finish_sms_http(code: str, path: Path | None = None) -> dict[str, Any]:
    """Complete pending HTTP login by submitting the 4-digit SMS code."""
    code = code.strip()
    if not re.fullmatch(r"[0-9]{4}", code):
        raise ValueError("SMS code must be exactly 4 digits.")
    jar = load_cookie_jar(path)
    if not len(jar):
        raise RuntimeError("No pending session cookie found; run 'bsu-auth start-sms' first.")
    res = _http_post_json(jar, f"Sms/{code}", None)
    save_cookies(jar_to_list(jar), path)
    if isinstance(res, dict) and res.get("Status") not in (None, "OK", "GO"):
        raise RuntimeError(f"SMS verification failed: {res}")
    verified = check_session(path)
    if not verified.get("authenticated"):
        raise RuntimeError(f"Session check failed after SMS: {verified}")
    return verified


def main(argv: list[str] | None = None) -> int:
    configure_cli_output()
    p = argparse.ArgumentParser(prog="bsu-auth", description="BSU teacher cabinet cookie session manager")
    sub = p.add_subparsers(dest="cmd", required=True)
    setup = sub.add_parser("setup", help="Настроить вход на локальной странице")
    setup.add_argument("--no-browser", action="store_true", help="Только вывести адрес")
    setup.add_argument("--port", type=int, default=0, help="Локальный порт (0 — автоматически)")
    sub.add_parser("check", help="Verify saved cookie session via GET /PersonalCabinet")
    sub.add_parser("start-sms", help="Submit login+password via HTTP and trigger SMS")
    fin = sub.add_parser("finish-sms", help="Submit 4-digit SMS code and verify session")
    fin.add_argument("code", nargs="?", help="4-digit SMS code (or pass via stdin with --stdin)")
    fin.add_argument("--stdin", action="store_true", help="Read 4-digit SMS code from stdin")
    lg = sub.add_parser("login", help="Interactive or adb login and save cookies")
    lg.add_argument("--sms", choices=("manual", "adb"), default="manual")
    lg.add_argument("--adb-serial", default=None)
    cr = sub.add_parser("creds", help="Store login and password in OS keyring")
    cr.add_argument("login")
    args = p.parse_args(argv)

    if args.cmd == "setup":
        from .onboarding import run

        if not 0 <= args.port <= 65535:
            p.error("Порт должен быть от 0 до 65535")
        return run(args.port, args.no_browser)
    if args.cmd == "check":
        res = check_session()
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("authenticated") else 1
    if args.cmd == "creds":
        prompt_and_save(args.login)
        return 0
    if args.cmd == "start-sms":
        print(json.dumps(start_sms_http(), ensure_ascii=False))
        return 0
    if args.cmd == "finish-sms":
        code = read_stdin_utf8().strip() if args.stdin else (args.code or "")
        print(json.dumps(finish_sms_http(code), ensure_ascii=False))
        return 0
    if args.cmd == "login":
        since_ms = time.time_ns() // 1_000_000
        step = start_sms_http()
        if step.get("status") == "GO":
            res = step
        elif args.sms == "adb":
            from .sms import wait_for_code
            if not args.adb_serial:
                raise SystemExit("--adb-serial is required for --sms adb")
            res = finish_sms_http(wait_for_code(args.adb_serial, since_ms=since_ms))
        else:
            print(f"SMS sent to {step.get('phone_hint')}", file=sys.stderr)
            code = input("Enter 4-digit SMS code: ").strip()
            res = finish_sms_http(code)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
