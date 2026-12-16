"""bsu-http — lightweight authenticated HTTP/JSON client with fail-closed write guard."""

from __future__ import annotations

import argparse
import hashlib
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

from .auth import (
    USER_AGENT,
    cookies_path,
    jar_to_list,
    load_cookie_jar,
    save_cookies,
    state_dir,
)
from .auth import (
    base_url as resolve_base_url,
)
from .dump import configure_cli_output, read_stdin_utf8

# Explicit read-only POST endpoints (every other POST is treated as mutating and blocked without --apply).
READONLY_POST_ALLOWLIST = {
    "SessionReLoad",
    "Teacher/PersonalPlanTable4/0",
    "Teacher/PersonalPlanSelectFaculty",
    "Teacher/PersonalPlanExcel/0",
    "Teacher/CardOnePdf",
    "RatingPTS/DataInputExcel/0",
}

WRITE_NAME_RE = re.compile(
    r"(Save|Add|Del|Delete|Remove|ChangeStatus|Update|Edit|Create|Insert|Copy|Set|Submit|Approve|Reject)",
    re.IGNORECASE,
)


class AuthExpiredError(PermissionError):
    """Cabinet returned NotAuthorize or redirected to /Login."""


class WriteBlockedError(PermissionError):
    """Mutating request blocked because --apply was not explicitly provided."""


def normalize_action(path: str) -> str:
    return path.strip().lstrip("/")


def is_readonly_post(path: str) -> bool:
    action = normalize_action(path)
    if WRITE_NAME_RE.search(action):
        return False
    return action in READONLY_POST_ALLOWLIST


def default_verify_path(action: str) -> str:
    norm = normalize_action(action)
    if norm.startswith("Teacher/PersonalPlan"):
        return "/Teacher/PersonalPlan"
    if norm.startswith("Teacher/CardOne"):
        return "/Teacher/CardOne"
    if norm.startswith("RatingPTS/"):
        return "/RatingPTS/DataInput"
    return "/PersonalCabinet"


def _append_audit(entry: dict[str, Any]) -> None:
    target = state_dir() / "audit.jsonl"
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    os.chmod(target, 0o600)


_AUTH_EXPIRED_PATHS = ("/Login", "/ErrorAccess", "/TimeOut")


def _is_auth_expired_path(path: str) -> bool:
    clean = path.rstrip("/")
    return any(clean == p or clean.startswith(p + "/") for p in _AUTH_EXPIRED_PATHS)


class BsuHttpClient:
    def __init__(self, cookie_file: Path | None = None, base_url: str | None = None, timeout: int = 20):
        self.cookie_file = cookie_file or cookies_path()
        resolved_base = resolve_base_url() if base_url is None else base_url
        self.base_url = resolved_base.rstrip("/")
        self.timeout = timeout
        self.jar = load_cookie_jar(self.cookie_file, default_base_url=self.base_url)
        handlers: list[Any] = []
        if os.environ.get("BSU_USE_PROXY") != "1":
            handlers.append(urllib.request.ProxyHandler({}))
        handlers.append(urllib.request.HTTPCookieProcessor(self.jar))
        self.opener = urllib.request.build_opener(*handlers)

    def _persist_cookies(self) -> None:
        if len(self.jar):
            save_cookies(jar_to_list(self.jar), self.cookie_file)

    def get(self, path: str) -> dict[str, Any]:
        url = f"{self.base_url}/{normalize_action(path)}"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with self.opener.open(req, timeout=self.timeout) as resp:
            raw = resp.read()
            final_path = urlsplit(resp.geturl()).path
            if _is_auth_expired_path(final_path):
                raise AuthExpiredError(f"Session expired (redirected to {final_path}). Run bsu-auth.")
            self._persist_cookies()
            text = raw.decode("utf-8", errors="replace")
            return {
                "status": resp.status,
                "url": resp.geturl(),
                "path": final_path,
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "body": text,
            }

    def post(
        self,
        action: str,
        payload: Any | None = None,
        *,
        apply: bool = False,
        verify_get: str | None = None,
    ) -> dict[str, Any]:
        norm = normalize_action(action)
        mutating = not is_readonly_post(norm)
        if mutating and not apply:
            raise WriteBlockedError(
                f"Blocked mutating POST '/{norm}' without --apply. Preview first and pass --apply after confirmation."
            )
        body = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/{norm}",
            data=body,
            method="POST",
            headers={
                "User-Agent": USER_AGENT,
                "Content-Type": "application/json; charset=utf-8",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": f"{self.base_url}/PersonalCabinet",
            },
        )
        with self.opener.open(req, timeout=self.timeout) as resp:
            final_path = urlsplit(resp.geturl()).path
            if _is_auth_expired_path(final_path):
                raise AuthExpiredError(f"Session expired (redirected to {final_path}). Run bsu-auth.")
            raw = resp.read().decode("utf-8", errors="replace").strip()
            self._persist_cookies()
        parsed: Any = json.loads(raw) if raw else None
        if parsed == "NotAuthorize":
            raise AuthExpiredError("Session expired (NotAuthorize). Run bsu-auth.")
        result: dict[str, Any] = {"action": norm, "mutating": mutating, "response": parsed}
        if mutating:
            vpath = verify_get or default_verify_path(norm)
            readback = self.get(vpath)
            result["verify_get"] = {k: readback[k] for k in ("status", "path", "bytes", "sha256")}
            _append_audit(
                {
                    "ts": int(time.time()),
                    "action": norm,
                    "payload": payload,
                    "response_status": parsed.get("Status") if isinstance(parsed, dict) else type(parsed).__name__,
                    "verify_get": result["verify_get"],
                }
            )
        return result


def _load_payload(data: str | None, data_file: str | None) -> Any | None:
    if data_file:
        text = read_stdin_utf8() if data_file == "-" else Path(data_file).read_text(encoding="utf-8")
        return json.loads(text)
    if data is not None:
        return json.loads(data)
    return None


def main(argv: list[str] | None = None) -> int:
    configure_cli_output()
    p = argparse.ArgumentParser(prog="bsu-http", description="Authenticated HTTP/JSON client for BSU cabinet")
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("get", help="HTTP GET path (read-only)")
    g.add_argument("path")
    g.add_argument("--out", help="Write raw response body to file instead of stdout")
    g.add_argument("--meta", action="store_true", help="Print JSON metadata instead of raw body")

    po = sub.add_parser("post", help="HTTP POST JSON to cabinet endpoint")
    po.add_argument("action", help="Endpoint path, e.g. Teacher/PersonalPlanSaveTable")
    po.add_argument("--data", help="JSON payload string")
    po.add_argument("--data-file", help="Path to JSON payload file (or '-' for stdin)")
    po.add_argument("--apply", action="store_true", help="Allow mutating POST (required for writes)")
    po.add_argument("--verify-get", help="Path to GET after mutating POST for mandatory read-back")
    args = p.parse_args(argv)

    client = BsuHttpClient()
    try:
        if args.cmd == "get":
            res = client.get(args.path)
            if args.out:
                Path(args.out).write_text(res["body"], encoding="utf-8")
                print(json.dumps({k: res[k] for k in ("status", "path", "bytes", "sha256")}, ensure_ascii=False))
            elif args.meta:
                print(json.dumps({k: res[k] for k in ("status", "url", "path", "bytes", "sha256")}, ensure_ascii=False))
            else:
                sys.stdout.write(res["body"])
            return 0
        if args.cmd == "post":
            try:
                payload = _load_payload(args.data, args.data_file)
            except (UnicodeDecodeError, json.JSONDecodeError):
                print(json.dumps({"blocked": True, "error": "Expected UTF-8 JSON payload"}), file=sys.stderr)
                return 2
            res = client.post(args.action, payload, apply=args.apply, verify_get=args.verify_get)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
    except WriteBlockedError as exc:
        print(json.dumps({"blocked": True, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except AuthExpiredError as exc:
        print(json.dumps({"auth_expired": True, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 3
    except urllib.error.HTTPError as exc:
        print(json.dumps({"http_error": exc.code, "reason": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
