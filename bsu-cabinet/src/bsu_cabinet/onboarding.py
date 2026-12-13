"""Single-session loopback setup. Serialize submissions to prevent duplicate SMS."""

import re
import secrets
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from string import Template
from urllib.parse import parse_qs

from . import auth, creds

IDLE_SECONDS = 300
PAGE = Template(Path(__file__).with_name("setup.html").read_text(encoding="utf-8"))
LOGIN = """
<label>Логин БГУ<input name="login" autocomplete="username" required></label>
<label>Пароль<input type="password" name="password" autocomplete="current-password" required></label>
<button>Сохранить и получить SMS</button>"""
SMS = """
<label>Код из SMS<input name="code" inputmode="numeric" autocomplete="one-time-code"
 pattern="[0-9]{4}" maxlength="4" required></label>
<button>Подтвердить вход</button>"""


class SetupServer(HTTPServer):
    def __init__(self, port=0):
        super().__init__(("127.0.0.1", port), Handler)
        self.hosts = {
            f"{name}:{self.server_port}" for name in ("127.0.0.1", "localhost")
        }
        self.token = secrets.token_urlsafe(32)
        self.pending = False
        self.done = False

    def serve(self):
        self.deadline = time.monotonic() + IDLE_SECONDS
        while not self.done:
            self.timeout = self.deadline - time.monotonic()
            if self.timeout <= 0:
                break
            self.handle_request()
        return self.done

    def handle_error(self, request, client_address):
        # Never send request data or upstream exceptions to stderr.
        print("Ошибка локального запроса. Обновите страницу.")


class Handler(BaseHTTPRequestHandler):
    server: SetupServer
    timeout = 3

    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        # Do not reflect malformed request lines or methods in error pages.
        body = "Запрос отклонён. Откройте адрес из терминала заново.".encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _allowed(self):
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or hosts[0] not in self.server.hosts:
            self.send_error(403)
            return False
        if self.path != "/":
            self.send_error(404)
            return False
        return True

    def _page(self, error=""):
        server = self.server
        server.deadline = time.monotonic() + IDLE_SECONDS
        if server.done:
            step, title = "Готово", "Сессия активна!"
            hint = "Можно закрыть вкладку и вернуться к работе в терминале."
        elif server.pending:
            step, title = "Шаг 2 из 2", "Подтвердите вход"
            hint = "Введите четыре цифры из сообщения БГУ."
        else:
            step, title = "Шаг 1 из 2", "Вход в кабинет"
            hint = "Пароль сохранится в системном хранилище этого компьютера."
        form = (
            ""
            if server.done
            else (
                f'<form method="post" action="/"><input type="hidden" name="csrf" value="{server.token}">'
                f"{SMS if server.pending else LOGIN}</form>"
            )
        )
        body = PAGE.substitute(
            step=step, title=title, hint=hint, error=error, form=form
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; "
            "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self._allowed():
            self._page()

    def do_POST(self):
        if not self._allowed():
            return
        lengths = self.headers.get_all("Content-Length", [])
        if (
            self.headers.get_content_type() != "application/x-www-form-urlencoded"
            or "Transfer-Encoding" in self.headers
            or len(lengths) != 1
            or not re.fullmatch("[0-9]{1,5}", lengths[0])
            or int(lengths[0]) > 16384
        ):
            return self.send_error(400)
        try:
            raw = self.rfile.read(int(lengths[0]))
            fields = parse_qs(
                raw.decode(), keep_blank_values=True, max_num_fields=3, errors="strict"
            )
        except ValueError:
            return self.send_error(400)
        server = self.server
        tokens = fields.pop("csrf", [])
        if len(tokens) != 1 or not secrets.compare_digest(
            tokens[0].encode(), server.token.encode()
        ):
            return self.send_error(403)
        server.token = secrets.token_urlsafe(32)
        if server.pending:
            code = fields.get("code", [""])[0]
            if not re.fullmatch("[0-9]{4}", code):
                return self._page("Введите ровно четыре цифры.")
        else:
            try:
                creds.save_credentials(
                    fields.get("login", [""])[0], fields.get("password", [""])[0]
                )
            except Exception:  # noqa: BLE001 - keyring backends can raise arbitrary errors
                return self._page(
                    "Проверьте логин и пароль и разблокируйте системное хранилище."
                )
        try:
            result = (
                auth.finish_sms_http(code) if server.pending else auth.start_sms_http()
            )
        except Exception:  # noqa: BLE001 - redact all remote errors
            # The portal can include submitted values in errors.
            result = {}
        if result.get("authenticated"):
            server.done = True
        elif result.get("status") == "SMS":
            server.pending = True
        elif server.pending:
            return self._page(
                "Вход не подтверждён. Проверьте код или запустите bsu-auth setup заново."
            )
        else:
            return self._page(
                "Не удалось войти. Проверьте логин, пароль и доступ к сайту БГУ."
            )
        self._page()


def run(port, no_browser):
    with SetupServer(port) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(
            f"Откройте {url} на этом компьютере. Настройка закроется через 5 минут бездействия.",
            flush=True,
        )
        if not no_browser:
            webbrowser.open(url)
        if server.serve():
            print("Сессия активна!")
            return 0
        print("Время ожидания истекло. Повторите bsu-auth setup.")
        return 1
