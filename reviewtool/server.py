"""Local web server of the review tool. Run on the human's own computer:

    python -m reviewtool.server config.json
"""

from __future__ import annotations

import hmac
import json
import secrets
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from keygate.chain import ChainUnavailable

from .core import ReviewTool, ToolError
from .withdraw import Withdrawals

STATIC = Path(__file__).parent / "static"
FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}
POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
MAX_BODY = 65536


class Handler(BaseHTTPRequestHandler):
    """Other websites and programs must not be able to use the tool, so each call needs the token of this run."""

    tool: ReviewTool
    withdrawals: Withdrawals
    token: str
    timeout = 180

    def _local(self) -> bool:
        """Refuse other host names, which a website could point at this computer (DNS rebinding)."""
        port = self.server.server_port
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _reply(self, status: int, data: bytes, content_type: str) -> None:
        self.send_response(status)
        for name, value in {
            "Content-Type": f"{content_type}; charset=utf-8", "Content-Length": str(len(data)), "Cache-Control": "no-store",
            "Content-Security-Policy": POLICY, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
        }.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status: int, value: object) -> None:
        self._reply(status, json.dumps(value).encode(), "application/json")

    def static(self, path: str) -> tuple[bytes, str] | None:
        if path not in FILES:
            return None
        name, content_type = FILES[path]
        return (STATIC / name).read_bytes(), content_type

    def do_GET(self) -> None:
        found = self.static(self.path) if self._local() else None
        self._reply(200, *found) if found else self._reply(404, b"Not found", "text/plain")

    def call(self, path: str, body: dict) -> object:
        tool, withdrawals = self.tool, self.withdrawals
        calls = {
            "/api/queue": (tool.queue, ("account",)),
            "/api/open/prepare": (tool.prepare_open, ("item", "account")),
            "/api/open/finish": (tool.finish_open, ("ticket", "signature")),
            "/api/view": (tool.view, ("item", "account")),
            "/api/decide/prepare": (tool.prepare_decision, ("item", "account", "approve", "acknowledged")),
            "/api/decide/finish": (tool.finish_decision, ("ticket", "signature")),
            "/api/skills": (withdrawals.skills, ("account",)),
            "/api/skill": (withdrawals.view, ("scope", "contentHash", "account")),
            "/api/withdraw/prepare": (withdrawals.prepare, ("scope", "contentHash", "account", "action", "acknowledged")),
            "/api/withdraw/finish": (withdrawals.finish, ("ticket", "signature")),
        }
        if path not in calls:
            raise ToolError("Unknown request.")
        function, names = calls[path]
        if not isinstance(body, dict) or set(body) != set(names):
            raise ToolError("Bad request.")
        return function(*(body[name] for name in names))

    def do_POST(self) -> None:
        if not self._local() or not hmac.compare_digest(self.headers.get("X-Review-Token", "").encode(), self.token.encode()):
            self._json(403, {"error": "Open the tool with the address it printed when it started."})
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= MAX_BODY:
                raise ToolError("Bad request.")
            self._json(200, self.call(self.path, json.loads(self.rfile.read(length))))
        except ToolError as error:
            self._json(409, {"error": str(error)})
        except ChainUnavailable:
            self._json(503, {"error": "Your chain node cannot be reached or is out of date. Nothing can be checked or decided until it works."})
        except Exception as error:
            print(f"request failed: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
            self._json(500, {"error": "Something went wrong in the tool. Its terminal window shows the cause."})

    def log_message(self, *args) -> None:
        pass


def make_server(config: dict, handler: type[Handler] = Handler) -> tuple[ThreadingHTTPServer, str]:
    """Return the server and the address to open. The token is in the fragment, which browsers do not send."""
    token = secrets.token_urlsafe(24)
    tool = ReviewTool(config)
    bound = type("BoundHandler", (handler,), {"tool": tool, "withdrawals": Withdrawals(tool), "token": token})
    server = ThreadingHTTPServer((config["host"], config["port"]), bound)
    return server, f"http://127.0.0.1:{server.server_port}/#{token}"


def main() -> None:
    server, address = make_server(json.loads(Path(sys.argv[1]).read_text()))
    print(f"Open {address}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
