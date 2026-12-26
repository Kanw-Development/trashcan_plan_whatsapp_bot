"""Read the pickup dates of one district from the Umweltkalender PDFs of Halle (Westf.).

pip install pymupdf
python tools/extract_halle.py 5 halle_2026.pdf halle_2027.pdf > trash_plan_bot/app/plan.csv
On Windows, convert_pdf.bat does both for a PDF that is dropped onto it.

A bin in the calendar is a drawing with the district number printed on it. The
number comes from the PDF text, the kind of bin from the colour around it.
"""

import colorsys
import re
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).parent.parent / "trash_plan_bot" / "app"))
import plan

MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember"]
WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def kind(r, g, b):
    """The bin type for one pixel, or None for background, digits and red."""
    h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    h *= 360
    if s < 0.15:
        return "Restmüll" if 0.2 < v < 0.5 else None
    if s < 0.6:
        return None
    for name, low, high in (("Plastik", 45, 60), ("Bio", 80, 120), ("Papier", 190, 215)):
        if low <= h <= high:
            return name
    return None


def read_month(page, year, month, district, seen):
    words = page.get_text("words")
    pixmap = page.get_pixmap(matrix=pymupdf.Matrix(3, 3))
    # Day headings such as "14 Do". They sit at the right edge of their column.
    headings = []
    for x0, y0, x1, y1, text, *_ in words:
        if text not in WEEKDAYS:
            continue
        for a0, b0, a1, b1, number, *_ in words:
            if number.isdigit() and abs(b1 - y1) < 3 and 0 < x0 - a0 < 30 and a1 <= x0 + 1:
                headings.append((round(y0), x1, int(number), text))
    headings.sort()
    if not headings:
        raise SystemExit(f"{MONTHS[month - 1]} {year}: no days found")
    # They are consecutive days. A week can begin or end with a day of the neighbouring month.
    first = date(year, month, 1)
    if headings[0][2] > 7:
        first -= timedelta(days=1)
    first = first.replace(day=headings[0][2])
    days = [(first + timedelta(days=n), x1, y0) for n, (y0, x1, _, _) in enumerate(headings)]
    for (day, _, _), (_, _, number, weekday) in zip(days, headings):
        if day.day != number or WEEKDAYS[day.weekday()] != weekday:
            raise SystemExit(f"{MONTHS[month - 1]} {year}: found '{number} {weekday}' where {day} was expected")
    seen.update(day for day, _, _ in days)

    for x0, y0, x1, y1, text, *_ in words:
        if text != str(district) or any(abs(y0 - d[2]) < 5 for d in days):
            continue
        colours = Counter()
        for x in range(int((x0 - 2) * 3), int((x1 + 2) * 3)):
            for y in range(int(y0 * 3), int(y1 * 3)):
                if 0 <= x < pixmap.width and 0 <= y < pixmap.height:
                    colours[kind(*pixmap.pixel(x, y)[:3])] += 1
        area = colours.total()
        colours.pop(None, None)
        where = f"{MONTHS[month - 1]} {year}, x={x0:.0f} y={y0:.0f}"
        cell = [d for d in days if d[2] < y0 and x1 <= d[1]]
        if not cell or colours.total() < 0.3 * area:  # e.g. "5" in a sentence
            print(f"Ignored a {text} that is not a bin: {where}", file=sys.stderr)
            continue
        (name, count), total = colours.most_common(1)[0], colours.total()
        if count < 0.8 * total:
            raise SystemExit(f"Unclear colour {dict(colours)}: {where}")
        row = max(d[2] for d in cell)
        day = min((d for d in cell if d[2] > row - 3), key=lambda d: d[1])[0]
        yield {"date": day.isoformat(), "bin": name}


def main(district, *files):
    rows = []
    for file in files:
        seen = set()
        for page in pymupdf.open(file):
            # The page title is the largest text on the page.
            spans = [s for b in page.get_text("dict")["blocks"] for line in b.get("lines", []) for s in line["spans"]]
            titles = [m for s in spans if s["size"] > 15
                      and (m := re.fullmatch(rf"\s*({'|'.join(MONTHS)})\s+(20\d\d)\s*", s["text"]))]
            if titles:
                month, year = MONTHS.index(titles[0][1]) + 1, int(titles[0][2])
                rows += read_month(page, year, month, district, seen)
        year = max(day.year for day in seen)
        length = (date(year + 1, 1, 1) - date(year, 1, 1)).days
        if missing := sorted({date(year, 1, 1) + timedelta(days=n) for n in range(length)} - seen):
            raise SystemExit(f"{file}: {len(missing)} days not found, the first is {missing[0]}")
    rows = plan.clean_rows(rows)
    for warning in plan.check_rows(rows):
        print(warning, file=sys.stderr)
    sys.stderr.reconfigure(encoding="utf-8")
    print(f"{len(rows)} pickups from {rows[0]['date']} to {rows[-1]['date']}:", file=sys.stderr)
    for name, count in Counter(r["bin"] for r in rows).items():
        print(f"  {name}: {count}", file=sys.stderr)
    sys.stdout.reconfigure(encoding="utf-8", newline="")
    sys.stdout.write(plan.to_csv(rows))


if __name__ == "__main__":
    main(*sys.argv[1:])
