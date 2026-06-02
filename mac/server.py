from flask import Flask, request, jsonify, render_template_string
import json
import os

app = Flask(__name__)
EVENTS_FILE = "received_events.json"

# Load existing events
if os.path.exists(EVENTS_FILE):
    with open(EVENTS_FILE, "r", encoding="utf-8") as f:
        try:
            events = json.load(f)
        except Exception:
            events = []
else:
    events = []

HTML = """
<!DOCTYPE html>
<html>
<head>
    <title>Exam Monitor</title>
    <meta http-equiv="refresh" content="5">
    <style>
        body { font-family: monospace; background: #111; color: #eee; padding: 20px; }
        h1 { color: #fff; }
        table { width: 100%; border-collapse: collapse; }
        th { background: #333; padding: 8px; text-align: left; }
        td { padding: 6px 8px; border-bottom: 1px solid #333; }
        .HIGH { color: #ff4444; font-weight: bold; }
        .MEDIUM { color: #ffaa00; }
        .LOW { color: #44ff44; }
    </style>
</head>
<body>
    <h1>Exam Monitor — Live Results</h1>
    <p>Total events: {{ events|length }} &nbsp;|&nbsp; Auto-refreshes every 5 seconds</p>
    <table>
        <tr>
            <th>Time</th>
            <th>Student</th>
            <th>Event</th>
            <th>Details</th>
            <th>Points</th>
            <th>Risk Score</th>
            <th>Risk Level</th>
        </tr>
        {% for e in events|reverse %}
        <tr>
            <td>{{ e.timestamp }}</td>
            <td>{{ e.student_id }}</td>
            <td>{{ e.event_type }}</td>
            <td>{{ e.details }}</td>
            <td>+{{ e.points }}</td>
            <td>{{ e.risk_score }}</td>
            <td class="{{ e.risk_level }}">{{ e.risk_level }}</td>
        </tr>
        {% endfor %}
    </table>
</body>
</html>
"""

@app.route("/api/alert", methods=["POST"])
def receive_alert():
    data = request.get_json()
    if data:
        events.append(data)
        with open(EVENTS_FILE, "w", encoding="utf-8") as f:
            json.dump(events, f, indent=2)
    return jsonify({"status": "ok"}), 200

@app.route("/")
def dashboard():
    return render_template_string(HTML, events=events)

if __name__ == "__main__":
    print("Server running at http://localhost:5000")
    app.run(port=5000)
