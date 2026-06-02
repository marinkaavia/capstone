#!/usr/bin/env python3
"""Send detector_payload.example.json events to the app.py /api/alert endpoint.

See also ``Cheating-Surveillance-System/dashboard_bridge.py`` + ``run_surveillance.py``
for the live AI proctor client using the same JSON / multipart alert contract.
"""

import json
import sys
import urllib.error
import urllib.request

PAYLOAD_FILE = "detector_payload.example.json"
API_URL = "http://127.0.0.1:5050/api/alert"

# Map teammate's risk_level to app.py severity values
SEVERITY_MAP = {
    "LOW": "low",
    "MEDIUM": "medium",
    "HIGH": "high",
    "CRITICAL": "critical",
}


def map_event_to_alert(event: dict) -> dict:
    risk_level = event.get("risk_level", "LOW").upper()
    return {
        "source": event.get("source", "detector"),
        "student_id": str(event.get("student_id", "unknown")),
        "type": event.get("event_type", "unknown"),
        "severity": SEVERITY_MAP.get(risk_level, risk_level.lower()),
        "detail": event.get("details", ""),
        "confidence": min(1.0, event.get("risk_score", 0) / 10.0),
    }


def post_alert(alert: dict) -> tuple[int, str]:
    body = json.dumps(alert).encode("utf-8")
    req = urllib.request.Request(
        API_URL,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.getcode(), resp.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def main() -> int:
    with open(PAYLOAD_FILE, encoding="utf-8") as f:
        events = json.load(f)

    if not isinstance(events, list):
        print("[error] Expected a JSON array in the payload file.")
        return 1

    ok = 0
    for i, event in enumerate(events):
        alert = map_event_to_alert(event)
        status, text = post_alert(alert)
        if 200 <= status < 300:
            result = json.loads(text)
            print(f"[{i+1}/{len(events)}] OK  id={result.get('id')}  type={alert['type']}")
            ok += 1
        else:
            print(f"[{i+1}/{len(events)}] FAIL  status={status}  body={text}")

    print(f"\nDone: {ok}/{len(events)} alerts sent successfully.")
    print("Open http://127.0.0.1:5050 to see the dashboard.")
    return 0 if ok == len(events) else 1


if __name__ == "__main__":
    raise SystemExit(main())
