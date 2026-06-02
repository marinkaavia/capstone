"""
In-process alert ingest hook (avoids HTTP loopback through ngrok for the frame forwarder).
Registered once from ``app.create_app``.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple

# Payload is pre-normalized alert dict (may include image_base64 / screenshot).
IngestFn = Callable[[Dict[str, Any]], Tuple[int, Dict[str, Any]]]

_ingest: Optional[IngestFn] = None


def register_alert_ingest(fn: IngestFn) -> None:
    global _ingest
    _ingest = fn


def ingest_alert_dict(alert: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    if _ingest is None:
        return 503, {"status": "error", "reason": "ingest_not_ready"}
    return _ingest(alert)


def ingest_ready() -> bool:
    return _ingest is not None
