#!/usr/bin/env bash
# /mobile camera → project/webcam_model_share → dashboard alerts
set -euo pipefail
cd "$(dirname "$0")/.."

export WEBCAM_MODEL_SHARE_PATH="${WEBCAM_MODEL_SHARE_PATH:-$(pwd)/webcam_model_share}"
export MOBILE_AI_PIPELINE=1
export PROCTOR_API_URL="${PROCTOR_API_URL:-http://127.0.0.1:5050}"
export PROCTOR_INGEST_URL="${PROCTOR_INGEST_URL:-http://127.0.0.1:5050}"
export PROCTOR_ALERT_SOURCE="${PROCTOR_ALERT_SOURCE:-webcam}"
export WEBCAM_MODEL_CHECK_INTERVAL_S="${WEBCAM_MODEL_CHECK_INTERVAL_S:-1}"

if [[ ! -d "$WEBCAM_MODEL_SHARE_PATH/app" ]]; then
  echo "ERROR: webcam_model_share/app not found at $WEBCAM_MODEL_SHARE_PATH"
  exit 1
fi

if [[ -f venv/bin/activate ]]; then
  # shellcheck source=/dev/null
  source venv/bin/activate
fi

echo "ExamShield — /mobile → webcam_model_share → dashboard"
echo "  Model:  $WEBCAM_MODEL_SHARE_PATH"
echo "  Phone:  ${PROCTOR_API_URL:-http://127.0.0.1:5050}/mobile"
echo "  Debug:  ${PROCTOR_INGEST_URL}/api/mobile/pipeline/status"
echo ""

exec python app.py
