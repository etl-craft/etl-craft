"""A standard-library probe listener, with no API or UI dependency."""

import json
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from etl_craft.config.model import parse_api_address
from etl_craft.controller.supervisor import serve
from etl_craft.core.http import bind_api_address
from etl_craft.engine.metrics import install
from etl_craft.services.operations import OperationContext, to_json
from etl_craft.services.operations.metrics import scrape
from etl_craft.services.operations.processes import NotReady, ReadinessProbe, probe


def serve_health(ctx: OperationContext, stop: threading.Event) -> None:
    """Bind probes first, supervise in the main thread, and close the listener on exit."""
    host, port = parse_api_address(ctx.config.api_address)
    install(ctx.engine)
    listener = bind_api_address(host, port)
    readiness = ReadinessProbe(ctx)

    class Handler(BaseHTTPRequestHandler):
        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(5)

        def do_GET(self) -> None:
            if self.path == "/metrics":
                result = scrape(ctx)
                body = result.body.encode()
                self.send_response(result.status)
                self.send_header("Content-Type", result.content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path in {"/health", "/health/live"}:
                self._json(200, to_json(probe()))
            elif self.path == "/health/ready":
                readiness_result = readiness()
                if isinstance(readiness_result, NotReady):
                    self._json(503, {"message": readiness_result.message})
                else:
                    self._json(200, to_json(readiness_result))
            else:
                self.send_error(404)

        def _json(self, status: int, payload: object) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def send_error(
            self, code: int, message: str | None = None, explain: str | None = None
        ) -> None:
            if code == HTTPStatus.NOT_IMPLEMENTED and self.path not in {
                "/health",
                "/health/live",
                "/health/ready",
                "/metrics",
            }:
                super().send_error(HTTPStatus.NOT_FOUND)
                return
            super().send_error(code, message, explain)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer((host, port), Handler, bind_and_activate=False)
    server.socket.close()
    server.socket = listener
    server.server_address = listener.getsockname()
    server.server_activate()
    thread = threading.Thread(target=server.serve_forever, name="etl-craft-health", daemon=True)
    thread.start()
    try:
        serve(ctx, stop)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
