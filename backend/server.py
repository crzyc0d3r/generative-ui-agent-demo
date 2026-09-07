"""HTTP front end: serves the frontend and streams agent runs.

    python -m backend.server --port 8090

Endpoints
---------
GET  /                 the frontend (static/index.html)
GET  /registry         component registry as JSON (what the frontend can render)
POST /run              {"message": "...", "flavor": "static|declarative|open-ended"}
                       -> text/event-stream of AG-UI-style events for one run
POST /decision         {"dialog_id": "...", "decision": "approve|reject"}
                       -> delivered to the run waiting on that dialog
GET  /healthz          liveness

Standard library only. Each run streams from its own handler thread; the
decision endpoint hands answers to the waiting run through the shared
DecisionBus, which is the bidirectional half of the protocol.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

from .agent import Agent
from .events import DecisionBus
from .registry import FLAVORS, registry_json

STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")


def make_handler(agent: Agent):
    class Handler(BaseHTTPRequestHandler):
        server_version = "generative-ui-agent-demo/0.1"

        def log_message(self, fmt, *args):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

        def _json(self, status: int, payload, extra: Optional[dict] = None) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            return json.loads(raw.decode("utf-8") or "{}")

        def do_GET(self):  # noqa: N802
            if self.path in ("/", "/index.html"):
                path = os.path.join(STATIC_DIR, "index.html")
                with open(path, "rb") as fh:
                    body = fh.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/registry":
                self._json(200, registry_json())
            elif self.path == "/healthz":
                self._json(200, {"ok": True, "pending_dialogs": agent.bus.pending()})
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            try:
                body = self._read_json()
            except ValueError as exc:
                self._json(400, {"error": f"invalid JSON: {exc}"})
                return
            if self.path == "/decision":
                dialog_id, decision = body.get("dialog_id"), body.get("decision")
                if not dialog_id or decision not in ("approve", "reject"):
                    self._json(400, {"error": "dialog_id and decision (approve|reject) are required"})
                    return
                agent.bus.submit(dialog_id, {"decision": decision, "payload": body.get("payload")})
                self._json(200, {"ok": True})
                return
            if self.path != "/run":
                self._json(404, {"error": "not found"})
                return
            message = (body.get("message") or "").strip()
            flavor = body.get("flavor") or "static"
            if not message:
                self._json(400, {"error": "'message' is required"})
                return
            if flavor not in FLAVORS:
                self._json(400, {"error": f"flavor must be one of {list(FLAVORS)}"})
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            try:
                for event in agent.run(message, flavor, run_id=body.get("run_id")):
                    self.wfile.write(event.to_sse().encode("utf-8"))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass  # client went away; the run simply stops streaming

    return Handler


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--pace", type=float, default=0.04, help="seconds between streamed chunks (0 = as fast as possible)")
    parser.add_argument("--decision-timeout", type=float, default=120.0, help="seconds a run waits for a dialog answer")
    args = parser.parse_args(argv)

    agent = Agent(DecisionBus(), pace_s=args.pace, decision_timeout_s=args.decision_timeout)
    httpd = ThreadingHTTPServer((args.host, args.port), make_handler(agent))
    print(f"generative UI demo on http://{args.host}:{args.port}  (flavors: {', '.join(FLAVORS)})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
