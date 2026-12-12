"""Independent reconstruction of the two persistent station journals.

Uses only the public black-box endpoint
``GET /api/pools/{pool}/replicas/{site}/events`` (paged). It verifies sequence
contiguity, the SHA-256 parent/digest chain, equality of the two independent
station histories, request uniqueness, and replays the receipt changes to
reconstruct the live extent set.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .timeline import get_json

SITES = ("flint", "mica")


def canonical_pack(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, sort_keys=True)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_pack(value).encode("utf-8")).hexdigest()


def event_digest(event: dict[str, Any]) -> str:
    return digest({k: v for k, v in event.items() if k != "digest"})


def fetch_chain(read_base: str, pool: str, site: str) -> tuple[int, list[dict[str, Any]]]:
    """Return (tip_sequence, ordered events) for one station via HTTP."""
    events: list[dict[str, Any]] = []
    after = 0
    through = 0
    for _ in range(10000):  # hard pagination bound
        page = get_json(read_base, f"/pools/{pool}/replicas/{site}/events?after={after}&limit=100")
        through = int(page["through"])
        batch = page.get("events", [])
        if not batch:
            break
        events.extend(batch)
        last_seq = int(batch[-1]["receipt"]["sequence"])
        if last_seq >= through:
            break
        after = last_seq
    return through, events


def validate_chain(events: list[dict[str, Any]]) -> list[str]:
    problems: list[str] = []
    previous_digest = ""
    seen_requests: set[str] = set()
    for index, event in enumerate(events, start=1):
        receipt = event.get("receipt", {})
        seq = receipt.get("sequence")
        if seq != index:
            problems.append(f"sequence gap/order at index {index}: receipt.sequence={seq}")
        if event.get("parent") != previous_digest:
            problems.append(f"event seq {seq}: parent {event.get('parent')!r} != tip {previous_digest!r}")
        if event_digest(event) != event.get("digest"):
            problems.append(f"event seq {seq}: digest mismatch")
        req = receipt.get("request")
        if req in seen_requests:
            problems.append(f"duplicate request {req} in chain")
        seen_requests.add(req)
        previous_digest = event.get("digest", "")
    return problems


def reconstruct(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Replay receipt changes exactly like the storage ledger does."""
    occupied: dict[str, dict[str, Any]] = {}
    receipts: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for event in events:
        receipt = event["receipt"]
        req = receipt["request"]
        receipts[req] = receipt
        order.append(req)
        for extent in receipt.get("changes", []):
            grip = extent["grip"]
            if extent.get("phase") in ("expired", "released"):
                occupied.pop(grip, None)
            else:
                if extent["lo"] % extent["alignment"] != 0:
                    raise ValueError(f"extent {grip} at {extent['lo']} not aligned to {extent['alignment']}")
                occupied[grip] = dict(extent)
    return {"occupied": occupied, "receipts": receipts, "request_order": order}


def fetch_pool_ledger(read_base: str, pool: str) -> dict[str, Any]:
    ledger: dict[str, Any] = {"pool": pool, "sites": {}}
    for site in SITES:
        through, events = fetch_chain(read_base, pool, site)
        problems = validate_chain(events)
        rebuilt = reconstruct(events)
        ledger["sites"][site] = {
            "through": through,
            "event_count": len(events),
            "events": events,
            "chain_problems": problems,
            "receipts": rebuilt["receipts"],
            "occupied": rebuilt["occupied"],
            "request_order": rebuilt["request_order"],
            "head_digest": events[-1]["digest"] if events else "",
        }
    flint = ledger["sites"]["flint"]
    mica = ledger["sites"]["mica"]
    ledger["histories_equal"] = flint["events"] == mica["events"]
    ledger["chain_ok"] = not flint["chain_problems"] and not mica["chain_problems"]
    ledger["receipts"] = flint["receipts"] if ledger["histories_equal"] else {}
    ledger["occupied"] = flint["occupied"] if ledger["histories_equal"] else {}
    return ledger


def live_layout(read_base: str, pool: str, alignment: int = 16) -> dict[str, Any]:
    return get_json(read_base, f"/pools/{pool}/layout?alignment={alignment}")


def layout_matches_occupied(layout_extents: list[dict[str, Any]],
                            occupied: dict[str, dict[str, Any]]) -> tuple[bool, list[str]]:
    expected = sorted(occupied.values(), key=lambda row: (row["lo"], row["hi"], row["grip"]))
    actual = sorted(layout_extents, key=lambda row: (row["lo"], row["hi"], row["grip"]))
    diffs: list[str] = []
    if len(expected) != len(actual):
        diffs.append(f"extent count layout={len(actual)} reconstructed={len(expected)}")
    for i, (a, b) in enumerate(zip(actual, expected)):
        fields = ("grip", "owner", "lo", "hi", "alignment", "deadline", "phase")
        for key in fields:
            if a.get(key) != b.get(key):
                diffs.append(f"extent[{i}] {key}: layout={a.get(key)!r} ledger={b.get(key)!r}")
    return not diffs, diffs


def wait_compare_matched(read_base: str, pool: str, timeout_s: float = 20.0,
                         interval_s: float = 0.025) -> dict[str, Any]:
    deadline = time_monotonic() + timeout_s
    last: dict[str, Any] = {}
    while time_monotonic() < deadline:
        last = get_json(read_base, f"/pools/{pool}/compare")
        if last.get("matched"):
            return last
        import time
        time.sleep(interval_s)
    return last


def time_monotonic() -> float:
    import time
    return time.monotonic()
