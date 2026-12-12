"""Append-only client timeline and instrumented HTTP transport.

Every HTTP attempt made by the independent verifier is captured here with
monotonic duration, wall-clock epoch nanoseconds, a stable attempt id, the
logical API request number, the scenario phase, and a classified transport
outcome (http_response / timeout / connection_error).
"""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any


def wall_iso(epoch_ns: int | None = None) -> str:
    if epoch_ns is None:
        epoch_ns = time.time_ns()
    return datetime.fromtimestamp(epoch_ns / 1_000_000_000, tz=timezone.utc).isoformat()


def classify_error(exc: BaseException) -> dict[str, Any]:
    """Classify a transport exception without conflating delay with loss."""
    seen = []
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.append(id(cur))
        if isinstance(cur, (socket.timeout, TimeoutError)):
            return {"outcome": "timeout", "error_type": type(exc).__name__,
                    "error": f"{type(cur).__name__}: {cur}"}
        cur = cur.__cause__ or cur.__context__
    text = f"{type(exc).__name__}: {exc}"
    if "timed out" in text.lower():
        return {"outcome": "timeout", "error_type": type(exc).__name__, "error": text}
    if isinstance(exc, urllib.error.URLError):
        return {"outcome": "connection_error", "error_type": type(exc).__name__, "error": text}
    return {"outcome": "error", "error_type": type(exc).__name__, "error": text}


class Timeline:
    """Thread-safe ordered timeline that also streams JSONL."""

    def __init__(self, jsonl_path: str | None = None):
        self._lock = threading.Lock()
        self.entries: list[dict[str, Any]] = []
        self._seq = 0
        self._attempt = 0
        self._fh = open(jsonl_path, "a", buffering=1, encoding="utf-8") if jsonl_path else None

    def new_attempt_id(self) -> str:
        with self._lock:
            self._attempt += 1
            return f"A{self._attempt:05d}"

    def add(self, entry: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            entry["seq"] = self._seq
            entry.setdefault("recorded_at_ns", time.time_ns())
            entry.setdefault("wall", wall_iso(entry["recorded_at_ns"]))
            self.entries.append(entry)
            if self._fh is not None:
                self._fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
            return entry

    def marker(self, kind: str, **fields: Any) -> dict[str, Any]:
        return self.add({"kind": "client_marker", "marker": kind, **fields})

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()

    def by_logical_request(self, request: str) -> list[dict[str, Any]]:
        return [e for e in self.entries if e.get("logical_request") == request]


def http_call(
    timeline: Timeline,
    *,
    base: str,
    api_path: str,
    method: str = "POST",
    body: dict[str, Any] | None = None,
    timeout_s: float = 8.0,
    attempt_id: str | None = None,
    logical_request: str | None = None,
    case_id: str | None = None,
    phase: str | None = None,
    pool: str | None = None,
    category: str = "write",
    perf_population: bool = False,
    fault_tag: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Perform one black-box HTTP call and append a full attempt record."""
    attempt_id = attempt_id or timeline.new_attempt_id()
    url = base.rstrip("/") + "/api" + api_path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json", "Connection": "close",
               "X-Verify-Attempt": attempt_id}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=data, headers=headers, method=method)

    start_perf = time.perf_counter_ns()
    start_epoch = time.time_ns()
    entry: dict[str, Any] = {
        "kind": "http_attempt",
        "attempt_id": attempt_id,
        "logical_request": logical_request or (body or {}).get("request"),
        "case_id": case_id,
        "phase": phase,
        "pool": pool,
        "category": category,
        "method": method,
        "api_path": api_path,
        "url": url,
        "request_body": body,
        "timeout_ms": round(timeout_s * 1000),
        "started_ns": start_epoch,
        "started_wall": wall_iso(start_epoch),
        "perf_population": perf_population,
        "fault_tag": fault_tag,
    }
    status: int | None = None
    payload: Any = None
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            status = resp.status
            raw = resp.read()
            try:
                payload = json.loads(raw.decode("utf-8")) if raw else None
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = {"_raw": raw[:500].decode("utf-8", "replace")}
        outcome = {"outcome": "http_response", "error_type": None, "error": None}
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read()
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {"_raw": raw[:500].decode("utf-8", "replace")}
        outcome = {"outcome": "http_error", "error_type": type(exc).__name__,
                   "error": f"HTTP {exc.code}"}
    except BaseException as exc:  # noqa: BLE001 - record every transport failure
        outcome = classify_error(exc)

    end_perf = time.perf_counter_ns()
    end_epoch = time.time_ns()
    entry.update({
        "ended_ns": end_epoch,
        "ended_wall": wall_iso(end_epoch),
        "duration_ms": round((end_perf - start_perf) / 1_000_000, 3),
        "http_status": status,
        "response": payload,
        "transport": outcome,
    })
    timeline.add(entry)
    return entry


def get_json(base: str, api_path: str, timeout_s: float = 10.0, *,
             api_prefix: bool = True) -> Any:
    """Plain JSON GET for independent station reads (not part of write timeline).

    `api_path` is the path after `/api` for Spankeel data endpoints; pass
    `api_prefix=False` for root-level endpoints such as `/health`.
    """
    url = base.rstrip("/") + ("/api" if api_prefix else "") + api_path
    with urllib.request.urlopen(url, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post_json(url: str, body: dict[str, Any], timeout_s: float = 5.0) -> tuple[int, Any]:
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())
