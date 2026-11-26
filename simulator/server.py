"""Two ways in: an HTTP server (Docker, the running service points DIRECT_*_URL at it) and an httpx transport
(backtests in one process, no network).

    python -m simulator --scenario simulator/scenarios/sendonate.json --port 8765           # real time
    python -m simulator --scenario ... --manual   # the clock moves only by POST /sim/advance {"hours": 24}
"""

import argparse
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

from .account import Account
from .api import handle
from .scenario import Scenario

LOCK = threading.Lock()  # one account, one market: requests are served one at a time


class SimTransport(httpx.BaseTransport):
    def __init__(self, account: Account):
        self.account = account

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        with LOCK:
            status, headers, text = handle(
                self.account, request.method, request.url.path, dict(request.headers), request.read()
            )
        return httpx.Response(status, headers=headers, content=text.encode(), request=request)


def serve(account: Account, host: str, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def _run(self):
            size = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(size) if size else b""
            with LOCK:
                status, headers, text = handle(account, self.command, self.path, dict(self.headers), body)
            data = text.encode()
            self.send_response(status)
            self.send_header("Content-Type", headers.pop("Content-Type", "application/json; charset=utf-8"))
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_POST = do_GET = _run

        def log_message(self, fmt, *args):  # one short line a call
            print(f"{account.now:%d.%m %H:%M} {self.command} {self.path} {args[1] if len(args) > 1 else ''}")

    ThreadingHTTPServer((host, port), Handler).serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m simulator")
    parser.add_argument("--scenario", help="scenario JSON; the default market without it")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--manual", action="store_true", help="the clock moves only by /sim/advance")
    args = parser.parse_args()
    scenario = Scenario.load(args.scenario) if args.scenario else Scenario()
    account = Account(scenario, realtime=not args.manual)
    print(f"Direct simulator «{scenario.name}» on {args.host}:{args.port}, {len(account.universe)} queries")
    serve(account, args.host, args.port)
