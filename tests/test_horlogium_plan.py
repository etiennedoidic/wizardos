"""Horlogium year view: the fixture matches the plan JSON and TSV export."""

import json
import re
import sys
import unittest
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_EVEN
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.horlogium import (  # noqa: E402
    format_month_label,
    format_span,
    month_labels,
    plan_last_day,
)

UI = ROOT / "apps" / "horlogium" / "ui"
FIXTURE_JSON = UI / "fixtures" / "plan.json"
FIXTURE_TSV = UI / "fixtures" / "plan.tsv"

COLUMNS = (
    "id",
    "title",
    "category",
    "type",
    "start",
    "end",
    "h_per_week",
    "est_source",
    "goal",
    "depends_on",
    "cost",
    "source_note",
)

ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
HOURS = re.compile(r"^-?\d+(\.\d*[1-9])?$")
DEPENDS = re.compile(r"^$|^\d+(,\d+)*$")
COST = re.compile(r"^$|^-?\d+$|^-?\d+ [A-Za-z0-9]+(,-?\d+ [A-Za-z0-9]+)*$")
ATTR = re.compile(r"""(?:href|src)\s*=\s*["']([^"']+)["']""")


def unescape_tsv(value):
    out = []
    i = 0
    while i < len(value):
        if value[i] == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            if nxt == "\\":
                out.append("\\")
                i += 2
                continue
            if nxt == "n":
                out.append("\n")
                i += 2
                continue
            if nxt == "t":
                out.append("\t")
                i += 2
                continue
        out.append(value[i])
        i += 1
    return "".join(out)


def format_hours(hours, weeks):
    minutes = int(round(float(hours) * 60))
    if weeks < 1:
        weeks = 1
    value = Decimal(minutes) / (Decimal(60) * Decimal(weeks))
    quantized = value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
    text = format(quantized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in {"", "-0"}:
        return "0"
    return text


def iso_week_count(start, end):
    found = set()
    cursor = start
    while cursor <= end:
        iso = cursor.isocalendar()
        found.add((iso.year, iso.week))
        cursor += timedelta(days=1)
    return len(found)


class HorlogiumPlanFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan = json.loads(FIXTURE_JSON.read_text(encoding="utf-8"))
        cls.tsv = FIXTURE_TSV.read_text(encoding="utf-8")
        lines = cls.tsv.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        cls.header = lines[0].split("\t")
        cls.tsv_rows = []
        for line in lines[1:]:
            cells = line.split("\t")
            cls.tsv_rows.append({col: unescape_tsv(cell) for col, cell in zip(COLUMNS, cells)})

    def test_json_export_shape(self):
        self.assertEqual(list(self.plan), ["rows", "overload_weeks", "unscheduled"])
        self.assertGreaterEqual(len(self.plan["rows"]), 8)
        self.assertGreaterEqual(len(self.plan["unscheduled"]), 1)
        self.assertGreaterEqual(len(self.plan["overload_weeks"]), 1)
        for row in self.plan["rows"]:
            self.assertEqual(
                list(row)[:7],
                ["task_id", "title", "type", "start", "end", "hours", "notes"],
            )
            extra = set(row) - {"task_id", "title", "type", "start", "end", "hours", "notes"}
            self.assertLessEqual(extra - {"wait", "kind"}, {"refs", "category_rank", "goal_rank", "depends_on"})
            self.assertIsInstance(row["category_rank"], int)
            self.assertFalse(isinstance(row["category_rank"], bool))
            self.assertIsInstance(row["goal_rank"], int)
            self.assertFalse(isinstance(row["goal_rank"], bool))
            self.assertIsInstance(row["depends_on"], list)
            self.assertTrue(all(isinstance(dep, int) and not isinstance(dep, bool) for dep in row["depends_on"]))
            self.assertEqual(row["depends_on"], sorted(row["depends_on"]))
            self.assertIsInstance(row["refs"], list)
            self.assertIsInstance(row["task_id"], int)
            self.assertRegex(row["start"], ISO_DATE)
            self.assertRegex(row["end"], ISO_DATE)
            self.assertLessEqual(date.fromisoformat(row["start"]), date.fromisoformat(row["end"]))
        waits = [row for row in self.plan["rows"] if row.get("kind") == "wait" or row.get("wait") is True]
        self.assertTrue(waits)
        self.assertTrue(all(row.get("wait") is True and row.get("kind") == "wait" for row in waits))
        types = {row["type"] for row in self.plan["unscheduled"]}
        self.assertIn("habit-reserved", types)
        for row in self.plan["unscheduled"]:
            self.assertEqual(list(row), ["task_id", "title", "type", "reason"])
            self.assertTrue(row["reason"])
        for week in self.plan["overload_weeks"]:
            self.assertEqual(list(week), ["iso_week", "demand_hours", "capacity_hours"])
            self.assertRegex(week["iso_week"], r"^\d{4}-W\d{2}$")

    def test_tsv_has_required_columns_and_export_rules(self):
        self.assertEqual(self.header, list(COLUMNS))
        self.assertTrue(self.tsv.endswith("\n"))
        self.assertNotIn("\r", self.tsv)
        json_ids = {row["task_id"] for row in self.plan["rows"]}
        off_ids = {row["task_id"] for row in self.plan["unscheduled"]}
        seen = []
        recurring = []
        multi = []
        categories = set()
        by_key = {
            (row["task_id"], row["start"]): row["hours"]
            for row in self.plan["rows"]
        }
        json_deps = {
            (row["task_id"], row["start"]): row["depends_on"]
            for row in self.plan["rows"]
        }
        for row in self.tsv_rows:
            for column in COLUMNS:
                self.assertIn(column, row)
            self.assertRegex(row["id"], r"^\d+$")
            task_id = int(row["id"])
            seen.append(task_id)
            self.assertNotIn(task_id, off_ids)
            self.assertIn(task_id, json_ids)
            self.assertNotEqual(row["type"], "habit-reserved")
            self.assertRegex(row["start"], ISO_DATE)
            self.assertRegex(row["end"], ISO_DATE)
            start = date.fromisoformat(row["start"])
            end = date.fromisoformat(row["end"])
            self.assertLessEqual(start, end)
            self.assertRegex(row["h_per_week"], HOURS)
            self.assertNotIn("e", row["h_per_week"].lower())
            self.assertEqual(
                row["h_per_week"],
                format_hours(by_key[(task_id, row["start"])], iso_week_count(start, end)),
            )
            self.assertRegex(row["depends_on"], DEPENDS)
            listed = [int(part) for part in row["depends_on"].split(",")] if row["depends_on"] else []
            self.assertEqual(listed, sorted(listed))
            self.assertEqual(listed, json_deps[(task_id, row["start"])])
            self.assertRegex(row["cost"], COST)
            self.assertTrue(row["title"].strip())
            if row["category"]:
                categories.add(row["category"])
            if row["type"] == "recurring":
                self.assertEqual(start, end)
                recurring.append(task_id)
            elif start != end:
                multi.append((start, end))
        self.assertGreaterEqual(len(set(recurring)), 1)
        self.assertGreater(recurring.count(recurring[0]), 1)
        self.assertGreaterEqual(len(multi), 1)
        self.assertGreaterEqual(len(categories), 4)
        self.assertTrue(any(_overlaps(a, b) for i, a in enumerate(multi) for b in multi[i + 1 :]))
        origin = min(date.fromisoformat(row["start"]) for row in self.tsv_rows)
        origin -= timedelta(days=origin.weekday())
        self.assertTrue(any(_wraps(origin, start, end) for start, end in multi))
        self.assertTrue(any("\t" in row["source_note"] or "\n" in row["source_note"] for row in self.tsv_rows))
        self.assertTrue(any("\\" in row["source_note"] for row in self.tsv_rows))
        self.assertTrue(any("," in row["cost"] and " " in row["cost"] for row in self.tsv_rows))

    def test_unscheduled_are_json_only(self):
        tsv_ids = {int(row["id"]) for row in self.tsv_rows}
        for row in self.plan["unscheduled"]:
            self.assertNotIn(row["task_id"], tsv_ids)
        self.assertEqual(
            {(row["task_id"], row["start"]) for row in self.plan["rows"]},
            {(int(row["id"]), row["start"]) for row in self.tsv_rows},
        )

    def test_span_label_crosses_the_year(self):
        start = date(2026, 12, 11)
        last = plan_last_day(start)
        self.assertEqual(last, date(2027, 12, 10))
        self.assertEqual((last - start).days, 364)
        self.assertEqual(format_span(start), "Dec 11 2026 → Dec 10 2027")
        labels = month_labels(start)
        self.assertEqual(labels[0], "Dec 2026")
        self.assertEqual(labels[1], "Jan 2027")
        self.assertEqual(labels[-1], "Dec 2027")
        self.assertEqual(len(labels), 13)
        self.assertNotEqual(labels[0][:3], "Jan")
        # 365 inclusive days, not the anniversary horizon (31 Dec in a leap year).
        leap = date(2024, 1, 1)
        self.assertEqual(plan_last_day(leap), date(2024, 12, 30))
        self.assertEqual(format_span(leap), "Jan 1 2024 → Dec 30 2024")
        self.assertEqual(month_labels(leap)[0], "Jan 2024")
        self.assertEqual(month_labels(leap)[-1], "Dec 2024")
        self.assertEqual(format_month_label(2026, 12), "Dec 2026")
        self.assertEqual(format_month_label(2027, 1), "Jan 2027")

    def test_fixture_starts_on_intake_and_crosses_the_year(self):
        starts = [date.fromisoformat(row["start"]) for row in self.tsv_rows]
        ends = [date.fromisoformat(row["end"]) for row in self.tsv_rows]
        self.assertEqual(min(starts), date(2026, 12, 11))
        self.assertEqual(max(ends), plan_last_day(date(2026, 12, 11)))
        self.assertTrue(
            any(start.year == 2026 and end.year == 2027 for start, end in zip(starts, ends))
        )
        self.assertLess(date(2027, 1, 1), max(ends))

    def test_year_js_uses_the_same_span_rules(self):
        js = (UI / "year.js").read_text(encoding="utf-8")
        css = (UI / "year.css").read_text(encoding="utf-8")
        self.assertIn("addDays(rangeStart, 364)", js)
        self.assertIn("function formatMonthLabel", js)
        self.assertIn("→", js)
        self.assertNotIn("function addYears", js)
        self.assertIn("is-year", js)
        self.assertIn("data-year-boundary", js)
        self.assertIn(".day.is-year", css)
        self.assertIn("underline double", css)
        self.assertIn("3px double", css)

    def test_page_uses_relative_assets_and_plan_endpoints(self):
        html = (UI / "year.html").read_text(encoding="utf-8")
        css = (UI / "year.css").read_text(encoding="utf-8")
        js = (UI / "year.js").read_text(encoding="utf-8")
        urls = ATTR.findall(html)
        self.assertIn("year.css", urls)
        self.assertIn("year.js", urls)
        for url in urls:
            self.assertFalse(url.startswith("/"), url)
            self.assertFalse(url.startswith("http:") or url.startswith("https:"), url)
        loader = (UI / "load.js").read_text(encoding="utf-8")
        self.assertIn('var FIXTURE_JSON = "fixtures/plan.json"', loader)
        self.assertIn('var FIXTURE_TSV = "fixtures/plan.tsv"', loader)
        self.assertNotIn("fetch(", js)
        self.assertIn('"/api/plan/" + enc + ".json"', js)
        self.assertIn('"/api/plan/" + enc + ".tsv"', js)
        self.assertIsNone(re.search(r"""url\(\s*['"]?(?:https?:)?//""", css))
        self.assertIsNone(re.search(r"""url\(\s*['"]?/""", css))


def _overlaps(a, b):
    return a[0] <= b[1] and b[0] <= a[1]


def _wraps(origin, start, end):
    if end < origin:
        return False
    clipped = start if start > origin else origin
    return (clipped - origin).days // 21 != (end - origin).days // 21


if __name__ == "__main__":
    unittest.main()
