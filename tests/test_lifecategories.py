"""Synthetic LifeCategoryTasks fixtures. No personal notes."""

from __future__ import annotations

import ast
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from core.importers import parse_lifecategories, read_lifecategories
from core.importers.lifecategories import main, parse_lifecategories as parse_direct
from core.importers.rtf import read_rtf

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "lifecategories"

TASK_TYPES = {"planning", "work", "sprint", "recurring", "habit-reserved"}
TASK_KEYS = {
    "id",
    "category_id",
    "goal_id",
    "parent_id",
    "type",
    "title",
    "notes",
    "status",
    "source_note",
    "source_anchor",
    "est_minutes",
    "est_source",
    "sprint_days",
    "recur",
    "out_of_scope",
    "unknown_fields",
}
GOAL_KEYS = {
    "id",
    "category_id",
    "name",
    "description",
    "status",
    "source_note",
    "source_anchor",
    "unknown_fields",
}
VALUE_FIELDS = (
    "est_minutes",
    "est_source",
    "sprint_days",
    "recur",
    "status",
    "parent_id",
    "goal_id",
)


class LifeCategoryTests(unittest.TestCase):
    maxDiff = None

    def test_module_imports_are_stdlib_only(self) -> None:
        source = Path(parse_direct.__code__.co_filename).read_text(encoding="utf-8")
        tree = ast.parse(source)
        allowed = {
            "__future__",
            "argparse",
            "json",
            "os",
            "pathlib",
            "re",
            "sys",
            "typing",
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertIn(alias.name.split(".")[0], allowed)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    self.assertEqual(node.module, "rtf")
                    continue
                module = (node.module or "").split(".")[0]
                self.assertIn(module, allowed)

    def test_empty_and_type_errors(self) -> None:
        empty = parse_lifecategories("", source_note="empty")
        self.assertEqual(
            empty,
            {"source_note": "empty", "categories": [], "tasks": []},
        )
        self.assertEqual(
            parse_lifecategories("\n\n  \n"),
            {"source_note": None, "categories": [], "tasks": []},
        )
        crlf = parse_lifecategories("1. Health\r\n- Call\r\n")
        lf = parse_lifecategories("1. Health\n- Call\n")
        self.assertEqual(crlf, lf)
        for bad in (None, 12, b"1. Health"):
            with self.subTest(bad=type(bad).__name__):
                with self.assertRaises(TypeError):
                    parse_lifecategories(bad)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            parse_lifecategories("1. Health", source_note=3)  # type: ignore[arg-type]

    def test_categories_are_not_a_fixed_count(self) -> None:
        lines = []
        numbers = (1, 2, 3, 4, 10, 11)
        for number in numbers:
            mark = "." if number % 2 else ")"
            lines.append(f"{number}{mark} Area{number}")
            lines.append(f"- Job {number}")
        doc = parse_lifecategories("\n".join(lines), source_note="areas")
        self._assert_shape(doc, "areas")
        self.assertEqual(
            [(cat["name"], cat["sort_order"]) for cat in doc["categories"]],
            [(f"Area{number}", number) for number in numbers],
        )
        self.assertEqual(
            [task["title"] for task in doc["tasks"]],
            [f"Job {number}" for number in numbers],
        )
        self.assertEqual(
            [task["category_id"] for task in doc["tasks"]],
            [cat["id"] for cat in doc["categories"]],
        )
        for task in doc["tasks"]:
            self.assertEqual(task["type"], "work")
            self.assertIsNone(task["parent_id"])

    def test_goals_subheads_nesting_and_estimates(self) -> None:
        text = "\n".join(
            [
                "health goals:",
                "- Sleep 8 hours",
                "- Walk daily ?",
                "",
                "1. Health",
                "- Call the clinic 20 min",
                "RECURRING:",
                "- Morning stretch 15m daily",
                "\t1. Warm up 5m",
                "\t2) Hold",
                "- Walk ?",
                "sprints",
                "- Sugar reset 7d",
                "  * Clear the kitchen",
                "Planning:",
                "- Book checkup est: ?",
                "  bring the card",
                "HABIT",
                "- Floss recur: daily",
                "  1. Buy floss",
                "",
                "2) Work",
                "Work goals:",
                "- Ship the importer status: done",
                "",
                "* Write parser 1h30m",
                "\t- Cover odd indentation",
                "  1. Nested numbered child",
            ]
        )
        doc = parse_lifecategories(text, source_note="note.txt")
        self._assert_shape(doc, "note.txt")

        self.assertEqual([cat["name"] for cat in doc["categories"]], ["Health", "Work"])
        health, work = doc["categories"]
        self.assertEqual(health["sort_order"], 1)
        self.assertEqual(health["source_anchor"], "5")
        self.assertEqual(work["sort_order"], 2)
        self.assertEqual(
            [goal["name"] for goal in health["goals"]],
            ["Sleep 8 hours", "Walk daily"],
        )
        self.assertEqual(health["goals"][1]["unknown_fields"], ["est_minutes"])
        self.assertNotIn("?", health["goals"][1]["name"])
        self.assertEqual(work["goals"][0]["name"], "Ship the importer")
        self.assertEqual(work["goals"][0]["status"], "done")

        by_title = {task["title"]: task for task in doc["tasks"]}
        call = by_title["Call the clinic"]
        self.assertEqual(call["type"], "work")
        self.assertEqual(call["est_minutes"], 20)
        self.assertEqual(call["est_source"], "note")
        self.assertFalse(call["out_of_scope"])
        self.assertEqual(call["category_id"], health["id"])
        self.assertIsNone(call["goal_id"])

        stretch = by_title["Morning stretch"]
        self.assertEqual(stretch["type"], "recurring")
        self.assertEqual(stretch["est_minutes"], 15)
        self.assertEqual(stretch["recur"], "daily")
        self.assertEqual(stretch["source_anchor"], "8")
        warm = by_title["Warm up"]
        hold = by_title["Hold"]
        self.assertEqual(warm["parent_id"], stretch["id"])
        self.assertEqual(hold["parent_id"], stretch["id"])
        self.assertEqual(warm["est_minutes"], 5)
        self.assertEqual(warm["type"], "recurring")

        walk = by_title["Walk"]
        self.assertIsNone(walk["est_minutes"])
        self.assertEqual(walk["est_source"], "unknown")
        self.assertEqual(walk["unknown_fields"], ["est_minutes"])
        self.assertNotEqual(walk["est_minutes"], "?")
        self.assertNotIn("?", walk["title"])

        reset = by_title["Sugar reset"]
        self.assertEqual(reset["type"], "sprint")
        self.assertEqual(reset["sprint_days"], 7)
        self.assertEqual(by_title["Clear the kitchen"]["parent_id"], reset["id"])

        book = by_title["Book checkup"]
        self.assertEqual(book["type"], "planning")
        self.assertEqual(book["notes"], "bring the card")
        self.assertEqual(book["source_anchor"], "16-17")
        self.assertEqual(book["est_source"], "unknown")
        self.assertIsNone(book["est_minutes"])

        floss = by_title["Floss"]
        child = by_title["Buy floss"]
        self.assertEqual(floss["type"], "habit-reserved")
        self.assertTrue(floss["out_of_scope"])
        self.assertEqual(floss["recur"], "daily")
        self.assertEqual(child["type"], "habit-reserved")
        self.assertTrue(child["out_of_scope"])
        self.assertEqual(child["parent_id"], floss["id"])
        self.assertIn(floss, doc["tasks"])

        parser = by_title["Write parser"]
        self.assertEqual(parser["category_id"], work["id"])
        self.assertEqual(parser["type"], "work")
        self.assertEqual(parser["est_minutes"], 90)
        self.assertFalse(parser["out_of_scope"])
        self.assertEqual(by_title["Cover odd indentation"]["parent_id"], parser["id"])
        self.assertEqual(by_title["Nested numbered child"]["parent_id"], parser["id"])
        self.assertEqual(parser["source_note"], "note.txt")
        self.assertEqual(child["source_note"], "note.txt")

    def test_subhead_is_the_whole_line_and_type_resets(self) -> None:
        text = "\n".join(
            [
                "1. Health",
                "- Planning the party",
                "Habit tracker",
                "Habit:",
                "- Floss",
                "2) Work",
                "- File the form",
            ]
        )
        doc = parse_lifecategories(text, source_note="reset")
        by_title = {task["title"]: task for task in doc["tasks"]}
        self.assertEqual(by_title["Planning the party"]["type"], "work")
        self.assertFalse(by_title["Planning the party"]["out_of_scope"])
        self.assertEqual(by_title["Habit tracker"]["type"], "work")
        self.assertEqual(by_title["Floss"]["type"], "habit-reserved")
        self.assertTrue(by_title["Floss"]["out_of_scope"])
        filed = by_title["File the form"]
        self.assertEqual(filed["type"], "work")
        self.assertFalse(filed["out_of_scope"])
        self.assertEqual(filed["category_id"], doc["categories"][1]["id"])
        self.assertNotEqual(filed["category_id"], by_title["Floss"]["category_id"])

    def test_odd_indentation_and_bullets(self) -> None:
        lines = [
            "1. Health",
            "Recurring",
            "- Alpha",
            "\t\t- tabchild",
            "\t  * mixed",
            "      1. spaced-num",
            "\tBeta plain tab",
            "  - twospace",
            "    2) Grand of twospace",
            "* star",
            "• dot",
            "\t- tab bullet",
            "\tplain tab",
        ]
        doc = parse_lifecategories("\n".join(lines), source_note="odd")
        self._assert_shape(doc, "odd")
        by_title = {task["title"]: task for task in doc["tasks"]}
        alpha = by_title["Alpha"]
        for title in ("tabchild", "mixed", "spaced-num", "Beta plain tab", "twospace"):
            self.assertEqual(by_title[title]["parent_id"], alpha["id"], title)
        self.assertIsNone(by_title["star"]["parent_id"])
        self.assertIsNone(by_title["dot"]["parent_id"])
        self.assertEqual(by_title["tab bullet"]["parent_id"], by_title["dot"]["id"])
        self.assertEqual(by_title["plain tab"]["parent_id"], by_title["dot"]["id"])
        self.assertEqual(by_title["Grand of twospace"]["parent_id"], by_title["twospace"]["id"])
        self.assertEqual(by_title["spaced-num"]["type"], "recurring")
        self.assertEqual(by_title["star"]["type"], "recurring")

    def test_three_level_subtasks_and_column_zero_is_a_category(self) -> None:
        text = "\n".join(
            [
                "1. Health",
                "- Parent",
                "  1. Child",
                "    2) Grand",
                "1. Next",
                "- After",
            ]
        )
        doc = parse_lifecategories(text, source_note="nest")
        self.assertEqual([cat["name"] for cat in doc["categories"]], ["Health", "Next"])
        by_title = {task["title"]: task for task in doc["tasks"]}
        self.assertIsNone(by_title["Parent"]["parent_id"])
        self.assertEqual(by_title["Child"]["parent_id"], by_title["Parent"]["id"])
        self.assertEqual(by_title["Grand"]["parent_id"], by_title["Child"]["id"])
        self.assertEqual(by_title["After"]["category_id"], doc["categories"][1]["id"])
        self.assertEqual(by_title["After"]["type"], "work")
        self.assertIsNone(by_title["After"]["parent_id"])

    def test_unknowns_and_parsed_fields(self) -> None:
        text = "\n".join(
            [
                "1. Health",
                "- Walk ?",
                "- Call dentist?",
                "- Book est: ?",
                "- Push sprint: ?",
                "- Thing recur: ?",
                "- Item status: ?",
                "- Both est: ? sprint: 5",
                "- Stretch ~30m",
                "- Long 1.5h",
                "- Combo 1h30m",
                "- About (45 min)",
                "- Keep 15m ?",
                "- Sprint task 7 days",
                "- Compact 7d",
                "Sprints:",
                "- Reset 7 days",
                "- Too big sprint: 40",
                "- Words status: nope",
                "Recurring",
                "- Standup every 2 weeks",
                "- daily standup",
            ]
        )
        doc = parse_lifecategories(text, source_note="fields")
        self._assert_shape(doc, "fields")
        by_title = {task["title"]: task for task in doc["tasks"]}

        walk = by_title["Walk"]
        self.assertIsNone(walk["est_minutes"])
        self.assertEqual(walk["est_source"], "unknown")
        self.assertEqual(walk["unknown_fields"], ["est_minutes"])
        self.assertEqual(by_title["Call dentist?"]["est_source"], None)
        self.assertIn("?", by_title["Call dentist?"]["title"])

        self.assertEqual(by_title["Book"]["unknown_fields"], ["est_minutes"])
        self.assertIsNone(by_title["Push"]["sprint_days"])
        self.assertEqual(by_title["Push"]["unknown_fields"], ["sprint_days"])
        self.assertIsNone(by_title["Thing"]["recur"])
        self.assertEqual(by_title["Thing"]["unknown_fields"], ["recur"])
        self.assertIsNone(by_title["Item"]["status"])
        self.assertEqual(by_title["Item"]["unknown_fields"], ["status"])

        both = by_title["Both"]
        self.assertEqual(both["sprint_days"], 5)
        self.assertEqual(both["unknown_fields"], ["est_minutes"])
        self.assertEqual(both["est_source"], "unknown")

        self.assertEqual(by_title["Stretch"]["est_minutes"], 30)
        self.assertEqual(by_title["Long"]["est_minutes"], 90)
        self.assertEqual(by_title["Combo"]["est_minutes"], 90)
        self.assertEqual(by_title["About"]["est_minutes"], 45)
        self.assertNotIn("45", by_title["About"]["title"])
        kept = by_title["Keep"]
        self.assertEqual(kept["est_minutes"], 15)
        self.assertEqual(kept["est_source"], "note")
        self.assertNotIn("?", kept["title"])
        self.assertEqual(kept["unknown_fields"], [])

        self.assertEqual(by_title["Sprint task 7 days"]["sprint_days"], None)
        self.assertIn("7 days", by_title["Sprint task 7 days"]["title"])
        self.assertEqual(by_title["Compact"]["sprint_days"], 7)
        self.assertEqual(by_title["Reset"]["type"], "sprint")
        self.assertEqual(by_title["Reset"]["sprint_days"], 7)
        self.assertIsNone(by_title["Too big sprint: 40"]["sprint_days"])
        self.assertIn("sprint: 40", by_title["Too big sprint: 40"]["title"])
        self.assertEqual(by_title["Words status: nope"]["status"], "open")

        standup = by_title["Standup"]
        self.assertEqual(standup["type"], "recurring")
        self.assertEqual(standup["recur"], "every 2 weeks")
        self.assertEqual(by_title["standup"]["title"], "standup")
        self.assertEqual(by_title["standup"]["recur"], "daily")

        for task in doc["tasks"]:
            for field in VALUE_FIELDS:
                self.assertNotEqual(task[field], "?")
            if task["sprint_days"] is not None:
                self.assertIn(task["sprint_days"], range(1, 34))
            if task["est_minutes"] is not None:
                self.assertIsInstance(task["est_minutes"], int)

    def test_goal_continuation_and_blank_line_ends_goals(self) -> None:
        text = "\n".join(
            [
                "1. Health",
                "Health goals:",
                "- Sleep",
                "  eight hours",
                "",
                "- Call 20m",
            ]
        )
        doc = parse_lifecategories(text, source_note="goals")
        goals = doc["categories"][0]["goals"]
        self.assertEqual(len(goals), 1)
        self.assertEqual(goals[0]["name"], "Sleep")
        self.assertEqual(goals[0]["description"], "eight hours")
        self.assertEqual(goals[0]["source_anchor"], "3-4")
        self.assertEqual(len(doc["tasks"]), 1)
        self.assertEqual(doc["tasks"][0]["title"], "Call")
        self.assertEqual(doc["tasks"][0]["type"], "work")
        self.assertEqual(doc["tasks"][0]["est_minutes"], 20)

    def test_line_anchors_cover_the_source_line(self) -> None:
        text = "\n".join(
            [
                "Health goals:",
                "- Rest",
                "1. Health",
                "Planning",
                "- Book est: 10m",
                "  papers",
            ]
        )
        doc = parse_lifecategories("\ufeff" + text, source_note="anchored.txt")
        lines = text.splitlines()
        self.assertEqual(doc["categories"][0]["source_anchor"], "3")
        self.assertEqual(doc["categories"][0]["goals"][0]["source_anchor"], "2")
        book = doc["tasks"][0]
        self.assertEqual(book["source_anchor"], "5-6")
        self.assertEqual(book["title"], "Book")
        self.assertEqual(book["notes"], "papers")
        self.assertEqual(book["est_minutes"], 10)
        self._anchors_point_at_text(doc, lines)

    def test_rtf_text_and_indented_subhead(self) -> None:
        rtf = (
            r"{\rtf1\ansi"
            r"{\fonttbl{\f0\fswiss Helvetica;}}"
            r"{\info{\author Synthetic}}"
            r"Health goals:\par"
            r"\bullet\tab Sleep\par"
            r"1. Health\par"
            r"\tab Recurring\par"
            r"\bullet\tab Stretch 15m\par"
            r"}"
        )
        doc = parse_lifecategories(rtf, source_note="note.rtf")
        self._assert_shape(doc, "note.rtf")
        blob = json.dumps(doc)
        self.assertNotIn("Helvetica", blob)
        self.assertNotIn("fonttbl", blob)
        self.assertNotIn("Synthetic", blob)
        self.assertNotIn("\\par", blob)
        self.assertEqual(doc["categories"][0]["name"], "Health")
        self.assertEqual(doc["categories"][0]["goals"][0]["name"], "Sleep")
        task = doc["tasks"][0]
        self.assertEqual(task["title"], "Stretch")
        self.assertEqual(task["type"], "recurring")
        self.assertEqual(task["est_minutes"], 15)

        plain = parse_lifecategories("1. Health\n- See {\\rtf1 later\n", source_note="p")
        self.assertEqual(plain["tasks"][0]["title"], "See {\\rtf1 later")

    def test_fixture_files_and_rtf_bytes(self) -> None:
        text_path = FIXTURES / "sample.txt"
        text = text_path.read_text(encoding="utf-8")
        parsed = parse_lifecategories(text, source_note=str(text_path))
        self.assertEqual(read_lifecategories(text_path), parsed)
        self.assertEqual(read_lifecategories(text_path, source_note="alias")["source_note"], "alias")
        alpha, beta = parsed["categories"]
        self.assertEqual(alpha["name"], "Alpha")
        self.assertEqual(alpha["sort_order"], 1)
        self.assertEqual(alpha["source_anchor"], "4")
        self.assertEqual(alpha["goals"][0]["name"], "Rest")
        self.assertEqual(alpha["goals"][0]["source_anchor"], "2")
        by_title = {task["title"]: task for task in parsed["tasks"]}
        self.assertEqual(by_title["Stretch"]["type"], "recurring")
        self.assertEqual(by_title["Stretch"]["est_minutes"], 15)
        self.assertEqual(by_title["Stretch"]["source_anchor"], "6")
        self.assertEqual(by_title["Warm up"]["parent_id"], by_title["Stretch"]["id"])
        self.assertEqual(by_title["Warm up"]["source_anchor"], "7")
        self.assertTrue(by_title["Floss"]["out_of_scope"])
        self.assertEqual(by_title["Floss"]["type"], "habit-reserved")
        self.assertEqual(beta["name"], "Beta")
        self.assertEqual(beta["sort_order"], 2)
        self.assertEqual(beta["goals"], [])
        self.assertEqual(by_title["Ship"]["type"], "work")
        self.assertEqual(by_title["Ship"]["est_minutes"], 60)
        self.assertEqual(by_title["Ship"]["category_id"], beta["id"])

        rtf_path = FIXTURES / "sample.rtf"
        rtf_doc = read_lifecategories(rtf_path)
        self.assertEqual(
            rtf_doc,
            parse_lifecategories(read_rtf(rtf_path), source_note=str(rtf_path)),
        )
        blob = json.dumps(rtf_doc)
        for leaked in ("Helvetica", "fonttbl", "Synthetic", "fswiss"):
            self.assertNotIn(leaked, blob)
        self.assertEqual([cat["name"] for cat in rtf_doc["categories"]], ["Alpha", "Beta"])
        self.assertEqual(rtf_doc["categories"][0]["goals"][0]["name"], "Rest")
        rtf_titles = {task["title"]: task for task in rtf_doc["tasks"]}
        self.assertEqual(rtf_titles["Stretch"]["est_minutes"], 15)
        self.assertEqual(rtf_titles["Stretch"]["type"], "recurring")
        self.assertTrue(rtf_titles["Floss"]["out_of_scope"])
        self.assertEqual(rtf_titles["Ship"]["est_minutes"], 60)

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            coded = folder / "euro.rtf"
            coded.write_bytes(
                b"{\\rtf1\\ansi\\ansicpg1252 1. Health\\par \\bullet\\tab Pay \\'80\\par}"
            )
            euro = read_lifecategories(coded)
            self.assertIn("\u20ac", euro["tasks"][0]["title"])
            self.assertEqual(euro["tasks"][0]["source_note"], str(coded))

            plain = folder / "plain.txt"
            plain.write_text("1. Home\n- Paint\n", encoding="utf-8")
            named = read_lifecategories(plain, source_note="custom")
            self.assertEqual(named["source_note"], "custom")
            self.assertEqual(named["tasks"][0]["source_note"], "custom")
            self.assertEqual(named["tasks"][0]["title"], "Paint")

            messy = folder / "messy.txt"
            messy.write_bytes(b"1. Home\n- Caf\xff\n")
            decoded = read_lifecategories(messy)
            self.assertTrue(decoded["tasks"])
            self.assertEqual(decoded["categories"][0]["name"], "Home")

            as_text = folder / "really.rtf.txt"
            as_text.write_text(
                "{\\rtf1{\\fonttbl{\\f0 Helvetica;}}1. Health\\par - Pay\\par}",
                encoding="utf-8",
            )
            # The suffix is .txt; the body is still RTF and must be converted.
            converted = read_lifecategories(as_text)
            self.assertNotIn("fonttbl", json.dumps(converted))
            self.assertEqual(converted["tasks"][0]["title"], "Pay")

        missing = FIXTURES / "does-not-exist.txt"
        with self.assertRaises(FileNotFoundError):
            read_lifecategories(missing)

    def test_cli_prints_json(self) -> None:
        path = FIXTURES / "sample.txt"
        completed = subprocess.run(
            [sys.executable, "-m", "core.importers.lifecategories", str(path)],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        cli_doc = json.loads(completed.stdout)
        self.assertEqual(cli_doc, read_lifecategories(path))
        self.assertEqual(cli_doc["categories"][0]["name"], "Alpha")

        piped = subprocess.run(
            [sys.executable, "-m", "core.importers.lifecategories"],
            cwd=ROOT,
            input="1. Health\n- Call\n",
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(piped.returncode, 0, piped.stderr)
        stdin_doc = json.loads(piped.stdout)
        self.assertEqual(stdin_doc["source_note"], "<stdin>")
        self.assertEqual(stdin_doc["tasks"][0]["title"], "Call")

        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = main([str(path)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue()), cli_doc)
        stderr = io.StringIO()
        with redirect_stderr(stderr), redirect_stdout(io.StringIO()):
            missing = main([str(FIXTURES / "missing.txt")])
        self.assertEqual(missing, 1)
        self.assertIn("missing.txt", stderr.getvalue())

    def test_malformed_input_does_not_crash(self) -> None:
        samples = [
            "",
            "???",
            "1.",
            "1)",
            "2) ",
            "- ",
            "*\n*\n*",
            "Habit\n-\n?\n",
            "   goals:",
            "goals:",
            "Sprints:\n" + ("\t" * 40) + "- deep\n",
            "1. " + ("A" * 20000) + "\n- " + ("B" * 5000) + " ?\n",
            "\x00\x01 not a note \u2022",
            "===",
            "---",
            "{not rtf",
            "{\\rtf1 \\par",
            "1. :\n- [est: ?]\n",
            "0. Zero\n- Still here\n",
            "Recurring\nPlanning\nHabit\nSprints\n",
            "\n".join(f"{i}. N{i}" for i in range(1, 40)),
            "1. Health\n" + "\n".join("  " * i + "- item" for i in range(30)),
        ]
        for sample in samples:
            with self.subTest(sample=sample[:48]):
                doc = parse_lifecategories(sample, source_note="malformed")
                json.dumps(doc)
                self._assert_shape(doc, "malformed")

    def _assert_shape(self, doc: dict, source_note: str) -> None:
        self.assertEqual(set(doc), {"source_note", "categories", "tasks"})
        self.assertEqual(doc["source_note"], source_note)
        self.assertIsInstance(doc["categories"], list)
        self.assertIsInstance(doc["tasks"], list)
        category_ids = set()
        for cat in doc["categories"]:
            self.assertEqual(
                set(cat),
                {"id", "name", "sort_order", "source_note", "source_anchor", "goals"},
            )
            self.assertEqual(cat["source_note"], source_note)
            self.assertIsInstance(cat["sort_order"], int)
            self.assertNotIn(cat["id"], category_ids)
            category_ids.add(cat["id"])
            for goal in cat["goals"]:
                self.assertEqual(set(goal), GOAL_KEYS)
                self.assertEqual(goal["category_id"], cat["id"])
                self.assertEqual(goal["source_note"], source_note)
                self.assertTrue(goal["name"])
                self.assertNotEqual(goal["status"], "?")
        task_ids = set()
        for task in doc["tasks"]:
            self.assertEqual(set(task), TASK_KEYS)
            self.assertIn(task["type"], TASK_TYPES)
            self.assertEqual(task["source_note"], source_note)
            self.assertTrue(task["title"])
            self.assertIsNone(task["goal_id"])
            self.assertEqual(task["out_of_scope"], task["type"] == "habit-reserved")
            self.assertIn(task["est_source"], {None, "note", "unknown"})
            if task["est_source"] == "unknown":
                self.assertIsNone(task["est_minutes"])
                self.assertIn("est_minutes", task["unknown_fields"])
            if task["est_source"] == "note":
                self.assertIsInstance(task["est_minutes"], int)
            for field in VALUE_FIELDS:
                self.assertNotEqual(task[field], "?")
            if task["category_id"] is not None:
                self.assertIn(task["category_id"], category_ids)
            if task["parent_id"] is not None:
                self.assertIn(task["parent_id"], task_ids)
            task_ids.add(task["id"])
            if task["status"] is not None:
                self.assertIn(task["status"], {"open", "doing", "done", "blocked", "dropped"})
            if task["sprint_days"] is not None:
                self.assertIn(task["sprint_days"], range(1, 34))

    def _anchors_point_at_text(self, doc: dict, lines: list[str]) -> None:
        for task in doc["tasks"]:
            start, end = _span(task["source_anchor"])
            self.assertGreaterEqual(start, 1)
            self.assertLessEqual(end, len(lines))
            blob = "\n".join(lines[start - 1 : end])
            self.assertIn(task["title"].split()[0], blob)


def _span(anchor: str) -> tuple[int, int]:
    if "-" in anchor:
        start, end = anchor.split("-", 1)
        return int(start), int(end)
    number = int(anchor)
    return number, number


if __name__ == "__main__":
    unittest.main()
