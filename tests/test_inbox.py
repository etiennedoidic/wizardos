"""Inbox API: text, JSON, form, raw files, multipart, limit, restart."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from wizardos.core.grimoire import Grimoire, parse_note
from wizardos.core.inbox import (
    DEFAULT_MAX_BYTES,
    Inbox,
    InboxClient,
    InboxClientError,
    PayloadTooLarge,
    host_url,
)
from wizardos.core.server import ServerConfig, serve


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


def _header(headers, name):
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return ""


def _multipart(parts):
    """Build a multipart body. ``parts`` are (filename or None, type, bytes, field)."""

    boundary = "----wos-inbox-boundary"
    chunks = []
    for filename, content_type, data, field in parts:
        disposition = f'form-data; name="{field}"'
        if filename is not None:
            disposition += f'; filename="{filename}"'
        head = (
            f"--{boundary}\r\n"
            f"Content-Disposition: {disposition}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"\r\n"
        ).encode("utf-8")
        chunks.append(head + data + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    content_type = f"multipart/form-data; boundary={boundary}"
    return content_type, b"".join(chunks)


class InboxHttpTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.data = Path(self._tmp.name)
        self.httpd = None
        self.thread = None
        self._start()

    def tearDown(self) -> None:
        self._stop()
        self._tmp.cleanup()

    def _start(self, **kwargs) -> None:
        self._stop()
        values = {
            "host": "127.0.0.1",
            "port": 0,
            "data_dir": self.data,
            "shell_dir": self.data / "shell",
            "apps_dir": self.data / "apps",
            "max_body": DEFAULT_MAX_BYTES,
        }
        values.update(kwargs)
        self.config = ServerConfig(**values)
        self.httpd = serve(self.config)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]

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

    def items(self):
        status, _headers, body = self.request("GET", "/api/inbox")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        return payload["items"]

    def note_for(self, item):
        path = self.data / "grimoire" / item["note_path"]
        with path.open(encoding="utf-8", newline="\n") as handle:
            return parse_note(handle.read())

    def test_text_json_and_form_become_human_notes(self) -> None:
        client = InboxClient(self.config.host_url)
        self.assertEqual(client.base_url, self.config.host_url)
        posted = client.post_text("plain hello")
        self.assertEqual(len(posted["items"]), 1)
        plain = posted["items"][0]
        self.assertEqual(plain["kind"], "text")
        self.assertEqual(plain["text"], "plain hello")
        self.assertEqual(plain["size"], len("plain hello".encode("utf-8")))
        self.assertEqual(plain["sha256"], _sha256("plain hello".encode("utf-8")))
        self.assertEqual(plain["note_path"], f"inbox/{plain['id']}.md")
        note = self.note_for(plain)
        self.assertEqual(note.author, "human")
        self.assertEqual(note.category, "inbox")
        self.assertEqual(note.kind, "note")
        self.assertEqual(note.version, 1)
        self.assertEqual(note.body, "plain hello")
        self.assertEqual(note.id, plain["id"])

        posted = client.post_json("from json")
        self.assertEqual(posted["items"][0]["text"], "from json")
        self.assertEqual(self.note_for(posted["items"][0]).body, "from json")
        self.assertEqual(self.note_for(posted["items"][0]).author, "human")

        posted = client.post_form("from form")
        self.assertEqual(posted["items"][0]["text"], "from form")
        self.assertEqual(self.note_for(posted["items"][0]).body, "from form")

        status, headers, body = client.get(plain["id"])
        self.assertEqual(status, 200)
        self.assertIn("application/json", _header(headers, "Content-Type"))
        self.assertEqual(json.loads(body)["text"], "plain hello")

        listed = client.list_items()
        self.assertEqual(
            [item["text"] for item in listed],
            ["from form", "from json", "plain hello"],
        )

    def test_raw_binary_keeps_filename_type_and_bytes(self) -> None:
        payload = b"\x00\xff\xfe not utf-8 \r\n"
        status, _headers, body = self.request(
            "POST",
            "/api/inbox",
            body=payload,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": 'attachment; filename="notes.bin"',
            },
        )
        self.assertEqual(status, 201)
        item = json.loads(body)["items"][0]
        self.assertEqual(item["kind"], "file")
        self.assertEqual(item["filename"], "notes.bin")
        self.assertEqual(item["content_type"], "application/octet-stream")
        self.assertEqual(item["size"], len(payload))
        self.assertEqual(item["sha256"], _sha256(payload))
        self.assertIsNone(item["text"])
        note = self.note_for(item)
        self.assertEqual(note.author, "human")
        self.assertEqual(note.category, "inbox")
        self.assertEqual(note.kind, "file")
        self.assertIn(item["sha256"], note.body)
        self.assertIn("notes.bin", note.body)

        status, headers, downloaded = self.request("GET", f"/api/inbox/{item['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(downloaded, payload)
        self.assertIn("application/octet-stream", _header(headers, "Content-Type"))
        self.assertIn("notes.bin", _header(headers, "Content-Disposition"))
        blob = self.data / "inbox" / "blobs" / item["id"]
        self.assertEqual(blob.read_bytes(), payload)
        self.assertEqual(blob.stat().st_mode & 0o777, 0o600)

    def test_multipart_keeps_every_part(self) -> None:
        first = b"\x00\x01\x02"
        second = "second file é".encode("utf-8")
        third = b""
        content_type, body = _multipart(
            [
                ("a.bin", "application/octet-stream", first, "file"),
                ("b.txt", "text/plain", second, "file"),
                ("empty.dat", "application/x-custom", third, "file"),
                (None, "text/plain", b"a note from the form", "text"),
            ]
        )
        status, _headers, raw = self.request(
            "POST",
            "/api/inbox",
            body=body,
            headers={"Content-Type": content_type},
        )
        self.assertEqual(status, 201)
        created = json.loads(raw)["items"]
        self.assertEqual(len(created), 4)
        self.assertEqual([item["filename"] for item in created[:3]], ["a.bin", "b.txt", "empty.dat"])
        self.assertEqual(created[3]["kind"], "text")
        self.assertEqual(created[3]["text"], "a note from the form")
        by_name = {item["filename"]: item for item in created if item["filename"]}
        self.assertEqual(self.request("GET", f"/api/inbox/{by_name['a.bin']['id']}")[2], first)
        self.assertEqual(self.request("GET", f"/api/inbox/{by_name['b.txt']['id']}")[2], second)
        self.assertEqual(self.request("GET", f"/api/inbox/{by_name['empty.dat']['id']}")[2], third)
        self.assertEqual(by_name["empty.dat"]["content_type"], "application/x-custom")
        self.assertEqual(by_name["empty.dat"]["size"], 0)
        self.assertEqual(by_name["a.bin"]["sha256"], _sha256(first))
        for item in created:
            self.assertEqual(self.note_for(item).author, "human")
            self.assertTrue((self.data / "grimoire" / item["note_path"]).is_file())

    def test_nothing_is_dropped_for_empty_odd_or_unknown(self) -> None:
        cases = [
            ("text/plain; charset=utf-8", b"", "text", ""),
            ("text/plain; charset=iso-8859-1", bytes([0xE9]), "text", "é"),
            ("text/plain", b"\xff\xfe odd", "file", None),
            ("text/plain; charset=not-a-charset", b"abc", "file", None),
            ("application/x-unknown", b"\x00keep", "file", None),
            ("application/json", b'{"text":""}', "text", ""),
            ("application/json", b"[1, 2, 3]", "file", None),
            ("application/json", b"\xff", "file", None),
        ]
        for content_type, payload, kind, text in cases:
            status, _headers, body = self.request(
                "POST",
                "/api/inbox",
                body=payload,
                headers={"Content-Type": content_type},
            )
            self.assertEqual(status, 201, content_type)
            item = json.loads(body)["items"][0]
            self.assertEqual(item["kind"], kind, content_type)
            if kind == "text":
                self.assertEqual(item["text"], text, content_type)
                self.assertEqual(self.note_for(item).body, text)
            else:
                status, _headers, downloaded = self.request("GET", f"/api/inbox/{item['id']}")
                self.assertEqual(status, 200)
                self.assertEqual(downloaded, payload, content_type)
                self.assertEqual(item["sha256"], _sha256(payload))
        extra = self.request(
            "POST",
            "/api/inbox",
            body=b"text=hello+world&other=kept",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(extra[0], 201)
        texts = [item["text"] for item in json.loads(extra[2])["items"]]
        self.assertEqual(texts, ["hello world", "other=kept"])
        self.assertGreaterEqual(len(self.items()), len(cases) + 2)

    def test_list_is_newest_first_and_honors_limit(self) -> None:
        client = InboxClient(f"http://127.0.0.1:{self.port}")
        for word in ("one", "two", "three"):
            client.post_text(word)
        listed = client.list_items()
        self.assertEqual([item["text"] for item in listed], ["three", "two", "one"])
        limited = client.list_items(limit=2)
        self.assertEqual([item["text"] for item in limited], ["three", "two"])
        status, _headers, body = self.request("GET", "/api/inbox?limit=0")
        self.assertEqual(status, 400)
        self.assertIn("limit", json.loads(body)["message"])
        status, _headers, body = self.request("GET", "/api/inbox?limit=nope")
        self.assertEqual(status, 400)

    def test_over_max_is_a_clear_413_and_stores_nothing(self) -> None:
        self._start()
        self.httpd.application.config.inbox_max_bytes = 32
        payload = b"x" * 33
        status, _headers, body = self.request(
            "POST",
            "/api/inbox",
            body=payload,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(status, 413)
        error = json.loads(body)
        self.assertEqual(error["error"], "payload_too_large")
        self.assertEqual(error["status"], 413)
        self.assertIn("33", error["message"])
        self.assertIn("32", error["message"])
        self.assertIn("WOS_INBOX_MAX_BYTES", error["message"])
        self.assertEqual(self.items(), [])
        self.assertFalse((self.data / "inbox").exists())
        self.assertFalse((self.data / "grimoire" / "inbox").exists())
        status, _headers, body = self.request(
            "POST",
            "/api/inbox",
            body=b"x" * 32,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(len(json.loads(body)["items"]), 1)

    def test_huge_ish_file_under_the_default_max_is_kept(self) -> None:
        payload = b"z" * (1024 * 1024)
        status, _headers, body = self.request(
            "POST",
            "/api/inbox",
            body=payload,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(status, 201)
        item = json.loads(body)["items"][0]
        self.assertEqual(item["size"], len(payload))
        self.assertEqual(item["sha256"], _sha256(payload))
        self.assertEqual(self.request("GET", f"/api/inbox/{item['id']}")[2], payload)

    def test_wos_ai_off_still_accepts_text_and_files(self) -> None:
        def refuse(*_args, **_kwargs):
            raise AssertionError("inbox must not call out")

        with mock.patch.dict(os.environ, {"WOS_AI": "off"}):
            with mock.patch("urllib.request.urlopen", refuse):
                status, _headers, body = self.request(
                    "POST",
                    "/api/inbox",
                    body=b"offline note",
                    headers={"Content-Type": "text/plain"},
                )
                self.assertEqual(status, 201)
                item = json.loads(body)["items"][0]
                self.assertEqual(item["text"], "offline note")
                self.assertEqual(self.note_for(item).author, "human")
                blob = b"\x00offline-bytes"
                status, _headers, body = self.request(
                    "POST",
                    "/api/inbox",
                    body=blob,
                    headers={"Content-Type": "application/x-offline"},
                )
                self.assertEqual(status, 201)
                file_item = json.loads(body)["items"][0]
                self.assertEqual(
                    self.request("GET", f"/api/inbox/{file_item['id']}")[2],
                    blob,
                )

    def test_nothing_lost_across_restart(self) -> None:
        text = client_text = "survives restart"
        client = InboxClient(self.config.host_url)
        text_item = client.post_text(client_text)["items"][0]
        binary = b"\xff\x00restart-me"
        status, _headers, body = self.request(
            "POST",
            "/api/inbox",
            body=binary,
            headers={
                "Content-Type": "application/x-restart",
                "Content-Disposition": 'attachment; filename="keep.bin"',
            },
        )
        self.assertEqual(status, 201)
        file_item = json.loads(body)["items"][0]
        note_bytes = (self.data / "grimoire" / text_item["note_path"]).read_bytes()
        record_bytes = (self.data / "inbox" / "items" / f"{file_item['id']}.json").read_bytes()
        self._stop()

        restored = Inbox(self.data)
        listed = restored.list_items()
        self.assertEqual([item.id for item in listed], [file_item["id"], text_item["id"]])
        self.assertEqual(restored.get(text_item["id"]).text, text)
        self.assertEqual(restored.read_blob(file_item["id"]), binary)
        self.assertEqual((self.data / "grimoire" / text_item["note_path"]).read_bytes(), note_bytes)
        self.assertEqual(
            (self.data / "inbox" / "items" / f"{file_item['id']}.json").read_bytes(),
            record_bytes,
        )
        self.assertEqual(parse_note(note_bytes.decode("utf-8")).body, text)

        self._start()
        client = InboxClient(self.config.host_url)
        again = client.list_items()
        self.assertEqual([item["id"] for item in again], [file_item["id"], text_item["id"]])
        status, _headers, downloaded = client.get(file_item["id"])
        self.assertEqual(status, 200)
        self.assertEqual(downloaded, binary)

    def test_symlink_chapter_is_not_followed(self) -> None:
        outside = self.data / "outside"
        outside.mkdir()
        (outside / "canary.txt").write_text("safe", encoding="utf-8")
        chapter_parent = self.data / "grimoire"
        chapter_parent.mkdir()
        (chapter_parent / "inbox").symlink_to(outside, target_is_directory=True)
        status, _headers, body = self.request(
            "POST",
            "/api/inbox",
            body=b"do not escape",
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(status, 400)
        self.assertIn("symlink", json.loads(body)["message"])
        self.assertEqual(list(outside.iterdir()), [outside / "canary.txt"])
        self.assertFalse(any(path.suffix == ".md" for path in outside.iterdir()))

    def test_inbox_chapter_does_not_break_flat_grimoire_search(self) -> None:
        InboxClient(self.config.host_url).post_text("inbox only")
        store = Grimoire(self.data)
        store.create("alpha unique spell", author="human", note_id="flat-note")
        hits = store.search("alpha")
        self.assertEqual([note.id for note in hits], ["flat-note"])
        reopened = Grimoire(self.data)
        self.assertEqual([note.id for note in reopened.list()], ["flat-note"])

    def test_traversal_id_is_rejected(self) -> None:
        status, _headers, body = self.request("GET", "/api/inbox/..")
        self.assertIn(status, (400, 403, 404))
        self.assertNotIn(b"root", body)
        status, _headers, body = self.request("GET", "/api/inbox/missing-item")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"], "not_found")

    def test_client_reports_the_size_error(self) -> None:
        self.httpd.application.config.inbox_max_bytes = 4
        client = InboxClient(self.config.host_url)
        with self.assertRaises(InboxClientError) as caught:
            client.post_text("too big")
        self.assertEqual(caught.exception.status, 413)
        self.assertIn("WOS_INBOX_MAX_BYTES", str(caught.exception))

    def test_default_limits_and_host_url(self) -> None:
        self.assertEqual(DEFAULT_MAX_BYTES, 50 * 1024 * 1024)
        cfg = ServerConfig.from_env({})
        self.assertEqual(cfg.max_body, DEFAULT_MAX_BYTES)
        self.assertEqual(host_url(self.config), self.config.host_url)
        with mock.patch.dict(os.environ, {"WOS_URL": "http://127.0.0.1:9"}):
            self.assertEqual(host_url(self.config), self.config.host_url)
            self.assertEqual(host_url(), "http://127.0.0.1:9")
        with mock.patch.dict(os.environ, {"WOS_PORT": "9001"}, clear=False):
            os.environ.pop("WOS_URL", None)
            self.assertEqual(host_url(), "http://127.0.0.1:9001")


class InboxStoreTest(unittest.TestCase):
    def test_env_max_bytes(self) -> None:
        with TemporaryDirectory() as raw:
            with mock.patch.dict(os.environ, {"WOS_INBOX_MAX_BYTES": "8"}):
                store = Inbox(raw)
            with self.assertRaises(PayloadTooLarge) as caught:
                store.accept(b"012345678", content_type="application/octet-stream")
            self.assertIn("8", str(caught.exception))
            self.assertIn("WOS_INBOX_MAX_BYTES", str(caught.exception))
            self.assertEqual(store.list_items(), [])
            kept = store.accept(b"01234567", content_type="text/plain")
            self.assertEqual(kept[0].text, "01234567")


if __name__ == "__main__":
    unittest.main()
