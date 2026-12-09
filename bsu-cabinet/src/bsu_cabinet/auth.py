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

DEFAULT_BASE_URL = "https://teacher-cabinet.bsu.by"
BASE_URL = DEFAULT_BASE_URL
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/128.0 Safari/537.36"
CHROME_PATH = os.environ.get("BSU_CHROME", "/usr/bin/google-chrome")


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


def login_browser(*, headed: bool = False, sms_mode: str = "manual", adb_serial: str | None = None, path: Path | None = None) -> dict[str, Any]:
    """Fallback Chrome/Playwright login with --window-size=1280,900 and cookie export."""
    from playwright.sync_api import sync_playwright

    profile = state_dir() / "chrome-auth-profile"
    profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    args = ["--no-proxy-server", "--no-first-run", "--no-default-browser-check", "--window-size=1280,900"]
    user, password = stored_login(), get_password(stored_login())
    current_base = base_url()
    fallback_domain, default_secure = _cookie_defaults(current_base)
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            str(profile), executable_path=CHROME_PATH, headless=not headed, args=args, viewport={"width": 1280, "height": 900},
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(f"{current_base}/Login", wait_until="domcontentloaded", timeout=30_000)
            if urlsplit(page.url).path.rstrip("/") != "/PersonalCabinet":
                page.locator("input.user-name, input[type=text]:visible").first.fill(user)
                page.locator("input.user-pwd, input[type=password]:visible").first.fill(password)
                since_ms = time.time_ns() // 1_000_000
                page.get_by_text("Вход", exact=True).first.click()
                if sms_mode == "adb":
                    from .sms import wait_for_code
                    if not adb_serial:
                        raise RuntimeError("--adb-serial is required for --sms adb")
                    page.wait_for_function("() => document.body.innerText.includes('Введите число из sms')", timeout=60_000)
                    for d in wait_for_code(adb_serial, since_ms=since_ms):
                        xy = page.evaluate("(d)=>{const el=[...document.querySelectorAll('.sms-block div[vl]')].find(e=>e.getAttribute('vl')===d);if(!el)return null;const r=el.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2];}", d)
                        if not xy:
                            raise RuntimeError(f"SMS keypad digit {d} not found")
                        page.mouse.click(xy[0], xy[1])
                        page.wait_for_timeout(150)
                    page.get_by_text("Подтвердить", exact=True).first.click()
                page.wait_for_url(lambda u: urlsplit(u).path.rstrip("/") == "/PersonalCabinet", timeout=120_000)
            raw_cookies = ctx.cookies([current_base])
        finally:
            ctx.close()
    items = [
        {
            "name": c["name"],
            "value": c["value"],
            "domain": c.get("domain") or fallback_domain,
            "path": c.get("path", "/"),
            "secure": bool(c.get("secure", default_secure)),
            "expires": int(c["expires"]) if c.get("expires") and c["expires"] > 0 else None,
            "httpOnly": bool(c.get("httpOnly", False)),
        }
        for c in raw_cookies
    ]
    save_cookies(items, path)
    verified = check_session(path)
    if not verified.get("authenticated"):
        raise RuntimeError(f"Browser login succeeded but HTTP cookie verification failed: {verified}")
    return verified


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="bsu-auth", description="BSU teacher cabinet cookie session manager")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="Verify saved cookie session via GET /PersonalCabinet")
    sub.add_parser("start-sms", help="Submit login+password via HTTP and trigger SMS")
    fin = sub.add_parser("finish-sms", help="Submit 4-digit SMS code and verify session")
    fin.add_argument("code", nargs="?", help="4-digit SMS code (or pass via stdin with --stdin)")
    fin.add_argument("--stdin", action="store_true", help="Read 4-digit SMS code from stdin")
    lg = sub.add_parser("login", help="Interactive or adb login and save cookies")
    lg.add_argument("--sms", choices=("manual", "adb"), default="manual")
    lg.add_argument("--adb-serial", default=None)
    lg.add_argument("--browser", action="store_true", help="Use Chrome/Playwright instead of direct HTTP")
    lg.add_argument("--headed", action="store_true", help="Open visible Chrome window (implies --browser)")
    cr = sub.add_parser("creds", help="Store login and password in OS keyring")
    cr.add_argument("login")
    args = p.parse_args(argv)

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
        code = sys.stdin.read().strip() if args.stdin else (args.code or "")
        print(json.dumps(finish_sms_http(code), ensure_ascii=False))
        return 0
    if args.cmd == "login":
        if args.browser or args.headed:
            res = login_browser(headed=args.headed, sms_mode=args.sms, adb_serial=args.adb_serial)
        else:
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
