import requests, time, random

alerts = [
    {"source": "online_monitor", "student_id": "S001", "type": "tab_switch",
     "severity": "high", "detail": "Opened ChatGPT", "confidence": 0.95},
    {"source": "camera", "student_id": "S002", "type": "phone",
     "severity": "critical", "detail": "Phone detected (conf: 0.87)", "confidence": 0.87},
    {"source": "online_monitor", "student_id": "S003", "type": "copy_paste",
     "severity": "medium", "detail": "Ctrl+C → Ctrl+V within 4s", "confidence": 1.0},
    {"source": "iot", "student_id": "S001", "type": "ble_device",
     "severity": "high", "detail": "iPhone 13 detected 1.2m away", "confidence": 0.91},
    {"source": "camera", "student_id": "S004", "type": "head_rotation",
     "severity": "medium", "detail": "Looking left 7s", "confidence": 0.72},
]

while True:
    alert = random.choice(alerts)
    r = requests.post("http://127.0.0.1:5050/api/alert", json=alert)
    print(f"Sent: {alert['type']} from {alert['source']}")
    time.sleep(2)  # new alert every 2 seconds