"""HTTP サーバ（標準ライブラリの http.server）。GET と HEAD だけを受け付ける（docs/design.md「Web」）。

- /api/* は Api に渡す。静的ファイルは STATIC_FILES に書いたパスだけを、パッケージ内の static/ から返す。
- 待ち受けは loopback だけ（設定の検証で保証する）。ほかの端末に見せる方法は docs/operations.md。
- アクセスログは出さない（接続元のアドレスを残さないため）。失敗は、要求の内容を含めずにコードだけを出す。
"""

import json
import socket
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import urlsplit

from wpp.web.api import Api, ApiError

# 返す静的ファイル（URL のパス → (static/ の中のファイル名, Content-Type)）。ここにないパスは 404
JS = "text/javascript; charset=utf-8"
STATIC_FILES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/help.html": ("help.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", JS),
    "/api.js": ("api.js", JS),
    "/format.js": ("format.js", JS),
    "/heatmap.js": ("heatmap.js", JS),
    "/heatmap-view.js": ("heatmap-view.js", JS),
    "/current-view.js": ("current-view.js", JS),
    "/channel-view.js": ("channel-view.js", JS),
    "/timeseries.js": ("timeseries.js", JS),
    "/scale.js": ("scale.js", JS),
    "/ui.js": ("ui.js", JS),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
REQUEST_TIMEOUT_S = 30
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
}


class ApiServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], api: Api) -> None:
        self.address_family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
        self.api = api
        super().__init__(address, RequestHandler)


class RequestHandler(BaseHTTPRequestHandler):
    server: ApiServer
    protocol_version = "HTTP/1.1"
    timeout = REQUEST_TIMEOUT_S

    def version_string(self) -> str:
        return "wpp"  # Python の版は出さない

    def handle_one_request(self) -> None:
        self.raw_requestline = b""  # 前の要求の値を残さない（log_error で、要求を待っていただけかを見分ける）
        super().handle_one_request()

    def do_GET(self) -> None:
        self._respond(head=False)

    def do_HEAD(self) -> None:
        self._respond(head=True)

    def _method_not_allowed(self) -> None:
        self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "method_not_allowed"}, head=False,
                        extra={"Allow": "GET, HEAD"})

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _method_not_allowed

    def _respond(self, *, head: bool) -> None:
        parts = urlsplit(self.path)
        path = parts.path
        if self.server.api.handles(path):
            try:
                body = self.server.api.get(path, parts.query)
            except ApiError as error:
                self._send_json(error.status, {"error": error.code}, head=head)
                return
            except Exception as error:  # 想定外の失敗も、中身は返さずにコードだけにする
                print(f"wpp serve: 想定外の失敗: {type(error).__name__}", file=sys.stderr)
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal_error"}, head=head)
                return
            self._send_json(HTTPStatus.OK, body, head=head)
            return
        static = STATIC_FILES.get(path)
        if static is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"}, head=head)
            return
        name, content_type = static
        data = resources.files("wpp.web").joinpath("static", *name.split("/")).read_bytes()
        self._send(HTTPStatus.OK, data, content_type, head=head, cache="no-cache")

    def _send_json(self, status: int, body: dict, *, head: bool, extra: dict[str, str] | None = None) -> None:
        data = json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        self._send(status, data, "application/json; charset=utf-8", head=head, cache="no-store", extra=extra)

    def _send(self, status: int, data: bytes, content_type: str, *, head: bool, cache: str,
              extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        for key, value in {**SECURITY_HEADERS, **(extra or {})}.items():
            self.send_header(key, value)
        self.end_headers()
        if not head:
            self.wfile.write(data)

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        pass  # アクセスログは出さない

    def log_error(self, format: str, *args: object) -> None:
        if args and isinstance(args[0], TimeoutError) and not self.raw_requestline:
            return  # 次の要求が来ないまま待ち切れになった接続（keep-alive）を閉じるだけで、失敗ではない
        # 既定では接続元のアドレスと要求の行を出すので、状態コードだけにする
        code = args[0] if args else "-"
        print(f"wpp serve: 要求を処理できない（{code}）", file=sys.stderr)
