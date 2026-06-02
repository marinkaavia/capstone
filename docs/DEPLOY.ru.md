# Деплой ExamShield: macOS + venv + Cloudflare Tunnel

Без Docker. Приложение слушает `http://127.0.0.1:5050`; публичный HTTPS даёт Cloudflare Tunnel.

---

## 1. Запуск приложения (macOS)

```bash
cd /path/to/project
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
pip install -r webcam_model_share/requirements.txt

./scripts/run_webcam_model_mobile.sh
```

Проверка локально:

```bash
curl -s http://127.0.0.1:5050/api/health
curl -s http://127.0.0.1:5050/api/mobile/pipeline/status | python3 -m json.tool
```

---

## 2. Публичный доступ — Cloudflare Tunnel

В отдельном терминале (приложение должно уже работать на порту 5050):

```bash
cloudflared tunnel run --token <ваш_токен>
```

В панели Cloudflare укажите Public Hostname → `http://localhost:5050` (или `http://127.0.0.1:5050`).

| Кто | URL |
|-----|-----|
| Dashboard | `https://ваш-домен/` |
| Телефон | `https://ваш-домен/mobile` |
| Тиммейты | `POST https://ваш-домен/api/alert` |

Камера на телефоне требует **HTTPS** (туннель даёт его автоматически).

---

## 3. Переменные окружения (опционально)

См. `.env.example`:

- `MOBILE_AI_PIPELINE=1`
- `WEBCAM_MODEL_SHARE_PATH=./webcam_model_share`
- `WEBCAM_MODEL_CHECK_INTERVAL_S=1`
- `PROCTOR_ALERT_SOURCE=webcam`

---

## 4. Данные на диске

- `alerts.sqlite3` — алерты
- `static/screenshots/` — фото с bounding boxes
- `uploads/` — загрузки

Бэкап:

```bash
tar czf examshield-backup.tar.gz alerts.sqlite3 static/screenshots uploads
```

---

## Troubleshooting

```bash
# логи — в терминале, где запущен ./scripts/run_webcam_model_mobile.sh
curl -s http://127.0.0.1:5050/api/mobile/pipeline/status | python3 -m json.tool
```

Если dashboard пустой при активном экзамене — проверьте `exam_id` и `include_unassigned=1` в запросах API.
