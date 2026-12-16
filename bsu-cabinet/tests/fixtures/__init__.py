"""Synthetic, loopback-only public HTTP fixtures."""

import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


@contextmanager
def public_server(monkeypatch, tmp_path, routes):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append((self.path, self.client_address, self.headers))
            route = routes.get(urlsplit(self.path).path, (404, b""))
            status, body = route() if callable(route) else route
            self.send_response(status)
            if 300 <= status < 400:
                self.send_header("Location", body)
                body = b""
            if isinstance(body, str):
                body = body.encode()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        for kind in ("SCHEDULE", "ELIB"):
            monkeypatch.setenv(f"BSU_PUBLIC_{kind}_BASE_URL", origin)
        monkeypatch.setenv("BSU_STATE_DIR", str(tmp_path / "state"))
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield origin, requests
        finally:
            server.shutdown()
            thread.join()
