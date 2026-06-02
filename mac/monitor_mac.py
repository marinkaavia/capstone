import os
import sys
import time
import json
import signal
import psutil
import Quartz
import requests
import pyperclip
import threading
import subprocess

from datetime import datetime
from pynput import keyboard, mouse
from AppKit import NSWorkspace


# =========================
# APP / PATH HELPERS
# =========================

def get_app_base_dir():
    """
    Returns the correct writable base directory.
    For PyInstaller one-dir / one-file builds on macOS, writing next to the
    executable is unreliable, so we store results in the user's home folder.
    """
    app_dir = os.path.join(os.path.expanduser("~"), ".exam_monitor")
    os.makedirs(app_dir, exist_ok=True)
    return app_dir


APP_BASE_DIR = get_app_base_dir()
RESULTS_PATH = os.path.join(APP_BASE_DIR, "results.json")
ALERT_URL = "https://unosmotic-roselyn-cognisant.ngrok-free.dev/api/alert"


# =========================
# MAC NATIVE DIALOGS
# =========================

def run_osascript(script):
    try:
        return subprocess.check_output(
            ["osascript", "-e", script],
            stderr=subprocess.DEVNULL,
            timeout=15
        ).decode("utf-8", errors="ignore").strip()
    except Exception:
        return ""


def show_dialog(message, title="Exam Monitor"):
    safe_title = title.replace('"', '\\"')
    safe_message = message.replace('"', '\\"')
    script = f'''
    display dialog "{safe_message}" with title "{safe_title}" buttons {{"OK"}} default button "OK"
    '''
    run_osascript(script)


def ask_student_id():
    script = '''
    set userInput to text returned of (display dialog "Enter student ID:" default answer "" with title "Exam Monitor")
    return userInput
    '''
    result = run_osascript(script).strip()
    if result:
        return result
    return "unknown_student"


def open_accessibility_settings():
    subprocess.run(
        ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    )


def open_automation_settings():
    subprocess.run(
        ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    )


def check_and_request_permissions():
    show_dialog(
        "This exam monitor needs Accessibility permission to detect keyboard and mouse activity.\n\n"
        "System Settings will open next.\n\n"
        "Please enable this app or Terminal/Python in the Accessibility list."
    )
    open_accessibility_settings()
    show_dialog("After enabling Accessibility, click OK to continue.")

    show_dialog(
        "This monitor also needs Automation permission to read browser URLs.\n\n"
        "System Settings will open next.\n\n"
        "Please allow access for Chrome and Safari if prompted."
    )
    open_automation_settings()
    show_dialog("After enabling Automation, click OK to start monitoring.")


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
    "웹프로그래밍",
]

FORBIDDEN_APPS = [
    "telegram",
    "whatsapp",
    "kakaotalk",
    "discord",
    "slack",
    "line",
    "wechat",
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
    "screencaptureui",
    "screenshot",
    "cleanshot x",
    "skitch",
    "monosnap",
    "lightshot",
    "snagit",
    "shottr",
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

student_id = "unknown_student"

risk_score = 0
last_window = None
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

pressed_keys = set()
last_copy_time = 0
copy_combo_active = False
paste_combo_active = False
cut_combo_active = False
_screenshot_combo_active = False

_previous_clipboard = ""
_clipboard_lock = threading.Lock()
_last_right_click_time = 0

events = []
stop_event = threading.Event()


# =========================
# DATA
# =========================

def load_results():
    global events
    if os.path.exists(RESULTS_PATH):
        try:
            with open(RESULTS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    events = data
                else:
                    events = []
        except Exception:
            events = []
    else:
        events = []


def save_results():
    tmp_path = RESULTS_PATH + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(events, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, RESULTS_PATH)
    except Exception as e:
        print(f"Could not save results: {e}")


# =========================
# LOGGING / RISK
# =========================

def print_log(message):
    now = datetime.now().strftime("%H:%M:%S")
    print(f"[{now}] {message}")


def get_risk_level(score):
    if score >= 12:
        return "HIGH 🚨"
    if score >= 5:
        return "MEDIUM ⚠️"
    return "LOW ✅"


def get_risk_level_plain(score):
    if score >= 12:
        return "HIGH"
    if score >= 5:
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


def send_alert(student_id, alert_type, severity, detail, confidence):
    try:
        requests.post(
            ALERT_URL,
            json={
                "source": "online_monitor",
                "student_id": student_id,
                "type": alert_type,
                "severity": severity,
                "detail": detail,
                "confidence": confidence,
            },
            headers={"ngrok-skip-browser-warning": "true"},
            timeout=3,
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
        confidence=1.0,
    )


# =========================
# WINDOW / URL HELPERS
# =========================

def is_exam_window(window_title):
    if window_title:
        title = window_title.lower()
        if any(keyword.lower() in title for keyword in ALLOWED_WINDOW_KEYWORDS):
            return True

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


def get_active_window_title():
    try:
        active_app = NSWorkspace.sharedWorkspace().activeApplication()
        app_name = active_app.get("NSApplicationName", "")
        if not app_name:
            return ""

        script = f'''
        tell application "System Events"
            tell process "{app_name}"
                try
                    return name of front window
                on error
                    return "{app_name}"
                end try
            end tell
        end tell
        '''
        title = run_osascript(script)
        if title and title != app_name:
            return f"{title} - {app_name}"
        return app_name
    except Exception:
        return ""


def get_all_window_titles():
    titles = set()
    try:
        window_list = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID
        )
        for window in window_list:
            owner = window.get("kCGWindowOwnerName", "")
            title = window.get("kCGWindowName", "")
            if owner:
                titles.add(owner)
            if title:
                titles.add(title)
    except Exception:
        pass
    return titles


# =========================
# KEYBOARD / MOUSE
# =========================

def normalize_key(key):
    try:
        if key in (keyboard.Key.cmd, keyboard.Key.cmd_l, keyboard.Key.cmd_r):
            return "cmd"
        if key in (keyboard.Key.shift, keyboard.Key.shift_r):
            return "shift"
        if hasattr(key, "char") and key.char:
            return key.char.lower()
        return str(key).lower()
    except Exception:
        return str(key).lower()


def is_cmd_pressed():
    return "cmd" in pressed_keys


def is_shift_pressed():
    return "shift" in pressed_keys


def on_press(key):
    global last_copy_time, copy_combo_active, paste_combo_active, cut_combo_active, _screenshot_combo_active

    key_name = normalize_key(key)
    pressed_keys.add(key_name)

    if DEBUG_KEYS:
        print_log(f"DEBUG: Key pressed = {key_name}, pressed_keys = {pressed_keys}")

    try:
        cmd = is_cmd_pressed()
        shift = is_shift_pressed()

        if cmd and shift and any(k in pressed_keys for k in ["3", "4", "5"]):
            if not _screenshot_combo_active:
                _screenshot_combo_active = True
                add_risk(2, "Screenshot key (Cmd+Shift+3/4/5) pressed")

        if cmd and "c" in pressed_keys and not copy_combo_active:
            copy_combo_active = True
            last_copy_time = time.time()
            add_risk(1, "Copy detected (Cmd+C)")

        if cmd and "x" in pressed_keys and not cut_combo_active:
            cut_combo_active = True
            last_copy_time = time.time()
            add_risk(1, "Cut detected (Cmd+X)")

        if cmd and "v" in pressed_keys and not paste_combo_active:
            paste_combo_active = True
            now = time.time()
            in_exam = is_exam_window(last_window)

            if in_exam:
                if now - last_copy_time <= 10:
                    add_risk(2, "Copy + Paste sequence (inside exam)")
                else:
                    add_risk(1, "Paste detected (inside exam page)")
            else:
                if now - last_copy_time <= 10:
                    add_risk(3, "Copy + Paste sequence (outside exam)")
                else:
                    add_risk(5, "Paste detected (outside exam page)")

    except Exception as e:
        print_log(f"Keyboard error: {e}")


def on_release(key):
    global copy_combo_active, paste_combo_active, cut_combo_active, _screenshot_combo_active

    key_name = normalize_key(key)

    if key_name in pressed_keys:
        pressed_keys.remove(key_name)

    if key_name == "cmd":
        copy_combo_active = False
        paste_combo_active = False
        cut_combo_active = False
        _screenshot_combo_active = False

    if DEBUG_KEYS:
        print_log(f"DEBUG: Key released = {key_name}, pressed_keys = {pressed_keys}")


def on_mouse_click(_x, _y, button, pressed):
    global _last_right_click_time
    if pressed and button == mouse.Button.right:
        _last_right_click_time = time.time()


# =========================
# CLIPBOARD
# =========================

def monitor_clipboard():
    global _previous_clipboard, last_copy_time

    try:
        _previous_clipboard = pyperclip.paste()
    except Exception:
        _previous_clipboard = ""

    while not stop_event.is_set():
        try:
            current = pyperclip.paste()

            with _clipboard_lock:
                if current != _previous_clipboard and current.strip():
                    _previous_clipboard = current
                    now = time.time()
                    if now - last_copy_time > 1.0:
                        last_copy_time = now
                        add_risk(1, "Copy detected (right-click / context menu / other)")
                else:
                    now = time.time()
                    if (now - _last_right_click_time < 2.0 and
                            _last_right_click_time > 0 and
                            current.strip()):
                        in_exam = is_exam_window(last_window)
                        if not in_exam:
                            add_risk(2, "Paste via right-click detected")
        except Exception:
            pass

        time.sleep(0.5)


# =========================
# BACKGROUND WINDOWS
# =========================

def monitor_all_windows():
    global detected_background_windows

    while not stop_event.is_set():
        try:
            all_titles = get_all_window_titles()
            current_forbidden = set()

            for title in all_titles:
                if not title:
                    continue
                if is_forbidden_window(title):
                    current_forbidden.add(title)
                    if title not in detected_background_windows:
                        detected_background_windows.add(title)
                        add_risk(3, f"Forbidden window open in background: {title}")

            detected_background_windows.intersection_update(current_forbidden)
        except Exception:
            pass

        time.sleep(3)


# =========================
# BROWSER URLS
# =========================

def monitor_browser_urls():
    global detected_forbidden_urls, last_active_url

    browser_scripts = {
        "Google Chrome": 'tell application "Google Chrome" to get URL of active tab of front window',
        "Microsoft Edge": 'tell application "Microsoft Edge" to get URL of active tab of front window',
        "Brave Browser": 'tell application "Brave Browser" to get URL of active tab of front window',
        "Safari": 'tell application "Safari" to get URL of current tab of front window',
    }

    while not stop_event.is_set():
        try:
            found_urls = set()

            for _browser_name, script in browser_scripts.items():
                try:
                    url = run_osascript(script)
                    if url and url.startswith("http"):
                        found_urls.add(url)
                        last_active_url = url

                        for forbidden in FORBIDDEN_URLS:
                            if forbidden in url.lower():
                                if url not in detected_forbidden_urls:
                                    detected_forbidden_urls.add(url)
                                    add_risk(5, f"Forbidden URL open in browser: {url}")
                except Exception:
                    pass

            if not found_urls:
                last_active_url = ""

            detected_forbidden_urls.intersection_update(found_urls)
        except Exception:
            pass

        time.sleep(2)


# =========================
# CHROME EXTENSIONS
# =========================

def resolve_extension_name(manifest, version_path):
    name = manifest.get("name", "")

    if not name.startswith("__MSG_"):
        return name

    key = name[6:-2]

    for locale in ["en", "en_US", "en_GB"]:
        messages_path = os.path.join(version_path, "_locales", locale, "messages.json")
        try:
            with open(messages_path, "r", encoding="utf-8", errors="ignore") as f:
                messages = json.load(f)
            for k in [key, key.lower()]:
                if k in messages:
                    return messages[k].get("message", "")
        except Exception:
            pass

    return ""


def monitor_chrome_extensions():
    global detected_forbidden_extensions

    extensions_root = os.path.expanduser(
        "~/Library/Application Support/Google/Chrome/Default/Extensions"
    )

    while not stop_event.is_set():
        try:
            if not os.path.isdir(extensions_root):
                time.sleep(30)
                continue

            for ext_id in os.listdir(extensions_root):
                ext_path = os.path.join(extensions_root, ext_id)
                if not os.path.isdir(ext_path):
                    continue

                for version_folder in os.listdir(ext_path):
                    version_path = os.path.join(ext_path, version_folder)
                    manifest_path = os.path.join(version_path, "manifest.json")

                    if not os.path.isfile(manifest_path):
                        continue

                    try:
                        with open(manifest_path, "r", encoding="utf-8", errors="ignore") as f:
                            manifest = json.load(f)

                        ext_name = resolve_extension_name(manifest, version_path).lower()
                        if not ext_name:
                            continue

                        print_log(f"DEBUG EXT: {ext_name}")
                    except Exception:
                        continue

                    for keyword in FORBIDDEN_EXTENSION_KEYWORDS:
                        if keyword in ext_name:
                            print_log(f"DEBUG EXT MATCH: '{keyword}' found in '{ext_name}'")
                            if ext_id not in detected_forbidden_extensions:
                                detected_forbidden_extensions.add(ext_id)
                                add_risk(5, f"Forbidden AI extension installed: {ext_name}")
                            break
        except Exception:
            pass

        time.sleep(30)


# =========================
# MAIN MONITOR LOOP
# =========================

def monitor_main_loop():
    global last_window, exam_left_time, away_warning_given, away_penalty_given

    while not stop_event.is_set():
        try:
            current_window = get_active_window_title()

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
                window_switch_times[:] = [
                    t for t in window_switch_times
                    if now_ts - t <= RAPID_SWITCH_WINDOW_SECONDS
                ]

                if len(window_switch_times) >= RAPID_SWITCH_THRESHOLD:
                    add_risk(2, "Rapid window switching detected")
                    window_switch_times.clear()

                if is_forbidden_window(current_window):
                    add_risk(5, f"Forbidden window actively used: {current_window}")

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

            current_running_forbidden = set()
            current_running_screenshot = set()

            for proc in psutil.process_iter(["name"]):
                name = proc.info.get("name")
                if not name:
                    continue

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

        except Exception as e:
            print(f"Error in main loop: {e}")
            time.sleep(1)


# =========================
# SHUTDOWN
# =========================

def shutdown(*_args):
    stop_event.set()
    save_results()
    print("\nMonitoring stopped.")
    os._exit(0)


# =========================
# MAIN
# =========================

def main():
    global student_id

    load_results()
    student_id = ask_student_id()

    check_and_request_permissions()

    mouse_listener = mouse.Listener(on_click=on_mouse_click)
    mouse_listener.start()

    keyboard_listener = keyboard.Listener(on_press=on_press, on_release=on_release)
    keyboard_listener.start()

    threading.Thread(target=monitor_clipboard, daemon=True).start()
    threading.Thread(target=monitor_all_windows, daemon=True).start()
    threading.Thread(target=monitor_browser_urls, daemon=True).start()
    threading.Thread(target=monitor_chrome_extensions, daemon=True).start()

    save_results()
    print("Monitoring started...\n")

    monitor_main_loop()


if __name__ == "__main__":
    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    main()
