"""Independent localhost viewer; no model runtime, company client or write endpoints."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from wasel_core.memory.database import MemoryFailure, MemoryNotFound
from wasel_core.memory.history_view import HistoryView
from wasel_runtime.history_page import STYLE, page


class HistoryServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, view, port=0):
        self.view = view
        super().__init__(("127.0.0.1", port), HistoryHandler)


class HistoryHandler(BaseHTTPRequestHandler):
    server_version = "WASELHistory"
    sys_version = ""

    def log_message(self, *_args):
        pass  # Never log customer searches or references.

    def send(self, status, content, content_type="text/html; charset=utf-8"):
        payload = content.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'self'; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(payload)

    def local_request(self):
        port = self.server.server_port
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return False
        if self.headers.get("Sec-Fetch-Site") not in (None, "none", "same-origin"):
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")

    def do_GET(self):
        if not self.local_request():
            return self.send(403, "Local viewer requests only.", "text/plain; charset=utf-8")
        if len(self.path) > 4096:
            return self.send(414, "Request too long.", "text/plain; charset=utf-8")
        url = urlsplit(self.path)
        if url.path == "/style.css" and not url.query:
            return self.send(200, STYLE, "text/css; charset=utf-8")
        if url.path != "/" or url.scheme or url.netloc:
            return self.send(404, "Not found.", "text/plain; charset=utf-8")
        try:
            params = parse_qs(url.query, keep_blank_values=True, max_num_fields=2)
            if set(params) - {"q", "order"} or any(len(v) != 1 for v in params.values()):
                raise ValueError("invalid parameters")
            query = params.get("q", [""])[0]
            if len(query) > 200:
                raise ValueError("search too long")
            draft_id = UUID(params["order"][0]) if "order" in params else None
        except ValueError:
            return self.send(400, "Invalid order or search.", "text/plain; charset=utf-8")
        view = self.server.view
        try:
            orders, selected = view.read(draft_id, query=query)
            return self.send(200, page(view.merchant_id, orders, selected, query=query))
        except MemoryNotFound:
            return self.send(
                404,
                page(view.merchant_id, error="Confirmed order not found in this merchant scope."),
            )
        except MemoryFailure:
            return self.send(
                503,
                page(
                    view.merchant_id,
                    error=(
                        "Stored evidence could not be read or validated. "
                        "Check the database offline, then reload. "
                        "No success or failure outcome can be inferred from this error."
                    ),
                ),
            )

    def do_POST(self):
        self.close_connection = True
        self.send(405, "Read-only viewer. Only GET is supported.", "text/plain; charset=utf-8")

    do_PUT = do_POST
    do_PATCH = do_POST
    do_DELETE = do_POST


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--merchant", required=True)
    parser.add_argument(
        "--dataset",
        choices=["synthetic"],
        required=True,
        help="Operator assertion: use invented data only; not data detection.",
    )
    parser.add_argument("--port", type=int, default=8770)
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    try:
        view = HistoryView(args.database, args.merchant, dataset=args.dataset)
        server = HistoryServer(view, args.port)
    except (MemoryFailure, ValueError, OSError):
        parser.exit(
            2, "Cannot open viewer. Check the database, schema, merchant and port offline.\n"
        )
    print(f"WASEL read-only synthetic history: http://127.0.0.1:{server.server_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
