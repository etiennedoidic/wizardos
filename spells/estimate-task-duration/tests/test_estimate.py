"""Synthetic past-durations notes for the estimate-task-duration spell."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

SPELL_DIR = Path(__file__).resolve().parents[1]
if str(SPELL_DIR) not in sys.path:
    sys.path.insert(0, str(SPELL_DIR))

from estimate_task_duration import (  # noqa: E402
    EST_SOURCE_SEANCE,
    NullSeance,
    SeanceGuess,
    duration_to_minutes,
    estimate_task_duration,
    main,
    parse_past_durations,
    sprint_length_days,
    tokenize,
)


NOTE = """
# synthetic past durations, not a personal log

Hyphi market website sprint: 33d
Market email: 45m
Alpha website redesign: 2d
Beta website redesign: 4d
Paint the barn: 6h
Weekly review: 30m
Short sprint: 2w
""".lstrip("\n")


class ParseTests(unittest.TestCase):
    def test_parses_units_case_and_spacing(self) -> None:
        text = "\n".join(
            [
                "Hyphi market website sprint: 33d",
                "  Quick edit:  90m  ",
                "Deep work: 2H",
                "Block: 1w",
                "Half: 1.5h",
                "Spaced: 2 h",
            ]
        )
        entries = parse_past_durations(text)
        self.assertEqual(
            [(row.label, row.unit, row.est_minutes) for row in entries],
            [
                ("Hyphi market website sprint", "d", 33 * 480),
                ("Quick edit", "m", 90),
                ("Deep work", "h", 120),
                ("Block", "w", 7 * 480),
                ("Half", "h", 90),
                ("Spaced", "h", 120),
            ],
        )
        self.assertEqual(entries[0].line_number, 1)
        self.assertEqual(entries[0].line, "Hyphi market website sprint: 33d")

    def test_line_numbers_count_skipped_lines(self) -> None:
        entries = parse_past_durations("\n\nHyphi market website sprint: 33d\n")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].line_number, 3)

    def test_last_colon_separates_the_duration(self) -> None:
        entries = parse_past_durations("Topic: subtopic: 3d\n")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].label, "Topic: subtopic")
        self.assertEqual(entries[0].est_minutes, 3 * 480)

    def test_malformed_lines_are_skipped(self) -> None:
        text = "\n".join(
            [
                "",
                "   ",
                "# comment: 9d",
                "no colon here",
                "Broken: yesterday",
                "Broken: 2 hours",
                "Broken: 2x",
                "Broken: 2hr",
                "Broken: -2h",
                ": 2h",
                "Only label:",
                "Trailing: 2h # nope",
                "Empty fraction: .5h",
                "Dangling: 5.",
                "Weird: 33d extra",
                "::: ",
                "Still good: 15m",
                "\x00 junk: not-a-duration",
            ]
        )
        entries = parse_past_durations(text)
        self.assertEqual([row.label for row in entries], ["Still good"])
        self.assertEqual(entries[0].est_minutes, 15)

    def test_windows_newlines(self) -> None:
        entries = parse_past_durations("Market email: 45m\r\nPaint the barn: 6h\r\n")
        self.assertEqual([row.est_minutes for row in entries], [45, 360])

    def test_zero_days_is_well_formed(self) -> None:
        entries = parse_past_durations("Nothing: 0d\n")
        self.assertEqual(entries[0].est_minutes, 0)
        self.assertIsNone(sprint_length_days(entries[0].amount, entries[0].unit))


class ConversionTests(unittest.TestCase):
    def test_documented_units(self) -> None:
        self.assertEqual(duration_to_minutes(90, "m"), 90)
        self.assertEqual(duration_to_minutes(2, "h"), 120)
        self.assertEqual(duration_to_minutes(1, "d"), 480)
        self.assertEqual(duration_to_minutes(3, "d"), 1440)
        self.assertEqual(duration_to_minutes(14, "d"), 6720)
        self.assertEqual(duration_to_minutes(33, "d"), 15840)
        self.assertEqual(duration_to_minutes(1, "w"), 3360)
        self.assertEqual(duration_to_minutes(2, "w"), 6720)
        self.assertEqual(duration_to_minutes("1.5", "h"), 90)

    def test_half_to_even_minutes(self) -> None:
        self.assertEqual(duration_to_minutes(Decimal("90.5"), "m"), 90)
        self.assertEqual(duration_to_minutes(Decimal("91.5"), "m"), 92)

    def test_sprint_length_respects_1_to_33(self) -> None:
        self.assertEqual(sprint_length_days(1, "d"), 1)
        self.assertEqual(sprint_length_days(33, "d"), 33)
        self.assertEqual(sprint_length_days(14, "d"), 14)
        self.assertEqual(sprint_length_days(1, "w"), 7)
        self.assertEqual(sprint_length_days(2, "w"), 14)
        self.assertIsNone(sprint_length_days(0, "d"))
        self.assertIsNone(sprint_length_days(34, "d"))
        self.assertIsNone(sprint_length_days(5, "w"))
        self.assertIsNone(sprint_length_days(2, "h"))
        self.assertIsNone(sprint_length_days(90, "m"))
        self.assertIsNone(sprint_length_days(Decimal("1.5"), "d"))

    def test_two_weeks_equals_fourteen_days(self) -> None:
        self.assertEqual(duration_to_minutes(2, "w"), duration_to_minutes(14, "d"))
        self.assertEqual(sprint_length_days(2, "w"), sprint_length_days(14, "d"))


class MatchTests(unittest.TestCase):
    def test_word_overlap_is_case_insensitive(self) -> None:
        result = estimate_task_duration(
            "HYPHI Market, website!",
            "sprint",
            NOTE,
        )
        self.assertEqual(result.est_minutes, 33 * 480)
        self.assertEqual(result.sprint_days, 33)
        self.assertEqual(result.est_source, "note:Hyphi market website sprint: 33d")

    def test_stopwords_and_punctuation_do_not_decide_the_match(self) -> None:
        result = estimate_task_duration(
            "Build the website for the market",
            "work",
            NOTE,
        )
        self.assertEqual(result.est_source, "note:Hyphi market website sprint: 33d")
        self.assertIsNone(result.sprint_days)
        self.assertEqual(result.est_minutes, 33 * 480)

    def test_tie_prefers_the_earlier_line(self) -> None:
        note = "\n".join(
            [
                "Zeta website redesign: 4d",
                "Alpha website redesign: 2d",
            ]
        )
        result = estimate_task_duration("website redesign", "planning", note)
        self.assertEqual(result.est_source, "note:Zeta website redesign: 4d")
        self.assertEqual(result.est_minutes, 4 * 480)
        self.assertIsNone(result.sprint_days)

    def test_tie_prefers_more_shared_words(self) -> None:
        note = "\n".join(
            [
                "Alpha beta: 1h",
                "Alpha beta gamma delta: 9h",
            ]
        )
        result = estimate_task_duration("alpha beta gamma", "work", note)
        self.assertEqual(result.est_source, "note:Alpha beta gamma delta: 9h")
        self.assertEqual(result.est_minutes, 9 * 60)

    def test_minimum_score_boundary(self) -> None:
        note = "\n".join(
            [
                "alpha beta: 2h",
                "alpha beta gamma: 3d",
            ]
        )
        at_floor = estimate_task_duration("alpha yellow", "work", note)
        self.assertEqual(at_floor.est_source, "note:alpha beta: 2h")
        # One shared word out of three on each side is 1/3, under the floor.
        below = estimate_task_duration(
            "alpha yellow zebra",
            "work",
            "alpha beta gamma: 3d\n",
        )
        self.assertEqual(below.est_source, "default:work")
        self.assertEqual(below.est_minutes, 120)

    def test_no_overlap_falls_back(self) -> None:
        result = estimate_task_duration("unrelated filing chore", "work", NOTE)
        self.assertEqual(result.est_source, "default:work")

    def test_empty_title_falls_back(self) -> None:
        result = estimate_task_duration("the, and.", "planning", NOTE)
        self.assertEqual(result.est_source, "default:planning")
        self.assertEqual(tokenize("the, and."), frozenset())

    def test_sprint_day_bounds_on_a_match(self) -> None:
        short = estimate_task_duration("Quick edit", "sprint", "Quick edit: 1d\n")
        long = estimate_task_duration("Quick edit", "sprint", "Quick edit: 34d\n")
        hours = estimate_task_duration("Quick edit", "sprint", "Quick edit: 2h\n")
        week = estimate_task_duration("Short sprint", "sprint", NOTE)
        self.assertEqual(short.sprint_days, 1)
        self.assertEqual(short.est_minutes, 480)
        self.assertIsNone(long.sprint_days)
        self.assertEqual(long.est_minutes, 34 * 480)
        self.assertEqual(long.est_source, "note:Quick edit: 34d")
        self.assertIsNone(hours.sprint_days)
        self.assertEqual(hours.est_minutes, 120)
        self.assertEqual(week.sprint_days, 14)
        self.assertEqual(week.est_minutes, 14 * 480)

    def test_non_sprint_match_does_not_set_sprint_days(self) -> None:
        result = estimate_task_duration("Paint the barn", "planning", NOTE)
        self.assertEqual(result.est_minutes, 6 * 60)
        self.assertIsNone(result.sprint_days)
        self.assertEqual(result.est_source, "note:Paint the barn: 6h")

    def test_recurring_can_still_match_a_note(self) -> None:
        result = estimate_task_duration("Weekly review", "recurring", NOTE)
        self.assertEqual(result.est_minutes, 30)
        self.assertIsNone(result.sprint_days)
        self.assertEqual(result.est_source, "note:Weekly review: 30m")


class DefaultTests(unittest.TestCase):
    def test_each_type_without_a_match(self) -> None:
        expected = {
            "planning": (1440, None),
            "sprint": (6720, 14),
            "work": (120, None),
            "recurring": (None, None),
            "habit-reserved": (None, None),
        }
        for task_type, (minutes, sprint_days) in expected.items():
            with self.subTest(task_type=task_type):
                result = estimate_task_duration("no such task anywhere", task_type)
                self.assertEqual(result.est_minutes, minutes)
                self.assertEqual(result.sprint_days, sprint_days)
                self.assertEqual(result.est_source, f"default:{task_type}")

    def test_empty_and_garbage_notes_use_the_default(self) -> None:
        for note in (None, "", "   \n# only a comment\nnope\nBroken: yesterday\n"):
            result = estimate_task_duration("Hyphi market website", "work", note)
            self.assertEqual(result.est_source, "default:work")
            self.assertEqual(result.est_minutes, 120)

    def test_unknown_type_raises(self) -> None:
        for bad in ("habit", "Work", "", "purchase"):
            with self.assertRaises(ValueError):
                estimate_task_duration("Hyphi market website", bad, NOTE)


class SeanceTests(unittest.TestCase):
    def test_stub_returns_none_and_is_optional(self) -> None:
        self.assertIsNone(NullSeance().estimate("Anything", "work"))
        plain = estimate_task_duration("Anything", "work")
        stubbed = estimate_task_duration("Anything", "work", seance=NullSeance())
        self.assertEqual(plain, stubbed)
        self.assertEqual(plain.est_source, "default:work")
        self.assertNotEqual(plain.est_source, EST_SOURCE_SEANCE)

    def test_hook_fills_a_gap_and_labels_the_agent(self) -> None:
        def hook(title: str, task_type: str) -> SeanceGuess:
            self.assertEqual(title, "Brand new chore")
            self.assertEqual(task_type, "sprint")
            return SeanceGuess(est_minutes=77, sprint_days=9)

        result = estimate_task_duration("Brand new chore", "sprint", seance=hook)
        self.assertEqual(result.est_minutes, 77)
        self.assertEqual(result.sprint_days, 9)
        self.assertEqual(result.est_source, "agent:seance")

    def test_callable_hook_and_none_decline(self) -> None:
        used = estimate_task_duration(
            "Brand new chore",
            "work",
            seance=lambda title, task_type: SeanceGuess(est_minutes=15, sprint_days=9),
        )
        declined = estimate_task_duration(
            "Brand new chore",
            "planning",
            seance=lambda title, task_type: None,
        )
        self.assertEqual(used.est_minutes, 15)
        self.assertIsNone(used.sprint_days)
        self.assertEqual(used.est_source, "agent:seance")
        self.assertEqual(declined.est_source, "default:planning")
        self.assertEqual(declined.est_minutes, 1440)

    def test_out_of_range_sprint_days_are_dropped(self) -> None:
        result = estimate_task_duration(
            "Brand new chore",
            "sprint",
            seance=lambda title, task_type: SeanceGuess(est_minutes=15, sprint_days=40),
        )
        self.assertEqual(result.est_minutes, 15)
        self.assertIsNone(result.sprint_days)
        self.assertEqual(result.est_source, "agent:seance")

    def test_note_match_skips_the_hook(self) -> None:
        calls: list[str] = []

        def hook(title: str, task_type: str) -> SeanceGuess:
            calls.append(title)
            return SeanceGuess(est_minutes=1)

        result = estimate_task_duration(
            "Market email",
            "work",
            NOTE,
            seance=hook,
        )
        self.assertEqual(calls, [])
        self.assertEqual(result.est_source, "note:Market email: 45m")
        self.assertEqual(result.est_minutes, 45)

    def test_bad_hook_return_is_rejected(self) -> None:
        with self.assertRaises(TypeError):
            estimate_task_duration(
                "Anything",
                "work",
                seance=lambda title, task_type: 12,  # type: ignore[return-value]
            )
        with self.assertRaises(ValueError):
            estimate_task_duration(
                "Anything",
                "work",
                seance=lambda title, task_type: SeanceGuess(est_minutes=-5),
            )
        with self.assertRaises(TypeError):
            estimate_task_duration("Anything", "work", seance=object())  # type: ignore[arg-type]


class CliTests(unittest.TestCase):
    def test_module_prints_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            note = Path(tmp) / "past.txt"
            note.write_text("Hyphi market website sprint: 33d\nBroken: nope\n", encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "estimate_task_duration",
                    "--title",
                    "Hyphi market website",
                    "--type",
                    "sprint",
                    "--past-durations",
                    str(note),
                ],
                cwd=SPELL_DIR,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(
            payload,
            {
                "est_minutes": 33 * 480,
                "est_source": "note:Hyphi market website sprint: 33d",
                "sprint_days": 33,
            },
        )

    def test_module_default_and_errors(self) -> None:
        default = subprocess.run(
            [
                sys.executable,
                "-m",
                "estimate_task_duration",
                "--title",
                "Loose end",
                "--type",
                "habit-reserved",
            ],
            cwd=SPELL_DIR,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(default.returncode, 0, default.stderr)
        self.assertEqual(
            json.loads(default.stdout),
            {
                "est_minutes": None,
                "est_source": "default:habit-reserved",
                "sprint_days": None,
            },
        )

        bad_type = subprocess.run(
            [sys.executable, "-m", "estimate_task_duration", "--title", "X", "--type", "nope"],
            cwd=SPELL_DIR,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(bad_type.returncode, 1)
        self.assertIn("unknown task type", bad_type.stderr)

        missing = subprocess.run(
            [
                sys.executable,
                "-m",
                "estimate_task_duration",
                "--title",
                "X",
                "--type",
                "work",
                "--past-durations",
                str(SPELL_DIR / "no-such-note.txt"),
            ],
            cwd=SPELL_DIR,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(missing.returncode, 1)
        self.assertIn("no-such-note.txt", missing.stderr)

        usage = subprocess.run(
            [sys.executable, "-m", "estimate_task_duration"],
            cwd=SPELL_DIR,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(usage.returncode, 2)

    def test_main_returns_zero(self) -> None:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = main(["--title", "Loose end", "--type", "work"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(buffer.getvalue())["est_minutes"], 120)


if __name__ == "__main__":
    unittest.main()
