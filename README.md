# ExamShield

Flask dashboard + phone camera (`/mobile`) + **`webcam_model_share/`** for AI.

The model folder lives in the project at `webcam_model_share/`. Its code is **never modified** — ExamShield only forwards mobile frames and posts alerts.

---

## Quick start

```bash
cd /path/to/project
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
pip install -r webcam_model_share/requirements.txt

./scripts/run_webcam_model_mobile.sh
```

Optional: `ngrok http 5050` for public URLs.

| URL | Purpose |
|-----|---------|
| `/` | Teacher dashboard |
| `/mobile` | Student phone camera |
| `/api/mobile/pipeline/status` | Debug: frames → model → alerts |

---

## Flow

```
/mobile camera
  → Socket.IO mobile_frame
  → frame_receiver.py (JPEG → BGR buffer)
  → webcam_model_mobile_worker.py
  → webcam_model_share/app/webcam_detection.py  (unchanged)
  → POST /api/alert (annotated evidence JPEG)
  → dashboard
```

Alerts: **phone**, **camera covered / no face** — with bounding boxes on the evidence image from the model.

---

## Layout

```
project/
├── webcam_model_share/          # ONLY AI source (do not edit from ExamShield)
├── webcam_model_mobile_worker.py
├── mobile_stream_worker.py
├── frame_receiver.py
├── app.py
└── scripts/run_webcam_model_mobile.sh
```

Teammate monitors still use `POST /api/alert` unchanged.

---

## Environment

| Variable | Default |
|----------|---------|
| `MOBILE_AI_PIPELINE` | `1` |
| `WEBCAM_MODEL_SHARE_PATH` | `./webcam_model_share` |
| `WEBCAM_MODEL_CHECK_INTERVAL_S` | `1` |
| `PROCTOR_ALERT_SOURCE` | `webcam` |
