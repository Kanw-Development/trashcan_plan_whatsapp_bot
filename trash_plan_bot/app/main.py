"""Trash plan bot: web page for editing plus a scheduler that sends via WhatsApp."""

import json
import os
import re
import subprocess
import threading
import time
import traceback
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import plan

DATA = Path(os.environ.get("DATA_DIR", "/data"))
PORT = int(os.environ.get("PORT", "8099"))
# whatsapp/server.mjs, started by this program
WHATSAPP_PORT = int(os.environ.get("WHATSAPP_PORT", "8098"))
WHATSAPP_URL = f"http://127.0.0.1:{WHATSAPP_PORT}"
# Pickup dates shipped with the app
BUNDLED_PLAN = Path(__file__).parent / "plan.csv"
# Home Assistant's ingress gateway; it takes care of the login.
ALLOWED_CLIENT = os.environ.get("ALLOWED_CLIENT", "172.30.32.2")
RETRY_MINUTES = 10
MAX_UPLOAD = 20 * 1024 * 1024

DEFAULTS = {
    "enabled": True,
    "time": "18:00",
    "person": "Lennard",
    "template": (
        "🗑️🗑️🗑️---Müllplan---🗑️🗑️🗑️\n\n"
        "Müllabfuhr morgen, {wochentag}, {datum}:\n\n"
        "Tonne(n): {tonnen}\n"
        "An der Reihe: {name}\n\n"
        "(Diese Nachricht wurde automatisch versendet.)"
    ),
    # Added to one of the last reminders; 1 = the last one, 2 = the second-to-last
    "end_enabled": True,
    "end_before": 2,
    "end_template": "⚠️ Der Müllplan endet am {enddatum}. Bitte den neuen Plan hochladen.",
    "group": "",  # WhatsApp group id, ends with @g.us
}

lock = threading.RLock()  # guards the files in DATA
send_lock = threading.Lock()


def load(name, default):
    try:
        return json.loads((DATA / name).read_text("utf-8"))
    except FileNotFoundError:
        return default


def save(name, value):
    """Write atomically, so a power cut cannot leave half a file."""
    tmp = DATA / (name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, DATA / name)


def get_settings():
    return {**DEFAULTS, **load("settings.json", {})}


def get_state():
    return {"sent": {}, "last_error": None, **load("state.json", {})}


def clean_settings(new):
    s = {key: new.get(key, default) for key, default in get_settings().items()}
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(s["time"])):
        raise ValueError("Time must look like 18:00")
    for key, allowed in (("template", plan.PLACEHOLDERS), ("end_template", plan.END_PLACEHOLDERS)):
        if not str(s[key]).strip():
            raise ValueError("The message must not be empty")
        unknown = set(re.findall(r"\{(\w+)\}", s[key])) - set(allowed)
        if unknown:
            raise ValueError("Unknown placeholder: " + ", ".join("{%s}" % u for u in sorted(unknown)))
    if not re.fullmatch(r"[1-9]|1\d|20", str(s["end_before"])):
        raise ValueError("The end of the plan can be announced 1 to 20 messages before it runs out")
    s["end_before"] = int(s["end_before"])
    s["end_enabled"] = bool(s["end_enabled"])
    s["person"] = str(s["person"]).strip()
    s["enabled"] = bool(s["enabled"])
    return s


class WhatsAppError(Exception):
    def __init__(self, message, maybe_sent=False):
        super().__init__(message)
        self.maybe_sent = maybe_sent


def whatsapp(path, body=None, timeout=60):
    request = urllib.request.Request(
        WHATSAPP_URL + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as err:
        try:
            answer = json.loads(err.read())
        except ValueError:
            answer = {}
        raise WhatsAppError(answer.get("error") or f"WhatsApp part answered with error {err.code}",
                            answer.get("maybe_sent", False)) from err
    except urllib.error.URLError as err:
        raise WhatsAppError(f"The WhatsApp part of the app is not running: {err.reason}") from err
    except (OSError, ValueError) as err:
        # The request went out but no usable answer came back.
        raise WhatsAppError(f"No proper answer from the WhatsApp part: {err}", True) from err


def run_whatsapp():
    """Keep the Node process with the WhatsApp connection running."""
    script = Path(__file__).parent.parent / "whatsapp" / "server.mjs"
    env = {**os.environ, "WHATSAPP_PORT": str(WHATSAPP_PORT),
           "WHATSAPP_AUTH_DIR": str((DATA / "whatsapp").resolve())}
    env.pop("SUPERVISOR_TOKEN", None)  # not needed there
    while True:
        try:
            code = subprocess.run(["node", str(script)], env=env).returncode
            print(f"WhatsApp part stopped with code {code}, restarting")
        except OSError as err:
            print(f"Cannot start the WhatsApp part: {err}")
        time.sleep(10)


def send_message(settings, text):
    if not settings["group"]:
        raise WhatsAppError("No WhatsApp group selected yet")
    whatsapp("/send", {"group": settings["group"], "text": text})


def notify_ha(key, message):
    """Show a notification in Home Assistant. Never fails the caller."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return
    body = {"title": "Müllplan", "message": message, "notification_id": f"trash_plan_whatsapp_bot_{key}"}
    request = urllib.request.Request(
        "http://supervisor/core/api/services/persistent_notification/create",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(request, timeout=10).close()
    except OSError as err:
        print(f"Could not notify Home Assistant: {err}")


class Scheduler:
    def __init__(self):
        self.next_try = datetime.min
        self.unclear = {}  # pickup date -> sends without a clear answer
        self.plan_end_warned = None

    def tick(self, now):
        with lock:
            settings, rows, state = get_settings(), load("plan.json", []), get_state()
        self.check_plan_end(now, rows, settings)
        pickup = plan.due_pickup(now, rows, settings, state["sent"])
        if pickup is None or now < self.next_try:
            return
        key, error = pickup.isoformat(), None
        try:
            with send_lock:
                send_message(settings, plan.message_for(pickup, rows, settings))
            done = True
            print(f"Sent reminder for {key}")
        except WhatsAppError as err:
            error = f"{now:%d.%m.%Y %H:%M}: {err}"
            # After a timeout the message may have arrived anyway, so try
            # only once more instead of flooding the group.
            self.unclear[key] = self.unclear.get(key, 0) + err.maybe_sent
            done = self.unclear[key] >= 2
            self.next_try = now + timedelta(minutes=RETRY_MINUTES)
            print(f"Reminder for {key} failed: {err}")
            notify_ha("error", f"Reminder for {pickup:%d.%m.%Y} could not be sent. {err}")
        with lock:
            state = get_state()
            state["last_error"] = error
            if done:
                state["sent"][key] = now.isoformat(timespec="seconds")
                state["sent"] = dict(sorted(state["sent"].items())[-100:])
            save("state.json", state)

    def check_plan_end(self, now, rows, settings):
        last = plan.plan_ending(now, rows, settings)
        if last and self.plan_end_warned != now.date():
            self.plan_end_warned = now.date()
            notify_ha("plan_end", f"The trash plan ends on {last:%d.%m.%Y}. Please upload the new one.")

    def run(self):
        while True:
            try:
                self.tick(datetime.now())
            except Exception:  # keep running whatever happens
                traceback.print_exc()
            time.sleep(20)


def overview():
    now = datetime.now()
    with lock:
        return {
            "settings": get_settings(),
            "plan": load("plan.json", []),
            "bins": plan.BINS,
            "state": get_state(),
            "now": now.isoformat(timespec="minutes"),
        }


def api_save_plan(body):
    rows = plan.clean_rows(json.loads(body))
    with lock:
        save("plan.json", rows)
    return overview()


def api_save_settings(body):
    with lock:
        save("settings.json", clean_settings(json.loads(body)))
    return overview()


def api_import(body):
    """Read an uploaded plan. Nothing is stored until the user saves."""
    rows, warnings = plan.parse_csv(body)
    with lock:
        merged = plan.merge(load("plan.json", []), rows)
    return {"plan": merged, "count": len(rows), "first": rows[0]["date"],
            "last": rows[-1]["date"], "warnings": warnings}


def next_message(settings):
    today = date.today().isoformat()
    row = next((r for r in load("plan.json", []) if r["date"] > today), None)
    if row is None:
        raise ValueError("There is no upcoming pickup in the plan")
    return plan.message_for(date.fromisoformat(row["date"]), load("plan.json", []), settings)


def api_preview(body):
    return {"message": next_message(clean_settings(json.loads(body)))}


def api_preview_end(body):
    """When the end of the plan is announced, and the message that does it."""
    settings, rows = clean_settings(json.loads(body)), load("plan.json", [])
    notice = plan.end_notice(rows, settings)
    if notice is None:
        return {"send": None}
    pickup, last = notice
    send = datetime.fromisoformat(f"{pickup - timedelta(days=1)}T{settings['time']}")
    return {"send": send.isoformat(timespec="minutes"), "past": send <= datetime.now(),
            "last": last.isoformat(), "message": plan.message_for(pickup, rows, settings)}


def api_test(_body):
    settings = get_settings()
    text = next_message(settings)
    with send_lock:
        send_message(settings, "[TEST]\n" + text)
    return {"message": text}


POST = {
    "/api/plan": api_save_plan,
    "/api/settings": api_save_settings,
    "/api/import": api_import,
    "/api/preview": api_preview,
    "/api/preview_end": api_preview_end,
    "/api/test": api_test,
    "/api/link": lambda _body: whatsapp("/link", {}),
    "/api/unlink": lambda _body: whatsapp("/unlink", {}),
}


class Handler(BaseHTTPRequestHandler):
    def allowed(self):
        if ALLOWED_CLIENT in ("*", self.client_address[0]):
            return True
        self.reply(403, {"error": "Please open this page through Home Assistant"})
        return False

    def reply(self, status, content, content_type="application/json", extra=()):
        data = content if isinstance(content, bytes) else json.dumps(content).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for header in extra:
            self.send_header(*header)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.allowed():
            return
        path = "/" + self.path.split("?")[0].lstrip("/")
        if path == "/":
            page = (Path(__file__).parent / "index.html").read_bytes()
            self.reply(200, page, "text/html; charset=utf-8")
        elif path == "/api/overview":
            self.reply(200, overview())
        elif path in ("/api/status", "/api/groups"):
            try:
                self.reply(200, whatsapp(path.removeprefix("/api")))
            except WhatsAppError as err:
                self.reply(502, {"error": str(err)})
        elif path == "/api/plan.csv":
            self.reply(200, plan.to_csv(load("plan.json", [])).encode(), "text/csv; charset=utf-8",
                       [("Content-Disposition", 'attachment; filename="muellplan.csv"')])
        else:
            self.reply(404, {"error": "Not found"})

    def do_POST(self):
        if not self.allowed():
            return
        action = POST.get("/" + self.path.lstrip("/"))
        length = int(self.headers.get("Content-Length") or 0)
        if action is None or length > MAX_UPLOAD:
            self.close_connection = True
            self.reply(413 if action else 404, {"error": "File too large" if action else "Not found"})
            return
        body = self.rfile.read(length)
        try:
            self.reply(200, action(body))
        except (ValueError, WhatsAppError) as err:
            self.reply(400, {"error": str(err)})
        except Exception as err:
            traceback.print_exc()
            self.reply(500, {"error": f"{type(err).__name__}: {err}"})

    def log_message(self, *args):
        pass


def add_bundled_plan():
    """Take over the shipped dates on first start, and new years after an update."""
    if not BUNDLED_PLAN.exists():
        return
    with lock:
        rows = load("plan.json", [])
        extended = plan.extend(rows, plan.parse_csv(BUNDLED_PLAN.read_bytes())[0])
        if len(extended) > len(rows):
            save("plan.json", extended)


if __name__ == "__main__":
    DATA.mkdir(parents=True, exist_ok=True)
    add_bundled_plan()
    threading.Thread(target=run_whatsapp, daemon=True).start()
    threading.Thread(target=Scheduler().run, daemon=True).start()
    print(f"Trash plan bot running, local time {datetime.now():%d.%m.%Y %H:%M}")
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()
