"""Reading trash plans (CSV) and turning them into messages."""

import csv
import io
import re
from datetime import date, datetime, timedelta

WEEKDAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
PLACEHOLDERS = ("wochentag", "datum", "tonnen", "name")
END_PLACEHOLDERS = ("enddatum",)
# Same colours as in the Umweltkalender of Halle (Westf.)
BINS = {"Restmüll": "⚫", "Bio": "🟢", "Papier": "🔵", "Plastik": "🟡"}


def parse_date(text):
    text = str(text).strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"'{text}' is not a valid date (expected e.g. 31.12.2026)")


def clean_rows(rows):
    """Validate rows, normalise dates, drop duplicates and sort."""
    known = {name.lower(): name for name in BINS}
    order = list(BINS)
    result = set()
    for number, row in enumerate(rows, 1):
        try:
            day = parse_date(row.get("date") or "")
        except ValueError as err:
            raise ValueError(f"Row {number}: {err}") from None
        name = str(row.get("bin") or "").strip()
        if name.lower() not in known:
            raise ValueError(f"Row {number} ({day:%d.%m.%Y}): '{name}' is not one of {', '.join(BINS)}")
        result.add((day.isoformat(), known[name.lower()]))
    return [{"date": d, "bin": b} for d, b in sorted(result, key=lambda r: (r[0], order.index(r[1])))]


def parse_csv(data):
    """Return (rows, warnings) from a CSV with the columns Datum;Tonne."""
    if data.startswith(b"%PDF"):
        raise ValueError("Please upload the plan as CSV with the columns Datum;Tonne, not as PDF")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252")  # Excel on Windows
    lines = [line for line in text.splitlines() if line.strip()]
    delimiter = ";" if lines and ";" in lines[0] else ","
    cells = [[cell.strip() for cell in row] for row in csv.reader(lines, delimiter=delimiter)]
    if cells and not re.match(r"\d", cells[0][0]):
        cells = cells[1:]  # header
    rows = clean_rows([dict(zip(("date", "bin"), row)) for row in cells])
    if not rows:
        raise ValueError("No pickup dates found in this file")
    return rows, check_rows(rows)


def check_rows(rows):
    """Point out gaps, which usually mean that a row is missing."""
    days = sorted({date.fromisoformat(r["date"]) for r in rows})
    return [f"No pickup between {before:%d.%m.%Y} and {after:%d.%m.%Y}"
            for before, after in zip(days, days[1:]) if (after - before).days > 14]


def to_csv(rows):
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(["Datum", "Tonne"])
    for r in rows:
        writer.writerow([f"{date.fromisoformat(r['date']):%d.%m.%Y}", r["bin"]])
    return "\ufeff" + out.getvalue()  # BOM so that Excel shows umlauts


def merge(existing, new):
    """New rows replace the period they cover; everything outside is kept."""
    first, last = new[0]["date"], new[-1]["date"]
    return clean_rows([r for r in existing if not first <= r["date"] <= last] + new)


def extend(existing, bundled):
    """Add only those bundled rows that come after the end of the existing plan."""
    last = existing[-1]["date"] if existing else ""
    return existing + [r for r in bundled if r["date"] > last]


def fill(template, values):
    """Plain replacement, so stray braces in the template can never raise."""
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m[1], m[0]), template).strip()


def end_notice(rows, settings):
    """(pickup, last): the first pickup whose reminder announces the end of the plan, and the last pickup.

    None if the notice is switched off or there is no plan. A plan with fewer
    pickups than `end_before` announces its end in every reminder.
    """
    days = sorted({r["date"] for r in rows})
    if not settings["end_enabled"] or not days:
        return None
    return date.fromisoformat(days[-settings["end_before"]:][0]), date.fromisoformat(days[-1])


def message_for(day, rows, settings):
    """One message with all bins that are collected on `day`, or None."""
    bins = [f"{BINS[r['bin']]} {r['bin']}" for r in rows if r["date"] == day.isoformat()]
    if not bins:
        return None
    values = {
        "wochentag": WEEKDAYS[day.weekday()],
        "datum": f"{day:%d.%m.%Y}",
        "tonnen": " und ".join(filter(None, [", ".join(bins[:-1]), bins[-1]])),
        "name": settings["person"],
    }
    text = fill(settings["template"], values)
    notice = end_notice(rows, settings)
    if notice and notice[0] <= day:
        text += "\n\n" + fill(settings["end_template"], {"enddatum": f"{notice[1]:%d.%m.%Y}"})
    return text


def due_pickup(now, rows, settings, sent):
    """The pickup date whose reminder should go out now, or None.

    True from the configured time until midnight, so a reminder is caught up
    if the Raspberry Pi was off at the configured time.
    """
    if not settings["enabled"] or now.strftime("%H:%M") < settings["time"]:
        return None
    tomorrow = now.date() + timedelta(days=1)
    if tomorrow.isoformat() in sent or not any(r["date"] == tomorrow.isoformat() for r in rows):
        return None
    return tomorrow


def plan_ending(now, rows, settings):
    """The last pickup date once the first reminder with the end notice is due, else None."""
    notice = end_notice(rows, settings)
    if notice is None:
        return None
    pickup, last = notice
    if (now.date(), now.strftime("%H:%M")) < (pickup - timedelta(days=1), settings["time"]):
        return None
    return last
