"""Dev database: persistence, reset, seed, versions, Personal/Chores."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

from core.devdb import SCHEMA_ID, ConflictError, DevDB, DevDBError, atomic_write_json, reset, seed

ROOT = Path(__file__).resolve().parents[1]

PERSONAL = {
    "intake_date": "2026-06-01",
    "horizon_end": "2026-06-21",
    "hours_per_week": 40,
    "answers": {"focus": "Synthetic demo only."},
    "categories": [
        {
            "name": "Personal",
            "rank": 1,
            "plan": "demo-2026",
            "lists": [
                {
                    "name": "Chores",
                    "rank": 1,
                    "tasks": [
                        {
                            "key": "wash",
                            "title": "Wash the demo towels",
                            "type": "work",
                            "est_minutes": 480,
                            "est_source": "fixture",
                            "goal_rank": 1,
                            "cost_items": [
                                {"label": "demo soap", "amount": 300, "currency": "USD"}
                            ],
                            "refs": ["shelf-b"],
                            "steps": [
                                {
                                    "key": "dry",
                                    "title": "Wait for the dryer",
                                    "type": "work",
                                    "kind": "wait",
                                    "wait_days": 1,
                                    "goal_rank": 2,
                                }
                            ],
                        },
                        {
                            "key": "fold",
                            "title": "Fold the demo towels",
                            "type": "work",
                            "est_minutes": 60,
                            "est_source": "fixture",
                            "goal_rank": 3,
                            "plan_later": True,
                            "depends_on": ["dry"],
                            "wait_text": "when the dryer is free",
                            "recur_rule": None,
                        },
                    ],
                }
            ],
        }
    ],
}


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.id().replace(".", "_"))
        # Keep the file under the system temp via TemporaryDirectory-like mkdtemp.
        import tempfile

        self.dir = Path(tempfile.mkdtemp(prefix="wos-devdb-"))
        self.addCleanup(self._cleanup)

    def _cleanup(self) -> None:
        import shutil

        shutil.rmtree(self.dir, ignore_errors=True)

    def test_persists_across_reopen(self) -> None:
        with DevDB.open(self.dir) as db:
            saved = db.put_intake("house", PERSONAL, None)
            self.assertEqual(saved["version"], 1)
            self.assertEqual(saved["categories"][0]["name"], "Personal")
            self.assertEqual(saved["categories"][0]["rank"], 1)
            chores = saved["categories"][0]["lists"][0]
            self.assertEqual(chores["name"], "Chores")
            wash = chores["tasks"][0]
            self.assertEqual(wash["title"], "Wash the demo towels")
            self.assertEqual(wash["cost_items"][0]["amount"], 300)
            self.assertEqual(wash["refs"], ["shelf-b"])
            dry = wash["steps"][0]
            self.assertEqual(dry["kind"], "wait")
            self.assertEqual(dry["wait_days"], 1)
            fold = chores["tasks"][1]
            self.assertTrue(fold["plan_later"])
            self.assertEqual(fold["depends_on"], [dry["id"]])
            self.assertEqual(fold["wait_text"], "when the dryer is free")
            self.assertEqual(fold["goal_rank"], 3)
        with DevDB.open(self.dir) as again:
            loaded = again.get_intake("house")
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded["version"], 1)
        self.assertEqual(loaded["categories"][0]["lists"][0]["tasks"][1]["depends_on"], [dry["id"]])
        focus = next(item for item in loaded["answers"] if item["qid"] == "focus")
        self.assertEqual(focus["body"], "Synthetic demo only.")
        self.assertEqual(focus["author"], "human")
        self.assertEqual(focus["kind"], "intake")
        self.assertEqual(focus["session"], "house")
        self.assertEqual(loaded["session"], "house")
        self.assertEqual(loaded["progress"]["qids"], ["focus"])
        self.assertFalse(loaded["progress"]["finished"])
        self.assertEqual(loaded["start"], "2026-06-01")

    def test_stale_base_version_does_not_write(self) -> None:
        with DevDB.open(self.dir) as db:
            db.put_intake("house", PERSONAL, None)
            with self.assertRaises(ConflictError) as raised:
                db.put_intake("house", PERSONAL, 4)
            self.assertEqual(raised.exception.version, 1)
            self.assertEqual(raised.exception.base_version, 4)
            self.assertEqual(db.get_intake("house")["version"], 1)
            updated = db.put_intake(
                "house",
                {**PERSONAL, "answers": {"focus": "Still synthetic."}},
                1,
            )
            self.assertEqual(updated["version"], 2)
            focus = next(item for item in updated["answers"] if item["qid"] == "focus")
            self.assertEqual(focus["body"], "Still synthetic.")
            with self.assertRaises(DevDBError):
                db.put_intake("house", PERSONAL, True)  # type: ignore[arg-type]

    def test_reset_and_seed(self) -> None:
        with DevDB.open(self.dir) as db:
            db.put_intake("keep-me", {"answers": {"note": "other synthetic intake"}}, None)
        reset(self.dir)
        with DevDB.open(self.dir) as db:
            self.assertIsNone(db.get_intake("keep-me"))
        path = seed(self.dir)
        self.assertTrue(path.is_file())
        with DevDB.open(self.dir) as db:
            demo = db.get_intake("demo")
            self.assertIsNotNone(demo)
            assert demo is not None
            self.assertEqual(demo["categories"][0]["name"], "Personal")
            self.assertEqual(demo["categories"][0]["lists"][0]["name"], "Chores")
            titles = [
                task["title"]
                for task in demo["categories"][0]["lists"][0]["tasks"]
            ]
            self.assertIn("Water the synthetic fern", titles)
            self.assertIn("Buy demo soap", titles)
            soap = next(task for task in demo["categories"][0]["lists"][0]["tasks"] if task["title"] == "Buy demo soap")
            self.assertEqual(soap["source_note"], "dump-demo-1")
            notes = db.list_notes("demo")
            self.assertEqual(notes[0]["kind"], "Dump")
            self.assertEqual(notes[0]["tasks"][0]["source_note"], notes[0]["id"])
            items = db.list_plan_items("demo", "2026-06-01", "2026-06-28")
            self.assertTrue(items)
            self.assertTrue(any(item["category"] == "Personal" for item in items))
            self.assertTrue(any(item["list"] == "Chores" for item in items))
        # Seeding again keeps a second intake and refreshes the demo.
        with DevDB.open(self.dir) as db:
            db.put_intake("other", {"intake_date": "2026-07-01", "answers": {}}, None)
        seed(self.dir)
        with DevDB.open(self.dir) as db:
            self.assertIsNotNone(db.get_intake("other"))
            self.assertIsNotNone(db.get_intake("demo"))

    def test_commands(self) -> None:
        completed = subprocess.run(
            [sys.executable, "-m", "core.devdb", "reset", "--data", str(self.dir)],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        completed = subprocess.run(
            [sys.executable, "-m", "core.devdb", "seed", "--data", str(self.dir)],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("demo.json", completed.stdout)

    def test_atomic_write_keeps_the_previous_file(self) -> None:
        path = self.dir / "sample.json"
        atomic_write_json(path, {"version": 1, "schema": SCHEMA_ID})
        from unittest.mock import patch

        with patch("core.devdb.os.replace", side_effect=OSError("simulated failure")):
            with self.assertRaises(OSError):
                atomic_write_json(path, {"version": 2})
        import json

        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["version"], 1)
        self.assertEqual(list(self.dir.glob("*.tmp")), [])
        with DevDB.open(self.dir) as db:
            db.put_intake("house", PERSONAL, None)
        with patch("core.devdb.os.replace", side_effect=OSError("simulated failure")):
            with self.assertRaises(OSError):
                with DevDB.open(self.dir) as db:
                    db.put_intake("house", PERSONAL, 1)
        with DevDB.open(self.dir) as db:
            self.assertEqual(db.get_intake("house")["version"], 1)
        self.assertEqual(list(self.dir.rglob("*.tmp")), [])

    def test_history_snapshots_survive_reset_unless_hard(self) -> None:
        with DevDB.open(self.dir) as db:
            db.put_intake("house", PERSONAL, None)
            db.put_intake("house", PERSONAL, 1)
        history = self.dir / "history"
        snapshots = list(history.glob("intake-*.json"))
        self.assertGreaterEqual(len(snapshots), 2)
        import json

        versions = [json.loads(path.read_text(encoding="utf-8"))["version"] for path in snapshots]
        self.assertIn(2, versions)
        self.assertEqual(json.loads(snapshots[0].read_text(encoding="utf-8"))["schema"], SCHEMA_ID)
        reset(self.dir)
        self.assertFalse((self.dir / "intakes" / "house.json").is_file())
        self.assertGreaterEqual(len(list(history.glob("intake-*.json"))), 2)
        reset(self.dir, hard=True)
        self.assertEqual(list(history.glob("*.json")), [])

    def test_markdown_export_lists_goals_tasks_and_source_notes(self) -> None:
        with DevDB.open(self.dir) as db:
            db.put_intake("house", PERSONAL, None)
            db.add_note(
                "dump-house-1",
                intake_id="house",
                kind="Dump",
                text="Synthetic note for the towels.",
                by="human",
            )
            category_id, list_id = db.ensure_list("house", "Personal", "Chores", plan="demo-2026")
            db.add_tasks(
                "house",
                [{"key": "soap", "title": "Buy demo soap", "type": "work", "est_minutes": 15}],
                category_id=category_id,
                list_id=list_id,
                source_note="dump-house-1",
            )
        chapter = self.dir / "grimoire" / "intake" / "personal.md"
        text = chapter.read_text(encoding="utf-8")
        self.assertIn("# Personal", text)
        self.assertIn("Chores", text)
        self.assertIn("Wash the demo towels", text)
        self.assertIn("Buy demo soap", text)
        self.assertIn("dump-house-1", text)
        self.assertIn("Synthetic note for the towels.", text)

    def test_seance_goal_shape_and_shared_task_fields(self) -> None:
        document = {
            "start": "2026-01-01",
            "categories": [
                {
                    "name": "Home",
                    "rank": 1,
                    "goals": [
                        {
                            "name": "Demo upkeep",
                            "tasks": [
                                {"title": "Sweep the demo hall", "minutes": 90, "cost": 4000}
                            ],
                        }
                    ],
                }
            ],
        }
        with DevDB.open(self.dir) as db:
            saved = db.put_intake("year-2026", document, None)
        goal = saved["categories"][0]["goals"][0]
        task = goal["tasks"][0]
        self.assertEqual(goal["name"], "Demo upkeep")
        self.assertEqual(task["title"], "Sweep the demo hall")
        self.assertEqual(task["minutes"], 90)
        self.assertEqual(task["est_minutes"], 90)
        self.assertEqual(task["cost"], 4000)
        flat = next(item for item in saved["tasks"] if item["id"] == task["id"])
        self.assertEqual(flat["title"], task["title"])
        self.assertEqual(flat["minutes"], 90)
        self.assertEqual(saved["start"], "2026-01-01")
        self.assertEqual(saved["answers"], [])
        self.assertEqual(saved["progress"]["answered"], 0)


if __name__ == "__main__":
    unittest.main()
