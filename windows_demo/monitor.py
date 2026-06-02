import os
import time
import json
import requests
import psutil
import threading
from pynput import keyboard, mouse
import pygetwindow as gw
from datetime import datetime
import pyperclip

# =========================
# CONFIG
# =========================

ALLOWED_WINDOW_KEYWORDS = [
    "ecampus",
    "sejong",
    "세종",
    "세종대학교",
    "집현캠퍼스",
    "course",
    "assignment",
    "quiz",
    "exam",
    "class files",
    "웹프로그래밍"
]

FORBIDDEN_APPS = [
    "telegram.exe",
    "whatsapp.exe",
    "kakaotalk.exe",
    "discord.exe",
    "slack.exe",
    "line.exe",
    "wechat.exe",
]

FORBIDDEN_WINDOW_KEYWORDS = [
    "telegram",
    "chatgpt",
    "gemini",
    "claude",
    "whatsapp",
    "kakaotalk",
    "discord",
    "slack",
    "copilot",
    "grok",
    "perplexity",
    "bard",
    "chat.openai",
    "line messenger",
    "wechat",
    "naver",
]

ALLOWED_URLS = [
    "ecampus.sejong.ac.kr",
]

FORBIDDEN_URLS = [
    "chatgpt.com",
    "chat.openai.com",
    "gemini.google.com",
    "claude.ai",
    "copilot.microsoft.com",
    "perplexity.ai",
    "grok.x.com",
    "bard.google.com",
    "you.com",
    "phind.com",
    "blackbox.ai",
    "translate.google",
    "papago.naver.com",
    "deepl.com",
]

SCREENSHOT_APPS = [
    "snippingtool.exe",
    "snipsketch.exe",
    "screensketch.exe",
    "screenclippinghost.exe",
    "sharex.exe",
    "greenshot.exe",
    "lightshot.exe",
]

FORBIDDEN_EXTENSION_KEYWORDS = [
    "chatgpt",
    "claude",
    "gemini",
    "copilot",
    "gpt",
    "perplexity",
    "bard",
    "grok",
    "ai assistant",
    "ai helper",
]

AWAY_WARNING_SECONDS = 3
AWAY_SUSPICIOUS_SECONDS = 5
RAPID_SWITCH_THRESHOLD = 5
RAPID_SWITCH_WINDOW_SECONDS = 20

DEBUG_KEYS = True

# =========================
# STATE
# =========================

student_id = input("Enter student ID: ").strip()

risk_score = 0
last_window = None
RESULTS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results.json")

# Load existing events from file so previous runs are preserved
if os.path.exists(RESULTS_PATH):
    with open(RESULTS_PATH, "r", encoding="utf-8") as f:
        try:
            events = json.load(f)
        except Exception:
            events = []
else:
    events = []

exam_left_time = None
away_warning_given = False
away_penalty_given = False

detected_background_apps = set()
detected_screenshot_apps = set()
detected_background_windows = set()
detected_forbidden_urls = set()
detected_forbidden_extensions = set()

last_active_url = ""

window_switch_times = []

# =========================
# HELPERS
# =========================

def print_log(message):
    now = datetime.now().strftime("%H:%M:%S")
    print(f"[{now}] {message}")

def get_risk_level(score):
    if score >= 12:
        return "HIGH 🚨"
    elif score >= 5:
        return "MEDIUM ⚠️"
    return "LOW ✅"

def get_risk_level_plain(score):
    if score >= 12:
        return "HIGH"
    elif score >= 5:
        return "MEDIUM"
    return "LOW"

def log_event(event_type, details, points, source="screen"):
    events.append({
        "student_id": student_id,
        "timestamp": datetime.now().isoformat(),
        "event_type": event_type,
        "details": details,
        "points": points,
        "source": source,
        "risk_score": risk_score,
        "risk_level": get_risk_level_plain(risk_score),
    })

def save_results():
    with open(RESULTS_PATH, "w", encoding="utf-8") as f:
        json.dump(events, f, indent=2)

def send_alert(student_id, alert_type, severity, detail, confidence):
    try:
        requests.post(
            "https://unosmotic-roselyn-cognisant.ngrok-free.dev/api/alert",
            json={
                "source": "online_monitor",
                "student_id": student_id,
                "type": alert_type,
                "severity": severity,
                "detail": detail,
                "confidence": confidence
            },
            headers={"ngrok-skip-browser-warning": "true"},
            timeout=3
        )
    except Exception as e:
        print(f"Could not send alert: {e}")

def add_risk(points, reason):
    global risk_score
    risk_score += points
    print_log(f"{reason} (+{points})")
    print_log(f"Risk Score: {risk_score} ({get_risk_level(risk_score)})")
    log_event(reason, reason, points)
    save_results()
    send_alert(
        student_id=student_id,
        alert_type=reason,
        severity=get_risk_level_plain(risk_score),
        detail=reason,
        confidence=1.0
    )

def is_exam_window(window_title):
    if window_title:
        title = window_title.lower()
        if any(keyword.lower() in title for keyword in ALLOWED_WINDOW_KEYWORDS):
            return True
    # Also check the current active browser URL
    if last_active_url:
        url = last_active_url.lower()
        if any(allowed.lower() in url for allowed in ALLOWED_URLS):
            return True
    return False

def is_forbidden_window(window_title):
    if not window_title:
        return False
    title = window_title.lower()
    return any(keyword.lower() in title for keyword in FORBIDDEN_WINDOW_KEYWORDS)

# =========================
# KEYBOARD DETECTION
# =========================

pressed_keys = set()
last_copy_time = 0
copy_combo_active = False
paste_combo_active = False
cut_combo_active = False

# Clipboard monitoring state
_previous_clipboard = ""
_clipboard_lock = threading.Lock()

# Mouse state
_last_right_click_time = 0

def normalize_key(key):
    try:
        if key == keyboard.Key.ctrl_l or key == keyboard.Key.ctrl_r:
            return "ctrl"
        if key == keyboard.Key.shift or key == keyboard.Key.shift_r:
            return "shift"
        if key == keyboard.Key.insert:
            return "insert"
        if hasattr(key, "char") and key.char:
            return key.char.lower()
        return str(key).lower()
    except Exception:
        return str(key).lower()

def is_ctrl_pressed():
    return "ctrl" in pressed_keys

def is_shift_pressed():
    return "shift" in pressed_keys

def on_press(key):
    global last_copy_time, copy_combo_active, paste_combo_active, cut_combo_active

    key_name = normalize_key(key)
    pressed_keys.add(key_name)

    if DEBUG_KEYS:
        print_log(f"DEBUG: Key pressed = {key_name}, pressed_keys = {pressed_keys}")

    # Screenshot via Print Screen key
    try:
        if key == keyboard.Key.print_screen:
            add_risk(2, "Screenshot key (Print Screen) pressed")
    except Exception:
        pass

    try:
        ctrl = is_ctrl_pressed()
        shift = is_shift_pressed()

        # Ctrl+C or Ctrl+Insert — copy
        if ctrl and ("c" in pressed_keys or "insert" in pressed_keys) and not copy_combo_active:
            copy_combo_active = True
            last_copy_time = time.time()
            add_risk(1, "Copy detected (Ctrl+C / Ctrl+Insert)")

        # Ctrl+X — cut (also puts content in clipboard)
        if ctrl and "x" in pressed_keys and not cut_combo_active:
            cut_combo_active = True
            last_copy_time = time.time()
            add_risk(1, "Cut detected (Ctrl+X)")

        # Ctrl+V or Shift+Insert — paste
        if (ctrl and "v" in pressed_keys or shift and "insert" in pressed_keys) and not paste_combo_active:
            paste_combo_active = True
            now = time.time()
            in_exam = is_exam_window(last_window)

            if in_exam:
                # Small penalty for pasting inside the exam page
                if now - last_copy_time <= 10:
                    add_risk(2, "Copy + Paste sequence (inside exam)")
                else:
                    add_risk(1, "Paste detected (inside exam page)")
            else:
                # Big penalty for pasting outside the exam page
                if now - last_copy_time <= 10:
                    add_risk(3, "Copy + Paste sequence (outside exam)")
                else:
                    add_risk(5, "Paste detected (outside exam page)")

    except Exception as e:
        print_log(f"Keyboard error: {e}")

def on_release(key):
    global copy_combo_active, paste_combo_active, cut_combo_active

    key_name = normalize_key(key)

    if key_name in pressed_keys:
        pressed_keys.remove(key_name)

    # Reset combo locks only when CTRL is fully released (not just the letter key)
    # so holding Ctrl and pressing multiple letters doesn't drop the combo early
    if key_name == "ctrl":
        copy_combo_active = False
        paste_combo_active = False
        cut_combo_active = False

    if key_name == "shift":
        paste_combo_active = False

    if DEBUG_KEYS:
        print_log(f"DEBUG: Key released = {key_name}, pressed_keys = {pressed_keys}")

# =========================
# MOUSE DETECTION
# =========================

def on_mouse_click(_x, _y, button, pressed):
    global _last_right_click_time
    if pressed and button == mouse.Button.right:
        _last_right_click_time = time.time()

mouse_listener = mouse.Listener(on_click=on_mouse_click)
mouse_listener.start()

# =========================
# CLIPBOARD MONITOR THREAD
# =========================

def monitor_clipboard():
    """Detects copies done via right-click, menu, or any non-keyboard method.
    Also detects right-click paste by watching for clipboard usage after a right-click."""
    global _previous_clipboard, last_copy_time

    # Warm up — don't fire on whatever is already in clipboard at startup
    try:
        _previous_clipboard = pyperclip.paste()
    except Exception:
        _previous_clipboard = ""

    while True:
        try:
            current = pyperclip.paste()
            with _clipboard_lock:
                if current != _previous_clipboard and current.strip():
                    _previous_clipboard = current
                    now = time.time()
                    # Only flag if this wasn't already caught by Ctrl+C / Ctrl+X keyboard detection
                    # (give 1 second grace window so keyboard events fire first)
                    if now - last_copy_time > 1.0:
                        last_copy_time = now
                        add_risk(1, "Copy detected (right-click / context menu / other)")
                else:
                    # Clipboard content unchanged — check if a right-click paste likely occurred
                    # If right-click happened recently and clipboard has content, flag as paste
                    now = time.time()
                    if (now - _last_right_click_time < 2.0 and
                            _last_right_click_time > 0 and
                            current.strip()):
                        in_exam = is_exam_window(last_window)
                        if not in_exam:
                            add_risk(2, "Paste via right-click detected")
                        # Reset so we don't fire repeatedly on the same right-click
                        # (use a global to track whether we already flagged this right-click)
        except Exception:
            pass
        time.sleep(0.5)

clipboard_thread = threading.Thread(target=monitor_clipboard, daemon=True)
clipboard_thread.start()

# =========================
# BACKGROUND WINDOW SCANNER THREAD
# =========================

def monitor_all_windows():
    """Scans ALL open windows every 3 seconds, not just the active one."""
    global detected_background_windows
    while True:
        try:
            all_windows = gw.getAllWindows()
            current_titles = set()
            for win in all_windows:
                title = win.title.strip() if win.title else ""
                if not title:
                    continue
                if is_forbidden_window(title):
                    current_titles.add(title)
                    if title not in detected_background_windows:
                        detected_background_windows.add(title)
                        add_risk(3, f"Forbidden window open in background: {title}")
            # Clear titles that are no longer open
            detected_background_windows.intersection_update(current_titles)
        except Exception:
            pass
        time.sleep(3)

background_window_thread = threading.Thread(target=monitor_all_windows, daemon=True)
background_window_thread.start()

# =========================
# BROWSER URL MONITOR THREAD
# =========================

def monitor_browser_urls():
    """Reads browser address bars using Windows UIAutomation to catch forbidden URLs
    even when the browser tab/conversation has been renamed.
    Also tracks the active window's URL in last_active_url so is_exam_window()
    can recognize the exam site by URL even if the tab title doesn't match."""
    global detected_forbidden_urls, last_active_url
    try:
        import uiautomation as auto
    except ImportError:
        print_log("WARNING: 'uiautomation' not installed. URL detection disabled.")
        print_log("Run: pip install uiautomation")
        return

    while True:
        try:
            found_urls = set()
            active_win_title = ""
            try:
                active = gw.getActiveWindow()
                active_win_title = active.title.strip() if active and active.title else ""
            except Exception:
                pass

            desktop = auto.GetRootControl()

            for win in desktop.GetChildren():
                try:
                    class_name = win.ClassName
                    if not any(b in class_name for b in ["Chrome_WidgetWin", "Mozilla", "ApplicationFrame"]):
                        continue

                    # Search for the address bar edit control
                    # In Chrome/Edge it's typically a ToolBar > Edit control
                    address_bar = None
                    try:
                        address_bar = win.EditControl(searchDepth=8)
                    except Exception:
                        pass

                    if address_bar:
                        url = address_bar.GetValuePattern().Value
                        if url:
                            found_urls.add(url)

                            # If this browser window is the active one, update last_active_url
                            try:
                                if active_win_title and active_win_title in win.Name:
                                    last_active_url = url
                            except Exception:
                                pass

                            for forbidden in FORBIDDEN_URLS:
                                if forbidden in url.lower():
                                    if url not in detected_forbidden_urls:
                                        detected_forbidden_urls.add(url)
                                        add_risk(5, f"Forbidden URL open in browser: {url}")
                except Exception:
                    pass

            # If active window is not a browser, clear last_active_url
            if active_win_title and not any(
                b in active_win_title for b in ["Chrome", "Firefox", "Edge", "Whale", "Opera", "Brave"]
            ):
                last_active_url = ""

            # Clear URLs that are no longer open
            detected_forbidden_urls.intersection_update(found_urls)
        except Exception:
            pass
        time.sleep(2)

url_monitor_thread = threading.Thread(target=monitor_browser_urls, daemon=True)
url_monitor_thread.start()

# =========================
# CHROME EXTENSION SCANNER THREAD
# =========================

def resolve_extension_name(manifest, version_path):
    """Get the real human-readable name from a Chrome extension manifest.

    Most extensions use __MSG_appName__ localization keys instead of plain
    text names. The actual name lives in _locales/en/messages.json.
    This was the root cause of detection not working — we were seeing
    __MSG_xxx__ and skipping it thinking it was an internal Chrome extension."""
    name = manifest.get("name", "")

    if not name.startswith("__MSG_"):
        return name  # plain name, use directly

    # Extract the key: __MSG_appName__ → appName
    key = name[6:-2]

    # Try common English locale folders
    for locale in ["en", "en_US", "en_GB"]:
        messages_path = os.path.join(version_path, "_locales", locale, "messages.json")
        try:
            with open(messages_path, "r", encoding="utf-8", errors="ignore") as f:
                messages = json.load(f)
            # Chrome message keys are case-insensitive — build a lowercase lookup map
            messages_lower = {k.lower(): v for k, v in messages.items()}
            if key.lower() in messages_lower:
                return messages_lower[key.lower()].get("message", "")
        except Exception:
            pass

    return ""  # could not resolve — skip this extension


def get_chrome_extension_dirs():
    """Returns all Chrome profile Extension folders found on this machine.
    Chrome stores extensions per profile: Default, Profile 1, Profile 2, etc.
    Only scanning Default was missing extensions installed in other profiles."""
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    chrome_user_data = os.path.join(local_app_data, "Google", "Chrome", "User Data")
    dirs = []
    if not os.path.isdir(chrome_user_data):
        return dirs
    for profile in os.listdir(chrome_user_data):
        ext_path = os.path.join(chrome_user_data, profile, "Extensions")
        if os.path.isdir(ext_path):
            dirs.append(ext_path)
    return dirs


def monitor_chrome_extensions():
    """Scans Chrome's on-disk extension manifests every 30 seconds.
    Reads manifest.json for every installed extension and flags any whose
    name matches a forbidden AI keyword. Works regardless of whether the
    student installs or removes our own extension — Chrome always keeps
    these files on disk as long as the extension is installed."""
    global detected_forbidden_extensions

    while True:
        try:
            extension_dirs = get_chrome_extension_dirs()

            if not extension_dirs:
                print_log("DEBUG EXT: Chrome Extensions folder not found — Chrome may not be installed")
                time.sleep(30)
                continue

            print_log(f"DEBUG EXT: Scanning {len(extension_dirs)} Chrome profile(s)...")

            for extensions_root in extension_dirs:
                # Each sub-folder is an extension ID; inside it are version folders
                for ext_id in os.listdir(extensions_root):
                    ext_path = os.path.join(extensions_root, ext_id)
                    if not os.path.isdir(ext_path):
                        continue

                    # There may be multiple version folders; check all of them
                    for version_folder in os.listdir(ext_path):
                        version_path = os.path.join(ext_path, version_folder)
                        manifest_path = os.path.join(version_path, "manifest.json")
                        if not os.path.isfile(manifest_path):
                            continue

                        try:
                            with open(manifest_path, "r", encoding="utf-8", errors="ignore") as f:
                                manifest = json.load(f)

                            # Resolve real name — handles __MSG_xxx__ localization keys
                            ext_name = resolve_extension_name(manifest, version_path).lower()

                            if not ext_name:
                                continue  # could not determine name — skip

                            print_log(f"DEBUG EXT: {ext_name}")

                        except Exception:
                            continue  # Unreadable manifest — skip to next

                        # Keyword check is OUTSIDE the manifest try/except so errors
                        # in add_risk (e.g. save_results failing) are not silently swallowed
                        for keyword in FORBIDDEN_EXTENSION_KEYWORDS:
                            if keyword in ext_name:
                                print_log(f"DEBUG EXT MATCH: '{keyword}' found in '{ext_name}'")
                                if ext_id not in detected_forbidden_extensions:
                                    detected_forbidden_extensions.add(ext_id)
                                    add_risk(5, f"Forbidden AI extension installed: {ext_name}")
                                else:
                                    print_log(f"DEBUG EXT: already reported {ext_name}, skipping")
                                break

        except Exception:
            pass

        time.sleep(30)

chrome_ext_thread = threading.Thread(target=monitor_chrome_extensions, daemon=True)
chrome_ext_thread.start()

# =========================
# START LISTENER
# =========================

listener = keyboard.Listener(on_press=on_press, on_release=on_release)
listener.start()

save_results()  # create results.json immediately on startup
print("Monitoring started...\n")

# =========================
# MAIN LOOP
# =========================

while True:
    try:
        window = gw.getActiveWindow()
        current_window = window.title.strip() if window and window.title else ""

        # -------------------------
        # ACTIVE WINDOW CHANGED
        # -------------------------
        if current_window != last_window and current_window != "":
            print_log(f"Switched to: {current_window}")

            if is_exam_window(current_window):
                print_log("Detected as EXAM window")
            elif is_forbidden_window(current_window):
                print_log("Detected as FORBIDDEN window")
            else:
                print_log("Detected as NON-EXAM window")

            last_window = current_window

            now_ts = time.time()
            window_switch_times.append(now_ts)
            window_switch_times = [
                t for t in window_switch_times
                if now_ts - t <= RAPID_SWITCH_WINDOW_SECONDS
            ]

            if len(window_switch_times) >= RAPID_SWITCH_THRESHOLD:
                add_risk(2, "Rapid window switching detected")
                window_switch_times.clear()

            if is_forbidden_window(current_window):
                add_risk(5, f"Forbidden window actively used: {current_window}")

        # -------------------------
        # EXAM PAGE / AWAY TIMER
        # -------------------------
        if current_window != "" and is_exam_window(current_window):
            if exam_left_time is not None:
                away_duration = int(time.time() - exam_left_time)
                print_log(f"Returned to exam page after {away_duration} seconds away")

            exam_left_time = None
            away_warning_given = False
            away_penalty_given = False

        elif current_window != "":
            if exam_left_time is None:
                exam_left_time = time.time()
                print_log("Student left exam page")

            away_duration = time.time() - exam_left_time

            if away_duration >= AWAY_WARNING_SECONDS and not away_warning_given:
                print_log(f"Warning: away from exam page for {int(away_duration)} seconds")
                away_warning_given = True

            if away_duration >= AWAY_SUSPICIOUS_SECONDS and not away_penalty_given:
                add_risk(3, f"Away from exam page for {int(away_duration)}+ seconds")
                away_penalty_given = True

        # -------------------------
        # BACKGROUND FORBIDDEN APPS
        # -------------------------
        current_running_forbidden = set()
        current_running_screenshot = set()

        for proc in psutil.process_iter(["name"]):
            name = proc.info["name"]
            if name:
                name = name.lower()
                if name in FORBIDDEN_APPS:
                    current_running_forbidden.add(name)
                    if name not in detected_background_apps:
                        add_risk(1, f"Forbidden app running in background: {name}")
                        detected_background_apps.add(name)
                if name in SCREENSHOT_APPS:
                    current_running_screenshot.add(name)
                    if name not in detected_screenshot_apps:
                        add_risk(2, f"Screenshot tool running: {name}")
                        detected_screenshot_apps.add(name)

        detected_background_apps.intersection_update(current_running_forbidden)
        detected_screenshot_apps.intersection_update(current_running_screenshot)

        time.sleep(1)

    except KeyboardInterrupt:
        save_results()
        print("\nMonitoring stopped.")
        break
    except Exception as e:
        print("Error:", e)
