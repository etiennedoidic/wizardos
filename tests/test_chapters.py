"""Chapter tree: folders, files, versions, moves, and path guards."""

from __future__ import annotations

import http.client
import json
import os
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from wizardos.core.chapters import Chapters, ChaptersClient, ChaptersClientError
from wizardos.core.grimoire import Grimoire
from wizardos.core.inbox import InboxClient
from wizardos.core.server import ServerConfig, serve


def _request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


class ChapterHttpTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.data = Path(self._tmp.name)
        self.outside = self.data / "outside"
        self.outside.mkdir()
        (self.outside / "secret.txt").write_text("top-secret-bytes", encoding="utf-8")
        self.httpd = None
        self.thread = None
        self._start()

    def tearDown(self) -> None:
        self._stop()
        self._tmp.cleanup()

    def _start(self) -> None:
        self._stop()
        self.config = ServerConfig(
            "127.0.0.1",
            0,
            self.data,
            self.data / "shell",
            self.data / "apps",
        )
        self.httpd = serve(self.config)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]
        self.client = ChaptersClient(self.config.host_url)

    def _stop(self) -> None:
        httpd = getattr(self, "httpd", None)
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
            self.httpd = None
        thread = getattr(self, "thread", None)
        if thread is not None:
            thread.join(timeout=5)
            self.thread = None

    def request(self, method, path, body=None, headers=None):
        return _request(self.port, method, path, body, headers)

    def post_json(self, path, payload):
        return self.request(
            "POST",
            path,
            json.dumps(payload).encode("utf-8"),
            {"Content-Type": "application/json"},
        )

    def test_tree_file_folder_and_version(self) -> None:
        status, folder = self.client.create_folder("lore/spells")
        self.assertEqual(status, 201)
        self.assertEqual(folder["type"], "folder")
        self.assertEqual(folder["path"], "lore/spells")
        self.assertIsNone(folder["version"])
        self.assertRegex(folder["modified"], r"Z$")
        again, existing = self.client.create_folder("lore/spells")
        self.assertEqual(again, 200)
        self.assertEqual(existing["path"], "lore/spells")

        created = self.client.create_file(
            "lore/spells/fire.md",
            "a spark",
            author="human",
            category="lore",
            links=["other"],
        )
        self.assertEqual(created["version"], 1)
        self.assertEqual(created["author"], "human")
        self.assertEqual(created["body"], "a spark")
        self.assertEqual(created["path"], "lore/spells/fire.md")
        self.assertEqual(created["links"], ["other"])
        mode = (self.data / "grimoire" / "lore" / "spells" / "fire.md").stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)

        fetched = self.client.get("lore/spells/fire.md")
        self.assertEqual(fetched["body"], "a spark")
        self.assertEqual(fetched["version"], 1)

        tree = self.client.tree()
        lore = next(node for node in tree["children"] if node["name"] == "lore")
        spells = next(node for node in lore["children"] if node["name"] == "spells")
        fire = next(node for node in spells["children"] if node["name"] == "fire.md")
        self.assertEqual(fire["version"], 1)
        self.assertEqual(fire["path"], "lore/spells/fire.md")
        self.assertIn("modified", fire)
        self.assertIsNone(lore["version"])

        spaced = self.client.create_file("lore/a b.md", "spaced", author="system")
        self.assertEqual(spaced["name"], "a b.md")
        self.assertEqual(self.client.get("lore/a b.md")["body"], "spaced")

    def test_put_conflict_and_agent_rule(self) -> None:
        self.client.create_file("journal/entry.md", "mine", author="human")
        updated = self.client.update(
            "journal/entry.md",
            1,
            author="human",
            body="edited",
        )
        self.assertEqual(updated["version"], 2)
        self.assertEqual(updated["author"], "human")
        self.assertEqual(updated["body"], "edited")

        with self.assertRaises(ChaptersClientError) as stale:
            self.client.update("journal/entry.md", 1, author="human", body="stale")
        self.assertEqual(stale.exception.status, 409)
        self.assertEqual(stale.exception.payload["base_version"], 1)
        self.assertEqual(stale.exception.payload["version"], 2)
        self.assertEqual(self.client.get("journal/entry.md")["body"], "edited")

        with self.assertRaises(ChaptersClientError) as forbidden:
            self.client.update("journal/entry.md", 1, author="agent", body="hijack")
        self.assertEqual(forbidden.exception.status, 403)
        self.assertIn("human", forbidden.exception.payload["message"])
        self.assertEqual(self.client.get("journal/entry.md")["version"], 2)
        self.assertEqual(self.client.get("journal/entry.md")["body"], "edited")

        agent = self.client.create_file("journal/draft.md", "bot", author="agent")
        edited = self.client.update(
            "journal/draft.md",
            agent["version"],
            author="agent",
            body="agent edit",
        )
        self.assertEqual(edited["author"], "agent")
        self.assertEqual(edited["body"], "agent edit")

    def test_move_file_and_folder(self) -> None:
        self.client.create_file("lore/spells/fire.md", "spark", author="human")
        self.client.create_folder("archive")
        moved = self.client.move("lore/spells/fire.md", "archive/fire.md")
        self.assertEqual(moved["path"], "archive/fire.md")
        self.assertEqual(moved["body"], "spark")
        self.assertEqual(moved["version"], 1)
        with self.assertRaises(ChaptersClientError) as missing:
            self.client.get("lore/spells/fire.md")
        self.assertEqual(missing.exception.status, 404)

        self.client.create_file("pack/inner/note.md", "packed", author="human")
        folder = self.client.move("pack", "stored")
        self.assertEqual(folder["type"], "folder")
        self.assertEqual(folder["path"], "stored")
        self.assertEqual(self.client.get("stored/inner/note.md")["body"], "packed")
        with self.assertRaises(ChaptersClientError) as into:
            self.client.move("stored", "stored/nested")
        self.assertEqual(into.exception.status, 400)
        self.assertIn("itself", into.exception.payload["message"])
        self.assertEqual(self.client.get("stored/inner/note.md")["body"], "packed")

    def test_rejects_traversal_symlink_nul_and_non_md(self) -> None:
        before = (self.outside / "secret.txt").read_text(encoding="utf-8")
        bad_paths = [
            "../outside/secret.md",
            "/tmp/secret.md",
            "lore/../../outside/secret.md",
            "note.txt",
            "lore/note.MD",
            "lore/.hidden.md",
            "~ /secret.md",
        ]
        for path in bad_paths:
            status, _headers, body = self.post_json(
                "/api/chapters/file",
                {"path": path, "body": "nope", "author": "human"},
            )
            self.assertEqual(status, 400, path)
            self.assertNotIn(b"top-secret-bytes", body)
        status, _headers, body = self.post_json(
            "/api/chapters/file",
            {"path": "lore/bad\u0000.md", "body": "nope", "author": "human"},
        )
        self.assertEqual(status, 400)
        self.assertIn("NUL", json.loads(body)["message"])
        self.assertEqual((self.outside / "secret.txt").read_text(encoding="utf-8"), before)
        self.assertFalse(any(self.outside.rglob("*.md")))

        linked = self.data / "grimoire" / "linked"
        linked.parent.mkdir(parents=True, exist_ok=True)
        linked.symlink_to(self.outside, target_is_directory=True)
        status, _headers, body = self.post_json(
            "/api/chapters/file",
            {"path": "linked/pwn.md", "body": "escape", "author": "human"},
        )
        self.assertEqual(status, 400)
        self.assertIn("symlink", json.loads(body)["message"])
        self.assertFalse((self.outside / "pwn.md").exists())

        self.client.create_file("safe.md", "real", author="human")
        note = self.data / "grimoire" / "safe.md"
        note.unlink()
        note.symlink_to(self.outside / "secret.txt")
        status, _headers, body = self.request("GET", "/api/chapters/safe.md")
        self.assertEqual(status, 400)
        self.assertNotIn(b"top-secret-bytes", body)
        status, _headers, body = self.request(
            "PUT",
            "/api/chapters/safe.md",
            json.dumps({"base_version": 1, "author": "human", "body": "overwrite"}).encode(),
            {"Content-Type": "application/json"},
        )
        self.assertIn(status, (400, 404))
        self.assertEqual((self.outside / "secret.txt").read_text(encoding="utf-8"), before)

    def test_inbox_chapter_is_in_the_tree(self) -> None:
        item = InboxClient(self.config.host_url).post_text("from the inbox")["items"][0]
        tree = self.client.tree()
        inbox = next(node for node in tree["children"] if node["name"] == "inbox")
        self.assertEqual(inbox["type"], "folder")
        self.assertEqual(inbox["path"], "inbox")
        files = [node for node in inbox["children"] if node["type"] == "file"]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["version"], 1)
        self.assertEqual(files[0]["path"], item["note_path"])
        fetched = self.client.get(item["note_path"])
        self.assertEqual(fetched["author"], "human")
        self.assertEqual(fetched["body"], "from the inbox")
        self.assertEqual(fetched["category"], "inbox")
        with self.assertRaises(ChaptersClientError) as forbidden:
            self.client.update(item["note_path"], 1, author="agent", body="hijack")
        self.assertEqual(forbidden.exception.status, 403)
        self.assertEqual(self.client.get(item["note_path"])["body"], "from the inbox")
        self.assertEqual(self.client.get(item["note_path"])["version"], 1)

    def test_flat_grimoire_routes_still_work(self) -> None:
        status, _headers, body = self.request(
            "POST",
            "/api/grimoire",
            json.dumps(
                {"body": "alpha unique spell", "author": "human", "id": "flat-note"}
            ).encode(),
            {"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        status, _headers, body = self.request("GET", "/api/grimoire/flat-note")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["body"], "alpha unique spell")
        status, _headers, body = self.request("GET", "/api/grimoire/search?q=alpha")
        self.assertEqual(status, 200)
        self.assertEqual([note["id"] for note in json.loads(body)], ["flat-note"])
        status, _headers, _body = self.request("GET", "/api/grimoire/flat-note/extra")
        self.assertEqual(status, 404)
        tree = self.client.tree()
        flat = next(node for node in tree["children"] if node["name"] == "flat-note.md")
        self.assertEqual(flat["version"], 1)
        self.assertEqual(self.client.get("flat-note.md")["body"], "alpha unique spell")

    def test_wos_ai_off_and_restart(self) -> None:
        def refuse(*_args, **_kwargs):
            raise AssertionError("chapters must not call out")

        with mock.patch.dict(os.environ, {"WOS_AI": "off"}):
            with mock.patch("urllib.request.urlopen", refuse):
                status, _headers, body = self.post_json(
                    "/api/chapters/file",
                    {"path": "offline/note.md", "body": "still here", "author": "human"},
                )
                self.assertEqual(status, 201)
                self.assertEqual(json.loads(body)["body"], "still here")
                status, _headers, body = self.request("GET", "/api/chapters/offline/note.md")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)["version"], 1)

        saved = (self.data / "grimoire" / "offline" / "note.md").read_bytes()
        self._stop()
        restored = Chapters(self.data)
        self.assertEqual(restored.read("offline/note.md")["body"], "still here")
        self.assertEqual(restored.read("offline/note.md")["version"], 1)
        self.assertEqual((self.data / "grimoire" / "offline" / "note.md").read_bytes(), saved)
        self._start()
        self.assertEqual(self.client.get("offline/note.md")["body"], "still here")

    def test_multi_segment_post_is_not_a_file_read(self) -> None:
        self.client.create_file("inbox/sub/note.md", "deep", author="human")
        status, headers, body = self.request(
            "POST",
            "/api/chapters/inbox/sub/note.md",
            b"{}",
            {"Content-Type": "application/json"},
        )
        self.assertEqual(status, 405)
        allow = ""
        for key, value in headers.items():
            if key.lower() == "allow":
                allow = value
        self.assertIn("GET", allow)
        self.assertIn("PUT", allow)
        self.assertNotIn(b"deep", body)
        self.assertEqual(self.client.get("inbox/sub/note.md")["body"], "deep")

    def test_empty_tree(self) -> None:
        tree = self.client.tree()
        self.assertEqual(tree["type"], "folder")
        self.assertEqual(tree["path"], "")
        self.assertIsNone(tree["version"])
        self.assertEqual(tree["children"], [])


class ChapterStoreTest(unittest.TestCase):
    def test_concurrent_updates_one_winner(self) -> None:
        with TemporaryDirectory() as raw:
            store = Chapters(raw)
            store.create_file("race.md", "base", author="human")
            workers = 4
            barrier = threading.Barrier(workers)
            results = []
            lock = threading.Lock()

            def attempt() -> None:
                barrier.wait(timeout=5)
                try:
                    updated = store.update("race.md", 1, author="human", body="won")
                except Exception as exc:
                    with lock:
                        results.append(("err", type(exc).__name__))
                else:
                    with lock:
                        results.append(("ok", updated["version"]))

            threads = [threading.Thread(target=attempt) for _ in range(workers)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
                self.assertFalse(thread.is_alive())
            wins = [item for item in results if item[0] == "ok"]
            self.assertEqual(wins, [("ok", 2)])
            self.assertEqual(len(results) - 1, workers - 1)
            self.assertEqual(store.read("race.md")["body"], "won")
            self.assertEqual(store.read("race.md")["version"], 2)

    def test_root_note_round_trip_with_grimoire(self) -> None:
        with TemporaryDirectory() as raw:
            data = Path(raw)
            Grimoire(data).create("flat", author="human", note_id="kept-id")
            store = Chapters(data)
            listed = store.tree()["children"]
            self.assertEqual(listed[0]["name"], "kept-id.md")
            self.assertEqual(listed[0]["version"], 1)
            opened = Grimoire(data)
            updated = store.update("kept-id.md", 1, author="system", body="flat revised")
            self.assertEqual(updated["version"], 2)
            self.assertEqual(updated["author"], "human")
            self.assertEqual(opened.get("kept-id").body, "flat revised")
            self.assertEqual([note.id for note in opened.search("revised")], ["kept-id"])


if __name__ == "__main__":
    unittest.main()
