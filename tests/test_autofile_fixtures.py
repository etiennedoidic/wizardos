"""Contract for the synthetic autofile fixtures.

The inbox notes, the chapter tree, and the expected placements are written
for these tests. They are not copies of anyone's notes.
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "autofile"
CHAPTER_NAMES = ("hyphi", "business", "band", "log")
NOTE_KEYS = ("id", "text", "created")
PART_KEYS = (
    "heading",
    "chapter",
    "subchapter",
    "file",
    "action",
    "match",
    "derived_from",
    "text",
)
HABIT_KEYS = ("habit", "minutes", "date", "chapter", "kind", "derived_from")
_CREATED = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"
)
_OTHER_CHAPTERS = {
    "hyphi": ("business", "band", "log"),
    "business": ("hyphi", "band", "log"),
    "band": ("hyphi", "business", "log"),
    "log": ("hyphi", "business", "band"),
}


def _load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _notes_by_id() -> dict[str, dict]:
    return {note["id"]: note for note in _load("inbox.json")}


class AutofileFixtureTest(unittest.TestCase):
    def test_inbox_has_three_notes(self) -> None:
        notes = _load("inbox.json")
        self.assertEqual(len(notes), 3)
        self.assertEqual(
            [note["id"] for note in notes],
            ["inbox-multi-topic", "inbox-habit-line", "inbox-hyphi-marketing"],
        )

    def test_notes_use_inbox_shape(self) -> None:
        for note in _load("inbox.json"):
            self.assertEqual(tuple(note), NOTE_KEYS)
            self.assertIsInstance(note["id"], str)
            self.assertTrue(note["id"])
            self.assertIsInstance(note["text"], str)
            self.assertTrue(note["text"])
            self.assertRegex(note["created"], _CREATED)
            self.assertNotIn("@", note["text"])
            self.assertNotIn("http://", note["text"])
            self.assertNotIn("https://", note["text"])

    def test_chapter_tree_is_names_only(self) -> None:
        chapters = _load("chapters.json")
        self.assertEqual(len(chapters), 4)
        names = []
        for node in chapters:
            self.assertEqual(set(node), {"name", "children"})
            self.assertEqual(node["children"], [])
            names.append(node["name"])
        self.assertEqual(tuple(names), CHAPTER_NAMES)

    def test_placements_follow_the_inbox(self) -> None:
        notes = _load("inbox.json")
        placements = _load("placements.json")
        self.assertEqual(
            [item["inbox_id"] for item in placements],
            [note["id"] for note in notes],
        )

    def test_multi_topic_splits_hyphi_and_app_ideas(self) -> None:
        note = _notes_by_id()["inbox-multi-topic"]
        placement = _load("placements.json")[0]
        self.assertFalse(placement["stays_in_inbox"])
        self.assertIsNone(placement["habit_log"])
        self.assertEqual(len(placement["parts"]), 2)
        hyphi, ideas = placement["parts"]
        self.assertEqual(hyphi["heading"], "Hyphi")
        self.assertEqual(hyphi["chapter"], "hyphi")
        self.assertEqual(hyphi["file"], "hyphi/hyphi.md")
        self.assertEqual(hyphi["match"], "chapter-name")
        self.assertEqual(ideas["heading"], "App ideas")
        self.assertEqual(ideas["chapter"], "business")
        self.assertEqual(ideas["file"], "business/app-ideas.md")
        self.assertEqual(ideas["match"], "keyword")
        self.assertTrue(note["text"].startswith("Hyphi: " + hyphi["text"]))
        self.assertTrue(note["text"].endswith("App ideas: " + ideas["text"]))
        self.assertIn("\n\n", note["text"])

    def test_habit_line_placement(self) -> None:
        note = _notes_by_id()["inbox-habit-line"]
        placement = _load("placements.json")[1]
        self.assertEqual(note["text"], "practiced bass line 20 minutes")
        self.assertNotIn("\n", note["text"])
        self.assertTrue(placement["stays_in_inbox"])
        self.assertEqual(placement["parts"], [])
        habit = placement["habit_log"]
        self.assertEqual(tuple(habit), HABIT_KEYS)
        self.assertEqual(habit["habit"], "bass line")
        self.assertEqual(habit["minutes"], 20)
        self.assertIsInstance(habit["minutes"], int)
        self.assertEqual(habit["date"], note["created"][:10])
        self.assertEqual(habit["chapter"], "log")
        self.assertEqual(habit["kind"], "habit-log")
        self.assertEqual(habit["derived_from"], note["id"])

    def test_marketing_paragraph_goes_to_hyphi(self) -> None:
        note = _notes_by_id()["inbox-hyphi-marketing"]
        placement = _load("placements.json")[2]
        self.assertGreater(len(note["text"].split()), 80)
        self.assertNotIn("\n", note["text"])
        self.assertNotIn("Hyphi:", note["text"])
        self.assertFalse(placement["stays_in_inbox"])
        self.assertIsNone(placement["habit_log"])
        self.assertEqual(len(placement["parts"]), 1)
        part = placement["parts"][0]
        self.assertEqual(part["heading"], "")
        self.assertEqual(part["chapter"], "hyphi")
        self.assertEqual(part["file"], "hyphi/marketing.md")
        self.assertEqual(part["match"], "keyword")
        self.assertEqual(part["text"], note["text"])
        self.assertTrue(part["text"].startswith("Hyphi "))

    def test_parts_are_new_files_under_named_chapters(self) -> None:
        names = {node["name"] for node in _load("chapters.json")}
        for placement in _load("placements.json"):
            for part in placement["parts"]:
                self.assertEqual(tuple(part), PART_KEYS)
                self.assertIn(part["chapter"], names)
                self.assertEqual(part["subchapter"], "")
                self.assertEqual(part["action"], "new")
                self.assertIn(part["match"], ("chapter-name", "keyword"))
                self.assertEqual(part["file"].split("/", 1)[0], part["chapter"])
                self.assertTrue(part["file"].endswith(".md"))
                if part["heading"]:
                    self.assertNotIn(part["heading"], part["text"])

    def test_band_has_no_placement(self) -> None:
        chapters = [
            part["chapter"]
            for placement in _load("placements.json")
            for part in placement["parts"]
        ]
        self.assertNotIn("band", chapters)
        habit_chapters = [
            placement["habit_log"]["chapter"]
            for placement in _load("placements.json")
            if placement["habit_log"] is not None
        ]
        self.assertEqual(habit_chapters, ["log"])

    def test_derived_from_is_the_inbox_id(self) -> None:
        for placement in _load("placements.json"):
            inbox_id = placement["inbox_id"]
            for part in placement["parts"]:
                self.assertEqual(part["derived_from"], inbox_id)
            habit = placement["habit_log"]
            if habit is not None:
                self.assertEqual(habit["derived_from"], inbox_id)

    def test_part_text_does_not_name_another_chapter(self) -> None:
        for placement in _load("placements.json"):
            for part in placement["parts"]:
                words = set(re.findall(r"[A-Za-z]+", part["text"].lower()))
                for other in _OTHER_CHAPTERS[part["chapter"]]:
                    self.assertNotIn(other, words)
                if part["match"] != "habit-log":
                    self.assertNotIn("practiced", words)
                    self.assertNotIn("minute", words)
                    self.assertNotIn("minutes", words)


if __name__ == "__main__":
    unittest.main()
