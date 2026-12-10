"""Seance API: Anthropic reply saved as linked grimoire notes. No network."""

from __future__ import annotations

import io
import json
import os
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from wizardos.core.grimoire import Grimoire
from wizardos.core.seance import (
    AI_OFF_MESSAGE,
    ANTHROPIC_VERSION,
    API_PREFIX,
    DEFAULT_MODEL,
    MESSAGES_URL,
    MISSING_KEY_MESSAGE,
    ROUTES,
    register,
)
from tests.test_grimoire import _Config, _FakeRouter

SECRET = "sk-ant-seance-test-key-9f3c2a"
FILE_SECRET = "sk-ant-seance-file-key-77ab"
OTHER_SECRET = "sk-ant-seance-other-key-should-not-send"


class _Response:
    """Context manager standing in for the object ``urlopen`` returns."""

    def __init__(self, payload: dict) -> None:
        self._payload = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def _reply_payload(*chunks: str) -> dict:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-4-5",
        "content": [{"type": "text", "text": chunk} for chunk in chunks],
        "stop_reason": "end_turn",
    }


class SeanceApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.data = Path(self._tmp.name)
        self._home = TemporaryDirectory()
        self.home = Path(self._home.name)
        self.router = _FakeRouter()
        register(self.router)
        self.config = _Config(self.data)
        self.urlopen = mock.Mock(side_effect=AssertionError("network is disabled"))
        self._patches = [
            mock.patch("wizardos.core.seance.urllib.request.urlopen", self.urlopen),
            mock.patch("wizardos.core.seance.Path.home", return_value=self.home),
            mock.patch.dict(
                os.environ,
                {
                    "ANTHROPIC_API_KEY": "",
                    "ANTHROPIC_MODEL": "",
                    "WOS_AI": "",
                },
                clear=False,
            ),
        ]
        for patch in self._patches:
            patch.start()

    def tearDown(self) -> None:
        for patch in reversed(self._patches):
            patch.stop()
        self._tmp.cleanup()
        self._home.cleanup()

    def call(self, body=None, *, raw: bytes | None = None):
        if raw is None:
            raw = b"" if body is None else json.dumps(body).encode("utf-8")
        return self.router.dispatch(
            "POST",
            "/api/seance",
            body=raw,
            config=self.config,
        )

    def store(self) -> Grimoire:
        return Grimoire(self.data)

    def write_key_file(self, text: str) -> Path:
        path = self.home / "wos" / "config" / "anthropic.key"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def note_names(self) -> list[str]:
        root = self.data / "grimoire"
        if not root.exists():
            return []
        return sorted(path.name for path in root.iterdir())

    def assert_secret_absent(self, payload: object, *secrets: str, logs: str = "") -> None:
        blob = payload if isinstance(payload, str) else json.dumps(payload)
        for secret in secrets:
            self.assertNotIn(secret, blob)
            self.assertNotIn(secret, logs)


class RegisterTest(SeanceApiTest):
    def test_register_mounts_post(self) -> None:
        mounted = [
            (method, pattern)
            for method, pattern, _compiled, _handler in self.router.routes
        ]
        self.assertEqual(
            mounted,
            [(method, pattern) for method, pattern, _name in ROUTES],
        )
        self.assertEqual(mounted, [("POST", API_PREFIX)])
        with self.assertRaises(ValueError):
            register(self.router)


class SuccessTest(SeanceApiTest):
    def test_saves_prompt_and_linked_reply(self) -> None:
        store = self.store()
        kettle = store.create(
            "The kettle is iron and sings at dawn.",
            author="human",
            category="lore",
            kind="note",
            note_id="kettle",
        )
        hearth = store.create(
            "The hearth faces north.",
            author="system",
            category="lore",
            kind="note",
            note_id="hearth",
        )
        # A file key must lose to the environment variable.
        self.write_key_file(OTHER_SECRET + "\n")
        os.environ["ANTHROPIC_API_KEY"] = "  " + SECRET + "\n"
        os.environ["ANTHROPIC_MODEL"] = "  claude-test-model  "
        prompt = "What does the kettle note imply?"
        captured: dict = {}

        def urlopen(req, timeout=None):
            captured["req"] = req
            captured["timeout"] = timeout
            return _Response(
                _reply_payload("The kettle ", "sings."),
            )

        self.urlopen.side_effect = urlopen
        with self.assertLogs("wizardos.core.seance", level="INFO") as logs:
            status, payload = self.call(
                {
                    "context_note_ids": ["kettle", "hearth", "kettle"],
                    "prompt": prompt,
                }
            )

        self.assertEqual(status, 200)
        self.assertEqual(payload["reply"], "The kettle sings.")
        self.assertEqual(payload["model"], "claude-test-model")
        prompt_id = payload["prompt_id"]
        reply_id = payload["reply_id"]
        self.assertNotEqual(prompt_id, reply_id)

        prompt_note = self.store().get(prompt_id)
        reply_note = self.store().get(reply_id)
        self.assertEqual(prompt_note.author, "human")
        self.assertEqual(prompt_note.body, prompt)
        self.assertEqual(prompt_note.model, "")
        self.assertEqual(prompt_note.kind, "prompt")
        self.assertEqual(prompt_note.category, "seance")
        self.assertEqual(prompt_note.derived_from, ())
        self.assertEqual(prompt_note.version, 1)

        self.assertEqual(reply_note.author, "agent")
        self.assertEqual(reply_note.model, "claude-test-model")
        self.assertEqual(reply_note.body, "The kettle sings.")
        self.assertEqual(reply_note.kind, "reply")
        self.assertEqual(reply_note.category, "seance")
        self.assertEqual(reply_note.version, 1)
        self.assertEqual(
            reply_note.derived_from,
            (prompt_id, "kettle", "hearth"),
        )
        self.assertEqual(self.store().get("kettle"), kettle)
        self.assertEqual(self.store().get("hearth"), hearth)

        req = captured["req"]
        self.assertEqual(req.full_url, MESSAGES_URL)
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(captured["timeout"], 60)
        self.assertEqual(req.get_header("X-api-key"), SECRET)
        self.assertNotIn("X-api-key", req.headers)
        self.assertEqual(req.unredirected_hdrs.get("X-api-key"), SECRET)
        self.assertEqual(req.get_header("Anthropic-version"), ANTHROPIC_VERSION)
        sent = json.loads(req.data.decode("utf-8"))
        self.assertEqual(sent["model"], "claude-test-model")
        self.assertEqual(sent["max_tokens"], 4096)
        self.assertIsInstance(sent["system"], str)
        self.assertEqual(sent["messages"][0]["role"], "user")
        content = sent["messages"][0]["content"]
        self.assertIn(prompt, content)
        self.assertIn(kettle.body, content)
        self.assertIn(hearth.body, content)
        self.assertIn("kettle", content)
        self.assertNotIn(SECRET, content)
        self.assertNotIn(OTHER_SECRET, content)

        log_text = "\n".join(logs.output)
        self.assert_secret_absent(payload, SECRET, FILE_SECRET, OTHER_SECRET, logs=log_text)
        self.assertIn(prompt_id, log_text)
        self.assertIn(reply_id, log_text)
        self.assertNotIn(prompt, log_text)
        self.assertNotIn("The kettle sings.", log_text)

    def test_default_model_when_env_is_blank(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        os.environ["ANTHROPIC_MODEL"] = "   "
        captured: dict = {}

        def urlopen(req, timeout=None):
            captured["req"] = req
            return _Response(_reply_payload("plain answer"))

        self.urlopen.side_effect = urlopen
        status, payload = self.call(
            {"context_note_ids": [], "prompt": "Hello"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["model"], DEFAULT_MODEL)
        self.assertEqual(payload["reply"], "plain answer")
        sent = json.loads(captured["req"].data.decode("utf-8"))
        self.assertEqual(sent["model"], DEFAULT_MODEL)
        reply = self.store().get(payload["reply_id"])
        self.assertEqual(reply.model, DEFAULT_MODEL)
        self.assertEqual(reply.author, "agent")
        self.assertEqual(reply.derived_from, (payload["prompt_id"],))
        self.assertEqual(self.store().get(payload["prompt_id"]).author, "human")
        self.assert_secret_absent(payload, SECRET)


class AiOffTest(SeanceApiTest):
    def test_wos_ai_off_is_503_plain_text_and_does_not_call_out(self) -> None:
        os.environ["WOS_AI"] = "off"
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        self.store().create("context", author="human", note_id="kettle")
        before = self.note_names()
        status, payload = self.call(
            {"context_note_ids": ["kettle"], "prompt": "Ask anyway"},
        )
        self.assertEqual(status, 503)
        self.assertIsInstance(payload, str)
        self.assertEqual(payload, AI_OFF_MESSAGE)
        self.assertIn("Copy the prompt and context", payload)
        self.assertIn("save the reply as a note", payload)
        self.urlopen.assert_not_called()
        self.assertEqual(self.note_names(), before)
        self.assert_secret_absent(payload, SECRET)


class MissingKeyTest(SeanceApiTest):
    def test_missing_key_is_a_clear_error(self) -> None:
        cases = (
            "no env and no file",
            "blank env",
            "blank file",
        )
        for name in cases:
            with self.subTest(name=name):
                self.urlopen.reset_mock()
                os.environ["ANTHROPIC_API_KEY"] = ""
                key_path = self.home / "wos" / "config" / "anthropic.key"
                if key_path.exists():
                    key_path.unlink()
                if name == "blank env":
                    os.environ["ANTHROPIC_API_KEY"] = "  \n"
                if name == "blank file":
                    self.write_key_file("  \n")
                status, payload = self.call(
                    {"context_note_ids": [], "prompt": "Need a key"},
                )
                self.assertEqual(status, 503)
                self.assertIsInstance(payload, dict)
                self.assertEqual(payload["error"], "missing_api_key")
                self.assertEqual(payload["status"], 503)
                self.assertEqual(payload["message"], MISSING_KEY_MESSAGE)
                self.assertIn("ANTHROPIC_API_KEY", payload["message"])
                self.assertIn("anthropic.key", payload["message"])
                self.urlopen.assert_not_called()
                self.assertEqual(self.note_names(), [])
                self.assert_secret_absent(payload, SECRET, FILE_SECRET)

    def test_key_path_that_is_a_directory_does_not_raise(self) -> None:
        path = self.home / "wos" / "config" / "anthropic.key"
        path.mkdir(parents=True)
        status, payload = self.call(
            {"context_note_ids": [], "prompt": "Need a key"},
        )
        self.assertEqual(status, 503)
        self.assertEqual(payload["error"], "missing_api_key")
        self.assertIn("directory", payload["message"])
        self.assertNotIn(str(path), payload["message"])
        self.urlopen.assert_not_called()


class KeyFileTest(SeanceApiTest):
    def test_key_is_read_from_file_when_env_is_unset(self) -> None:
        self.write_key_file("  " + FILE_SECRET + "\n")
        os.environ["ANTHROPIC_API_KEY"] = ""
        os.environ["ANTHROPIC_MODEL"] = "claude-from-file"
        self.store().create(
            "A note from the shelf.",
            author="human",
            note_id="shelf",
        )
        captured: dict = {}

        def urlopen(req, timeout=None):
            captured["req"] = req
            return _Response(_reply_payload("From the file key."))

        self.urlopen.side_effect = urlopen
        with self.assertLogs("wizardos.core.seance", level="INFO") as logs:
            status, payload = self.call(
                {"context_note_ids": ["shelf"], "prompt": "Read the shelf."},
            )
        self.assertEqual(status, 200)
        self.assertEqual(payload["reply"], "From the file key.")
        self.assertEqual(captured["req"].get_header("X-api-key"), FILE_SECRET)
        reply = self.store().get(payload["reply_id"])
        self.assertEqual(reply.author, "agent")
        self.assertEqual(reply.model, "claude-from-file")
        self.assertEqual(reply.derived_from, (payload["prompt_id"], "shelf"))
        self.assertEqual(self.store().get(payload["prompt_id"]).author, "human")
        log_text = "\n".join(logs.output)
        self.assert_secret_absent(payload, FILE_SECRET, SECRET, logs=log_text)
        sent = captured["req"].data.decode("utf-8")
        self.assertNotIn(FILE_SECRET, sent)


class SecretLeakTest(SeanceApiTest):
    def test_key_never_appears_in_responses_or_logs(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        self.store().create("public context", author="human", note_id="page")

        def explode(req, timeout=None):
            raise RuntimeError(f"socket failed {SECRET} during handshake")

        self.urlopen.side_effect = explode
        with self.assertLogs("wizardos.core.seance", level="DEBUG") as logs:
            status, payload = self.call(
                {"context_note_ids": ["page"], "prompt": "Hello"},
            )
        self.assertEqual(status, 500)
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["error"], "internal_error")
        self.assertIn("socket failed", payload["message"])
        self.assertIn("[redacted]", payload["message"])
        self.assertIn("during handshake", payload["message"])
        log_text = "\n".join(logs.output)
        self.assertIn("[redacted]", log_text)
        self.assertIn("socket failed", log_text)
        self.assert_secret_absent(payload, SECRET, logs=log_text)
        self.assertEqual(self.note_names(), ["page.md"])

        def echo(req, timeout=None):
            self.assertEqual(req.get_header("X-api-key"), SECRET)
            return _Response(_reply_payload(f"you said {SECRET} back"))

        self.urlopen.side_effect = echo
        with self.assertLogs("wizardos.core.seance", level="INFO") as logs:
            status, payload = self.call(
                {"context_note_ids": ["page"], "prompt": "Echo"},
            )
        self.assertEqual(status, 200)
        self.assertIn("[redacted]", payload["reply"])
        self.assertNotIn(SECRET, payload["reply"])
        reply = self.store().get(payload["reply_id"])
        self.assertNotIn(SECRET, reply.body)
        self.assertIn("[redacted]", reply.body)
        log_text = "\n".join(logs.output)
        self.assert_secret_absent(payload, SECRET, logs=log_text)
        self.assertNotIn(SECRET, reply.model)

    def test_note_id_equal_to_the_key_is_not_echoed(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        status, payload = self.call(
            {"context_note_ids": [SECRET], "prompt": "id is the key"},
        )
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"], "NotFoundError")
        self.assertEqual(payload["id"], "[redacted]")
        self.assertIn("note not found", payload["message"])
        self.assertNotIn(SECRET, payload["message"])
        self.assert_secret_absent(payload, SECRET)
        self.urlopen.assert_not_called()
        self.assertEqual(self.note_names(), [])

    def test_upstream_body_containing_the_key_is_scrubbed(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET

        def urlopen(req, timeout=None):
            raw = json.dumps(
                {"type": "error", "error": {"type": "api_error", "message": f"bad {SECRET} token"}}
            ).encode("utf-8")
            raise urllib.error.HTTPError(
                MESSAGES_URL,
                401,
                f"denied {SECRET}",
                Message(),
                io.BytesIO(raw),
            )

        self.urlopen.side_effect = urlopen
        with self.assertLogs("wizardos.core.seance", level="ERROR") as logs:
            status, payload = self.call(
                {"context_note_ids": [], "prompt": "Hello"},
            )
        self.assertEqual(status, 502)
        self.assertEqual(payload["error"], "UpstreamError")
        self.assertEqual(payload["status"], 502)
        self.assertIn("401", payload["message"])
        self.assertIn("[redacted]", payload["message"])
        self.assertIn("bad", payload["message"])
        log_text = "\n".join(logs.output)
        self.assert_secret_absent(payload, SECRET, logs=log_text)
        self.assertEqual(self.note_names(), [])


class UnknownNoteTest(SeanceApiTest):
    def test_unknown_context_note_is_404_and_does_not_call_out(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        self.store().create("kept", author="human", note_id="kept-note")
        status, payload = self.call(
            {
                "context_note_ids": ["kept-note", "missing-note"],
                "prompt": "Use both",
            }
        )
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"], "NotFoundError")
        self.assertEqual(payload["status"], 404)
        self.assertEqual(payload["id"], "missing-note")
        self.assertIn("missing-note", payload["message"])
        self.urlopen.assert_not_called()
        self.assertEqual(self.note_names(), ["kept-note.md"])
        self.assertEqual(self.store().get("kept-note").body, "kept")
        self.assert_secret_absent(payload, SECRET)


class UpstreamErrorTest(SeanceApiTest):
    def test_upstream_http_error_is_502_and_does_not_save(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        self.store().create("context", author="human", note_id="kept-note")

        def urlopen(req, timeout=None):
            raw = b'{"type":"error","error":{"type":"api_error","message":"overloaded"}}'
            raise urllib.error.HTTPError(
                MESSAGES_URL,
                529,
                "Overloaded",
                Message(),
                io.BytesIO(raw),
            )

        self.urlopen.side_effect = urlopen
        status, payload = self.call(
            {"context_note_ids": ["kept-note"], "prompt": "Go"},
        )
        self.assertEqual(status, 502)
        self.assertEqual(payload["error"], "UpstreamError")
        self.assertEqual(payload["status"], 502)
        self.assertIn("529", payload["message"])
        self.assertIn("overloaded", payload["message"])
        self.assertEqual(self.note_names(), ["kept-note.md"])
        self.assert_secret_absent(payload, SECRET)

    def test_upstream_network_error_is_502(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET

        def urlopen(req, timeout=None):
            raise urllib.error.URLError("name or service not known")

        self.urlopen.side_effect = urlopen
        status, payload = self.call(
            {"context_note_ids": [], "prompt": "Go"},
        )
        self.assertEqual(status, 502)
        self.assertEqual(payload["error"], "UpstreamError")
        self.assertIn("name or service not known", payload["message"])
        self.assertEqual(self.note_names(), [])
        self.urlopen.assert_called_once()


class BadRequestTest(SeanceApiTest):
    def test_missing_fields_are_400(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        status, payload = self.call({"prompt": "only"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "ValidationError")
        self.assertIn("context_note_ids", payload["message"])

        status, payload = self.call({"context_note_ids": []})
        self.assertEqual(status, 400)
        self.assertIn("prompt", payload["message"])

        status, payload = self.call({"context_note_ids": "kettle", "prompt": "x"})
        self.assertEqual(status, 400)

        status, payload = self.call(["nope"])
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "ValidationError")
        self.urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
