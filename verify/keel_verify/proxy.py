"""Scripted fault-injecting reverse proxy for the independent verifier.

The verifier's write traffic goes through this proxy so that a *lost first
response* can be produced at the transport layer while the upstream gateway has
already committed the request. The proxy keeps an independent JSONL timeline
(received / upstream response / disposition) that corroborates the client
timeline and the two station journals.

Control plane (not forwarded):
  POST /__fault/arm   {"match_request": str, "mode": "drop_response"|"delay_response",
                       "delay_ms": int, "hold_ms": int, "once": bool}
  POST /__fault/clear
  GET  /__fault/state
"""

from __future__ import annotations

import argparse
import json
import threading
import time
import uuid
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "content-length",
    "content-encoding", "host", "x-verify-attempt",
}


class ProxyState:
    def __init__(self, upstream: str, log_path: str | None):
        parts = urlsplit(upstream)
        self.upstream_host = parts.hostname or "127.0.0.1"
        self.upstream_port = parts.port or (443 if parts.scheme == "https" else 80)
        self.upstream_scheme = parts.scheme
        self.log_path = log_path
        self._fh = open(log_path, "a", buffering=1, encoding="utf-8") if log_path else None
        self.lock = threading.Lock()
        self.rules: list[dict[str, Any]] = []
        self.attempts: list[dict[str, Any]] = []

    def log(self, event: dict[str, Any]) -> None:
        event.setdefault("ts_ns", time.time_ns())
        with self.lock:
            self.attempts.append(event)
            if self._fh is not None:
                self._fh.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
                self._fh.flush()

    def arm(self, rule: dict[str, Any]) -> dict[str, Any]:
        rule = {**rule, "rule_id": f"R{uuid.uuid4().hex[:10]}", "armed_ns": time.time_ns(),
                "hits": 0, "active": True}
        with self.lock:
            self.rules.append(rule)
        self.log({"phase": "rule_armed", **rule})
        return rule

    def clear(self) -> None:
        with self.lock:
            self.rules.clear()

    def match(self, request_field: str | None) -> dict[str, Any] | None:
        if not request_field:
            return None
        with self.lock:
            for rule in self.rules:
                if rule.get("active") and rule.get("match_request") == request_field:
                    rule["hits"] += 1
                    if rule.get("once", True):
                        rule["active"] = False
                    return dict(rule)
        return None

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {"rules": [dict(r) for r in self.rules],
                    "attempts": list(self.attempts[-200:])}

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()


def make_handler(state: ProxyState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet stderr
            return

        def _send_json(self, status: int, obj: dict[str, Any]) -> None:
            data = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
            self.close_connection = True

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/__fault/"):
                if self.path == "/__fault/state":
                    self._send_json(200, state.snapshot())
                else:
                    self._send_json(404, {"error": "unknown_control_path"})
                return
            self._forward(b"")

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            if self.path.startswith("/__fault/"):
                try:
                    payload = json.loads(raw.decode() or "{}")
                except json.JSONDecodeError:
                    self._send_json(400, {"error": "bad_json"})
                    return
                if self.path == "/__fault/arm":
                    rule = state.arm(payload)
                    self._send_json(200, {"ok": True, "rule": rule})
                elif self.path == "/__fault/clear":
                    state.clear()
                    self._send_json(200, {"ok": True})
                else:
                    self._send_json(404, {"error": "unknown_control_path"})
                return
            self._forward(raw)

        def do_PUT(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            self._forward(self.rfile.read(length) if length else b"")

        def do_DELETE(self) -> None:  # noqa: N802
            self._forward(b"")

        def _forward(self, body: bytes) -> None:
            proxy_attempt_id = self.headers.get("X-Verify-Attempt") or f"P{uuid.uuid4().hex[:12]}"
            request_field: str | None = None
            try:
                if body:
                    request_field = json.loads(body.decode("utf-8")).get("request")
            except (UnicodeDecodeError, json.JSONDecodeError):
                request_field = None

            state.log({"phase": "received", "proxy_attempt_id": proxy_attempt_id,
                       "client_attempt_id": self.headers.get("X-Verify-Attempt"),
                       "method": self.command, "path": self.path, "request": request_field})
            rule = state.match(request_field)

            headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP}
            t0 = time.perf_counter_ns()
            try:
                conn = HTTPConnection(state.upstream_host, state.upstream_port, timeout=20)
                conn.request(self.command, self.path, body=body, headers=headers)
                upstream = conn.getresponse()
                data = upstream.read()
                up_status = upstream.status
                up_reason = upstream.reason
                up_headers = upstream.getheaders()
                conn.close()
            except Exception as exc:  # noqa: BLE001 - record and surface 502
                state.log({"phase": "upstream_error", "proxy_attempt_id": proxy_attempt_id,
                           "error": f"{type(exc).__name__}: {exc}",
                           "upstream_ms": round((time.perf_counter_ns() - t0) / 1e6, 3)})
                self._send_json(502, {"error": "proxy_upstream_error", "detail": str(exc)})
                return
            up_ms = round((time.perf_counter_ns() - t0) / 1e6, 3)
            state.log({"phase": "upstream_response", "proxy_attempt_id": proxy_attempt_id,
                       "upstream_status": up_status, "upstream_bytes": len(data),
                       "upstream_ms": up_ms,
                       "rule_id": (rule or {}).get("rule_id")})

            mode = (rule or {}).get("mode")
            if mode == "drop_response":
                # Upstream already committed. Hold the client socket open past the
                # client read timeout, then close without any response bytes.
                hold_ms = int(rule.get("hold_ms", 2600))
                state.log({"phase": "response_dropped", "proxy_attempt_id": proxy_attempt_id,
                           "client_attempt_id": self.headers.get("X-Verify-Attempt"),
                           "request": request_field, "rule_id": (rule or {}).get("rule_id"),
                           "hold_ms": hold_ms, "note": "upstream response withheld from client"})
                time.sleep(hold_ms / 1000.0)
                self.close_connection = True
                return

            if mode == "delay_response":
                delay_ms = int(rule.get("delay_ms", 120))
                time.sleep(delay_ms / 1000.0)
                disposition = "delayed"
            else:
                delay_ms = 0
                disposition = "forwarded"

            self.send_response(up_status, up_reason)
            for key, value in up_headers:
                if key.lower() in HOP_BY_HOP or key.lower() in ("content-type",):
                    continue
                self.send_header(key, value)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Verify-Proxy", "spankeel-fault-proxy/1")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                state.log({"phase": "client_gone", "proxy_attempt_id": proxy_attempt_id})
                self.close_connection = True
                return
            state.log({"phase": "relayed", "proxy_attempt_id": proxy_attempt_id,
                       "disposition": disposition, "delay_ms": delay_ms,
                       "relay_ms": round((time.perf_counter_ns() - t0) / 1e6, 3)})
            self.close_connection = True

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Spankeel fault-injecting verification proxy")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=18120)
    parser.add_argument("--upstream", default="http://gateway:8080")
    parser.add_argument("--log", default=None)
    args = parser.parse_args()

    state = ProxyState(args.upstream, args.log)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    print(json.dumps({"proxy": "spankeel-fault-proxy", "listen": f"{args.host}:{args.port}",
                      "upstream": args.upstream, "log": args.log}), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        state.close()


if __name__ == "__main__":
    main()
