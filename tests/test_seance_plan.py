"""Plan my year: built-in planner, Anthropic, and the intake adapter. No network."""

from __future__ import annotations

import io
import json
import os
import re
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from core.seance_plan import (
    AI_FAILED_NOTICE,
    AI_OFF_NOTICE,
    ANTHROPIC_VERSION,
    API_PREFIX,
    DEFAULT_MODEL,
    DEFAULT_START,
    GENERATE_PATH,
    MESSAGES_URL,
    ROUTES,
    PlanError,
    plan_intake,
    register,
)
from tests.test_grimoire import _Config, _FakeRouter

SECRET = "sk-ant-seance-plan-key-9f3c2a"
FILE_SECRET = "sk-ant-seance-plan-file-key-77ab"
OTHER_SECRET = "sk-ant-seance-plan-other-key-should-not-send"
FIXTURE = Path(__file__).parent / "fixtures" / "seance_plan" / "intake.json"
UI = Path(__file__).resolve().parents[1] / "apps" / "seance" / "ui"
API_BASE = "http://127.0.0.1:8733"


def _load_intake() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class _Response:
    """Context manager standing in for the object ``urlopen`` returns."""

    def __init__(self, payload: dict | list | str) -> None:
        if isinstance(payload, str):
            self._payload = payload.encode("utf-8")
        else:
            self._payload = json.dumps(payload).encode("utf-8")
        self.status = 200

    def read(self, _limit: int = -1) -> bytes:
        if _limit is not None and _limit >= 0:
            return self._payload[:_limit]
        return self._payload

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def _reply_payload(text: str) -> dict:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-4-5",
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
    }


def _ai_plan_text() -> str:
    body = {
        "estimates": [
            {
                "category": "Health",
                "rank": 1,
                "goal": "Run a 10k",
                "task": "Long run",
                "minutes": 120,
                "cost": 5000,
            }
        ],
        "plan": {
            "start": "2026-01-01",
            "months": [
                {
                    "index": 1,
                    "quarter": 1,
                    "label": "2026-01",
                    "minutes": 120,
                    "cost": 5000,
                    "items": [],
                }
            ],
            "quarters": [],
            "totals": {"minutes": 120, "cost": 5000},
        },
    }
    return json.dumps(body)


class SeancePlanTest(unittest.TestCase):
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
            mock.patch("core.seance_plan.urllib.request.urlopen", self.urlopen),
            mock.patch("core.seance_plan.Path.home", return_value=self.home),
            mock.patch.dict(
                os.environ,
                {
                    "ANTHROPIC_API_KEY": "",
                    "ANTHROPIC_MODEL": "",
                    "WOS_AI": "",
                    "WOS_API_BASE": API_BASE,
                    "WOS_PORT": "",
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

    def call(self, path: str, body=None, *, raw: bytes | None = None):
        if raw is None:
            raw = b"" if body is None else json.dumps(body).encode("utf-8")
        return self.router.dispatch(
            "POST",
            path,
            body=raw,
            config=self.config,
        )

    def propose(self, intake_id: str = "year-2026"):
        return self.call(API_PREFIX, {"intake_id": intake_id})

    def write_key_file(self, text: str) -> Path:
        path = self.home / "wos" / "config" / "anthropic.key"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def assert_secret_absent(self, payload: object, *secrets: str, logs: str = "") -> None:
        blob = payload if isinstance(payload, str) else json.dumps(payload)
        for secret in secrets:
            self.assertNotIn(secret, blob)
            self.assertNotIn(secret, logs)
            self.assertNotIn(secret, logs.replace("[redacted]", ""))


def _http_error(url: str, status: int, payload: bytes, reason: str = "error") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, status, reason, Message(), io.BytesIO(payload))


class RegisterTest(SeancePlanTest):
    def test_register_mounts_propose_and_accept(self) -> None:
        mounted = [
            (method, pattern)
            for method, pattern, _compiled, _handler in self.router.routes
        ]
        self.assertEqual(
            mounted,
            [(method, pattern) for method, pattern, _name in ROUTES],
        )
        self.assertEqual(
            mounted,
            [("POST", API_PREFIX), ("POST", API_PREFIX + "/accept")],
        )
        with self.assertRaises(ValueError):
            register(self.router)


class DeterministicPlannerTest(SeancePlanTest):
    def test_same_intake_is_the_same_plan(self) -> None:
        intake = _load_intake()
        first = plan_intake(intake)
        second = plan_intake(json.loads(json.dumps(intake)))
        self.assertEqual(first, second)
        self.urlopen.assert_not_called()

    def test_rank_allocates_time_and_cost_across_the_year(self) -> None:
        plan = plan_intake(_load_intake())
        estimates = plan["estimates"]
        self.assertEqual(
            estimates,
            [
                {
                    "category": "Health",
                    "rank": 1,
                    "goal": "Run a 10k",
                    "task": "Long run",
                    "minutes": 90,
                    "cost": 4000,
                    "minutes_source": "intake",
                    "cost_source": "intake",
                },
                {
                    "category": "Home",
                    "rank": 2,
                    "goal": "Fix the roof",
                    "task": "Call a roofer",
                    "minutes": 60,
                    "cost": 0,
                    "minutes_source": "default",
                    "cost_source": "default",
                },
            ],
        )
        months = plan["plan"]["months"]
        self.assertEqual(len(months), 12)
        self.assertEqual(plan["plan"]["start"], "2026-01-01")
        self.assertEqual(months[0]["label"], "2026-01")
        self.assertEqual(months[0]["quarter"], 1)
        self.assertEqual(months[0]["minutes"], 12)
        self.assertEqual(months[0]["cost"], 500)
        self.assertEqual(months[0]["items"][0]["task"], "Long run")
        self.assertEqual(months[8]["label"], "2026-09")
        self.assertEqual(months[8]["quarter"], 3)
        self.assertEqual(months[8]["minutes"], 15)
        self.assertEqual(months[8]["items"][0]["task"], "Call a roofer")
        self.assertEqual(months[8]["items"][0]["category"], "Home")
        quarters = {row["quarter"]: row for row in plan["plan"]["quarters"]}
        self.assertEqual(quarters[1]["minutes"], 35)
        self.assertEqual(quarters[1]["cost"], 1500)
        self.assertEqual(quarters[1]["categories"], ["Health"])
        self.assertEqual(quarters[3]["minutes"], 37)
        self.assertEqual(quarters[3]["cost"], 1000)
        self.assertEqual(quarters[3]["categories"], ["Health", "Home"])
        self.assertEqual(quarters[4]["minutes"], 45)
        self.assertEqual(plan["plan"]["totals"], {"minutes": 150, "cost": 4000})
        self.assertEqual(
            sum(month["minutes"] for month in months),
            sum(row["minutes"] for row in estimates),
        )
        self.assertEqual(
            sum(month["cost"] for month in months),
            sum(row["cost"] for row in estimates),
        )

    def test_equal_ranks_share_months_with_the_remainder_first(self) -> None:
        categories = []
        for name in ("A", "B", "C", "D", "E"):
            categories.append(
                {
                    "name": name,
                    "rank": 1,
                    "goals": [{"name": "Goal", "tasks": [{"title": name, "minutes": 1, "cost": 0}]}],
                }
            )
        months = plan_intake({"categories": categories})["plan"]["months"]
        placed = [month["items"][0]["category"] if month["items"] else "" for month in months]
        self.assertEqual(placed, ["A", "", "", "B", "", "", "C", "", "D", "", "E", ""])

    def test_hours_and_cost_cents_are_accepted(self) -> None:
        intake = {
            "year": 2027,
            "categories": [
                {
                    "title": "Study",
                    "rank": 1,
                    "goals": [
                        {
                            "title": "Read",
                            "tasks": [{"name": "Chapter", "hours": 1.5, "cost_cents": 250}],
                        }
                    ],
                }
            ],
        }
        result = plan_intake(intake)
        row = result["estimates"][0]
        self.assertEqual(row["category"], "Study")
        self.assertEqual(row["goal"], "Read")
        self.assertEqual(row["task"], "Chapter")
        self.assertEqual(row["minutes"], 90)
        self.assertEqual(row["cost"], 250)
        self.assertEqual(row["minutes_source"], "intake")
        self.assertEqual(row["cost_source"], "intake")
        self.assertEqual(result["plan"]["start"], "2027-01-01")
        self.assertEqual(result["plan"]["totals"]["minutes"], 90)

    def test_missing_start_uses_the_fixed_default(self) -> None:
        result = plan_intake({"categories": [], "start": "not-a-date"})
        self.assertEqual(result["plan"]["start"], DEFAULT_START)
        self.assertEqual(len(result["plan"]["months"]), 12)
        self.assertEqual(result["plan"]["totals"], {"minutes": 0, "cost": 0})

    def test_year_that_starts_in_november_labels_the_next_year(self) -> None:
        result = plan_intake({"start": "2026-11-15", "categories": []})
        labels = [month["label"] for month in result["plan"]["months"]]
        self.assertEqual(labels[0], "2026-11")
        self.assertEqual(labels[1], "2026-12")
        self.assertEqual(labels[2], "2027-01")
        self.assertEqual(result["plan"]["months"][0]["quarter"], 1)
        self.assertEqual(result["plan"]["months"][2]["quarter"], 1)

    def test_swapping_rank_moves_the_category(self) -> None:
        intake = _load_intake()
        intake["categories"][0]["rank"] = 2
        intake["categories"][1]["rank"] = 1
        months = plan_intake(intake)["plan"]["months"]
        self.assertEqual(months[0]["items"][0]["category"], "Home")
        self.assertNotEqual(plan_intake(_load_intake()), plan_intake(intake))

    def test_tasks_on_the_category_are_kept(self) -> None:
        result = plan_intake(
            {
                "categories": [
                    {"name": "Shop", "rank": 1, "tasks": [{"title": "Order ink", "minutes": 12, "cost": 100}]}
                ]
            }
        )
        self.assertEqual(result["estimates"][0]["goal"], "")
        self.assertEqual(result["estimates"][0]["task"], "Order ink")

    def test_missing_categories_raise(self) -> None:
        with self.assertRaises(PlanError) as caught:
            plan_intake({"session": "year-2026", "answers": []})
        self.assertEqual(caught.exception.code, "intake_unavailable")


class AiSuccessTest(SeancePlanTest):
    def test_model_plan_is_returned_and_the_key_stays_out(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = "  " + SECRET + "\n"
        os.environ["ANTHROPIC_MODEL"] = "  claude-test-model  "
        self.write_key_file(OTHER_SECRET + "\n")
        intake = _load_intake()
        captured: dict = {}

        def urlopen(req, timeout=None):
            captured.setdefault("calls", []).append((req, timeout))
            if req.full_url == API_BASE + "/api/intake/year-2026":
                self.assertEqual(req.get_method(), "GET")
                self.assertIsNone(req.get_header("X-api-key"))
                return _Response(intake)
            if req.full_url == MESSAGES_URL:
                return _Response(_reply_payload(_ai_plan_text()))
            raise AssertionError(req.full_url)

        self.urlopen.side_effect = urlopen
        with self.assertLogs("core.seance_plan", level="INFO") as logs:
            status, payload = self.propose()

        self.assertEqual(status, 200)
        self.assertEqual(payload["source"], "ai")
        self.assertEqual(payload["notice"], "")
        self.assertEqual(payload["model"], "claude-test-model")
        self.assertEqual(payload["intake_id"], "year-2026")
        self.assertEqual(payload["estimates"][0]["minutes"], 120)
        self.assertEqual(payload["plan"]["totals"]["cost"], 5000)
        self.assertNotEqual(payload["estimates"], plan_intake(intake)["estimates"])

        calls = captured["calls"]
        self.assertEqual(len(calls), 2)
        ai_req, ai_timeout = calls[1]
        self.assertEqual(ai_timeout, 60)
        self.assertEqual(ai_req.get_header("X-api-key"), SECRET)
        self.assertNotIn("X-api-key", ai_req.headers)
        self.assertEqual(ai_req.unredirected_hdrs.get("X-api-key"), SECRET)
        self.assertEqual(ai_req.get_header("Anthropic-version"), ANTHROPIC_VERSION)
        sent = json.loads(ai_req.data.decode("utf-8"))
        self.assertEqual(sent["model"], "claude-test-model")
        self.assertEqual(sent["max_tokens"], 4096)
        self.assertNotIn(SECRET, ai_req.data.decode("utf-8"))
        self.assertNotIn(OTHER_SECRET, ai_req.data.decode("utf-8"))
        log_text = "\n".join(logs.output)
        self.assertIn("source ai", log_text)
        self.assert_secret_absent(payload, SECRET, FILE_SECRET, OTHER_SECRET, logs=log_text)

    def test_default_model_when_env_is_blank(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        os.environ["ANTHROPIC_MODEL"] = "   "

        def urlopen(req, timeout=None):
            if req.full_url.endswith("/api/intake/year-2026"):
                return _Response(_load_intake())
            sent = json.loads(req.data.decode("utf-8"))
            self.assertEqual(sent["model"], DEFAULT_MODEL)
            return _Response(_reply_payload(_ai_plan_text()))

        self.urlopen.side_effect = urlopen
        status, payload = self.propose()
        self.assertEqual(status, 200)
        self.assertEqual(payload["model"], DEFAULT_MODEL)
        self.assert_secret_absent(payload, SECRET)

    def test_key_file_is_used_when_env_is_empty(self) -> None:
        self.write_key_file("  " + FILE_SECRET + "\n")
        os.environ["ANTHROPIC_API_KEY"] = ""
        os.environ["ANTHROPIC_MODEL"] = "claude-from-file"

        def urlopen(req, timeout=None):
            if req.full_url.endswith("/api/intake/year-2026"):
                return _Response(_load_intake())
            self.assertEqual(req.get_header("X-api-key"), FILE_SECRET)
            return _Response(_reply_payload(_ai_plan_text()))

        self.urlopen.side_effect = urlopen
        with self.assertLogs("core.seance_plan", level="INFO") as logs:
            status, payload = self.propose()
        self.assertEqual(status, 200)
        self.assertEqual(payload["source"], "ai")
        self.assertEqual(payload["model"], "claude-from-file")
        log_text = "\n".join(logs.output)
        self.assert_secret_absent(payload, FILE_SECRET, SECRET, logs=log_text)


class AiFallbackTest(SeancePlanTest):
    def _intake_then(self, failure):
        intake = _load_intake()

        def urlopen(req, timeout=None):
            if req.full_url.endswith("/api/intake/year-2026"):
                return _Response(intake)
            if req.full_url == MESSAGES_URL:
                failure(req)
            raise AssertionError(req.full_url)

        self.urlopen.side_effect = urlopen
        return intake

    def test_http_error_uses_the_built_in_planner(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        intake = self._intake_then(
            lambda req: (_ for _ in ()).throw(
                _http_error(
                    MESSAGES_URL,
                    529,
                    json.dumps(
                        {"type": "error", "error": {"type": "api_error", "message": f"overloaded {SECRET}"}}
                    ).encode("utf-8"),
                    reason=f"denied {SECRET}",
                )
            )
        )
        builtin = plan_intake(intake)
        with self.assertLogs("core.seance_plan", level="ERROR") as logs:
            status, payload = self.propose()
        self.assertEqual(status, 200)
        self.assertEqual(payload["source"], "builtin")
        self.assertEqual(payload["model"], "builtin")
        self.assertEqual(payload["notice"], AI_FAILED_NOTICE)
        self.assertEqual(payload["estimates"], builtin["estimates"])
        self.assertEqual(payload["plan"], builtin["plan"])
        log_text = "\n".join(logs.output)
        self.assertIn("[redacted]", log_text)
        self.assertIn("using built-in planner", log_text)
        self.assert_secret_absent(payload, SECRET, logs=log_text)

    def test_network_error_uses_the_built_in_planner(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        intake = self._intake_then(lambda req: (_ for _ in ()).throw(urllib.error.URLError("no route to host")))
        with self.assertLogs("core.seance_plan", level="ERROR") as logs:
            status, payload = self.propose()
        self.assertEqual(status, 200)
        self.assertEqual(payload["notice"], AI_FAILED_NOTICE)
        self.assertEqual(payload["plan"], plan_intake(intake)["plan"])
        log_text = "\n".join(logs.output)
        self.assertIn("no route to host", log_text)
        self.assert_secret_absent(payload, SECRET, logs=log_text)

    def test_unusable_reply_uses_the_built_in_planner(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        intake = self._intake_then(lambda req: None)
        # The failure helper returns None, so urlopen would return None.
        # Replace it with a reply that is not a plan.
        def urlopen(req, timeout=None):
            if req.full_url.endswith("/api/intake/year-2026"):
                return _Response(intake)
            return _Response(_reply_payload("I think you should rest."))

        self.urlopen.side_effect = urlopen
        with self.assertLogs("core.seance_plan", level="ERROR") as logs:
            status, payload = self.propose()
        self.assertEqual(status, 200)
        self.assertEqual(payload["notice"], AI_FAILED_NOTICE)
        self.assertEqual(payload["estimates"], plan_intake(intake)["estimates"])
        self.assertIn("not a usable plan", "\n".join(logs.output))
        self.assert_secret_absent(payload, SECRET, logs="\n".join(logs.output))

    def test_exception_text_containing_the_key_is_scrubbed(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET

        def urlopen(req, timeout=None):
            if req.full_url.endswith("/api/intake/year-2026"):
                return _Response(_load_intake())
            raise RuntimeError(f"socket failed {SECRET} during handshake")

        self.urlopen.side_effect = urlopen
        with self.assertLogs("core.seance_plan", level="ERROR") as logs:
            status, payload = self.propose()
        self.assertEqual(status, 200)
        self.assertEqual(payload["source"], "builtin")
        self.assertEqual(payload["notice"], AI_FAILED_NOTICE)
        log_text = "\n".join(logs.output)
        self.assertIn("[redacted]", log_text)
        self.assertIn("socket failed", log_text)
        self.assert_secret_absent(payload, SECRET, logs=log_text)


class AiOffTest(SeancePlanTest):
    def test_wos_ai_off_plans_without_calling_anthropic(self) -> None:
        os.environ["WOS_AI"] = "Off"
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        intake = _load_intake()
        seen: list[str] = []

        def urlopen(req, timeout=None):
            seen.append(req.full_url)
            self.assertNotEqual(req.full_url, MESSAGES_URL)
            self.assertIsNone(req.get_header("X-api-key"))
            return _Response(intake)

        self.urlopen.side_effect = urlopen
        status, payload = self.propose()
        builtin = plan_intake(intake)
        self.assertEqual(status, 200)
        self.assertEqual(payload["source"], "builtin")
        self.assertEqual(payload["model"], "builtin")
        self.assertEqual(payload["notice"], AI_OFF_NOTICE)
        self.assertIn("built-in planner", payload["notice"])
        self.assertEqual(payload["estimates"], builtin["estimates"])
        self.assertEqual(payload["plan"], builtin["plan"])
        self.assertEqual(seen, [API_BASE + "/api/intake/year-2026"])
        self.assert_secret_absent(payload, SECRET)

    def test_missing_key_still_plans(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = ""
        os.environ["WOS_AI"] = ""
        intake = _load_intake()

        def urlopen(req, timeout=None):
            self.assertNotEqual(req.full_url, MESSAGES_URL)
            return _Response(intake)

        self.urlopen.side_effect = urlopen
        status, payload = self.propose()
        self.assertEqual(status, 200)
        self.assertEqual(payload["notice"], AI_OFF_NOTICE)
        self.assertEqual(payload["plan"], plan_intake(intake)["plan"])
        self.urlopen.assert_called_once()
        self.assert_secret_absent(payload, SECRET, FILE_SECRET)

    def test_blank_key_and_blank_file_still_plan(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = "  \n"
        self.write_key_file("  \n")
        self.urlopen.side_effect = lambda req, timeout=None: _Response(_load_intake())
        status, payload = self.propose()
        self.assertEqual(status, 200)
        self.assertEqual(payload["source"], "builtin")
        self.assertEqual(payload["notice"], AI_OFF_NOTICE)
        self.urlopen.assert_called_once()

    def test_key_path_that_is_a_directory_still_plans(self) -> None:
        path = self.home / "wos" / "config" / "anthropic.key"
        path.mkdir(parents=True)
        self.urlopen.side_effect = lambda req, timeout=None: _Response(_load_intake())
        status, payload = self.propose()
        self.assertEqual(status, 200)
        self.assertEqual(payload["notice"], AI_OFF_NOTICE)
        self.assertNotIn(str(path), json.dumps(payload))
        self.urlopen.assert_called_once()

    def test_two_off_calls_match(self) -> None:
        os.environ["WOS_AI"] = "off"
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        intake = _load_intake()
        self.urlopen.side_effect = lambda req, timeout=None: _Response(intake)
        first = self.propose()[1]
        second = self.propose()[1]
        self.assertEqual(first, second)
        self.assertEqual(first["plan"], plan_intake(intake)["plan"])


class SecretLeakTest(SeancePlanTest):
    def test_key_in_the_intake_is_redacted_before_it_is_sent_or_returned(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        intake = _load_intake()
        intake["categories"][0]["goals"][0]["tasks"][0]["title"] = "Long run " + SECRET
        captured: dict = {}

        def urlopen(req, timeout=None):
            if req.full_url.endswith("/api/intake/year-2026"):
                return _Response(intake)
            captured["body"] = req.data.decode("utf-8")
            self.assertEqual(req.get_header("X-api-key"), SECRET)
            self.assertNotIn(SECRET, captured["body"])
            self.assertIn("[redacted]", captured["body"])
            return _Response(_reply_payload(_ai_plan_text()))

        self.urlopen.side_effect = urlopen
        with self.assertLogs("core.seance_plan", level="INFO") as logs:
            status, payload = self.propose()
        self.assertEqual(status, 200)
        self.assertEqual(payload["source"], "ai")
        log_text = "\n".join(logs.output)
        self.assert_secret_absent(payload, SECRET, logs=log_text)
        self.assertNotIn(SECRET, captured["body"])

    def test_builtin_plan_redacts_a_task_title_that_is_the_key(self) -> None:
        os.environ["WOS_AI"] = "off"
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        intake = _load_intake()
        intake["categories"][1]["goals"][0]["tasks"][0]["title"] = SECRET
        self.urlopen.side_effect = lambda req, timeout=None: _Response(intake)
        with self.assertLogs("core.seance_plan", level="INFO") as logs:
            status, payload = self.propose()
        self.assertEqual(status, 200)
        titles = [row["task"] for row in payload["estimates"]]
        self.assertIn("[redacted]", titles)
        self.assertNotIn(SECRET, titles)
        log_text = "\n".join(logs.output)
        self.assert_secret_absent(payload, SECRET, logs=log_text)

    def test_intake_id_equal_to_the_key_is_not_fetched(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        status, payload = self.propose(SECRET)
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "bad_request")
        self.assertEqual(payload["message"], "invalid intake id")
        self.urlopen.assert_not_called()
        self.assert_secret_absent(payload, SECRET)


class MissingIntakeTest(SeancePlanTest):
    def test_connection_error_is_a_clear_502(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET

        def urlopen(req, timeout=None):
            self.assertNotEqual(req.full_url, MESSAGES_URL)
            raise urllib.error.URLError("connection refused")

        self.urlopen.side_effect = urlopen
        with self.assertLogs("core.seance_plan", level="ERROR") as logs:
            status, payload = self.propose()
        self.assertEqual(status, 502)
        self.assertEqual(payload["error"], "intake_unavailable")
        self.assertEqual(payload["status"], 502)
        self.assertIn("GET /api/intake/year-2026", payload["message"])
        self.assertIn("may not be available yet", payload["message"])
        self.assertIn("connection refused", payload["message"])
        self.urlopen.assert_called_once()
        self.assert_secret_absent(payload, SECRET, logs="\n".join(logs.output))

    def test_http_404_is_a_clear_502(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET

        def urlopen(req, timeout=None):
            raise _http_error(
                req.full_url,
                404,
                b'{"error":"not_found","message":"missing"}',
            )

        self.urlopen.side_effect = urlopen
        status, payload = self.propose()
        self.assertEqual(status, 502)
        self.assertEqual(payload["error"], "intake_unavailable")
        self.assertIn("was not found", payload["message"])
        self.assertIn("year-2026", payload["message"])
        self.urlopen.assert_called_once()
        self.assert_secret_absent(payload, SECRET)

    def test_html_error_page_is_not_a_crash(self) -> None:
        def urlopen(req, timeout=None):
            return _Response("<html>not the intake</html>")

        self.urlopen.side_effect = urlopen
        status, payload = self.propose()
        self.assertEqual(status, 502)
        self.assertEqual(payload["error"], "intake_unavailable")
        self.assertIn("not JSON", payload["message"])

    def test_session_shaped_intake_is_a_clear_error(self) -> None:
        def urlopen(req, timeout=None):
            return _Response(
                {
                    "session": "year-2026",
                    "answers": [],
                    "progress": {"answered": 0, "finished": False},
                }
            )

        self.urlopen.side_effect = urlopen
        status, payload = self.propose()
        self.assertEqual(status, 502)
        self.assertEqual(payload["error"], "intake_unavailable")
        self.assertIn("categories", payload["message"])
        self.assertNotIn("Traceback", payload["message"])


class AcceptTest(SeancePlanTest):
    def test_accept_posts_the_reviewed_plan(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        reviewed = plan_intake(_load_intake())
        captured: dict = {}

        def urlopen(req, timeout=None):
            captured["req"] = req
            captured["timeout"] = timeout
            self.assertEqual(req.full_url, API_BASE + GENERATE_PATH)
            self.assertEqual(req.get_method(), "POST")
            self.assertIsNone(req.get_header("X-api-key"))
            self.assertNotIn("X-api-key", req.unredirected_hdrs)
            return _Response({"id": "plan-year-2026", "intake_id": "year-2026", "status": "generated"})

        self.urlopen.side_effect = urlopen
        status, payload = self.call(
            API_PREFIX + "/accept",
            {
                "intake_id": "year-2026",
                "model": "builtin",
                "estimates": reviewed["estimates"],
                "plan": reviewed["plan"],
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "accepted")
        self.assertEqual(payload["upstream"], "POST /api/plan/generate")
        self.assertEqual(payload["generate"]["id"], "plan-year-2026")
        self.assertEqual(payload["generate"]["status"], "generated")
        sent = json.loads(captured["req"].data.decode("utf-8"))
        self.assertEqual(sent["intake_id"], "year-2026")
        self.assertEqual(sent["source"], "seance")
        self.assertEqual(sent["model"], "builtin")
        self.assertEqual(sent["estimates"], reviewed["estimates"])
        self.assertEqual(sent["plan"], reviewed["plan"])
        self.assertEqual(captured["timeout"], 10)
        self.assertNotIn(SECRET, captured["req"].data.decode("utf-8"))
        self.assert_secret_absent(payload, SECRET)

    def test_missing_generate_route_is_a_clear_502(self) -> None:
        def urlopen(req, timeout=None):
            raise urllib.error.URLError("connection refused")

        self.urlopen.side_effect = urlopen
        status, payload = self.call(
            API_PREFIX + "/accept",
            {"intake_id": "year-2026", "estimates": [], "plan": {"months": []}},
        )
        self.assertEqual(status, 502)
        self.assertEqual(payload["error"], "plan_unavailable")
        self.assertIn("POST /api/plan/generate", payload["message"])
        self.assertIn("may not be available yet", payload["message"])

    def test_generate_404_is_a_clear_502(self) -> None:
        def urlopen(req, timeout=None):
            raise _http_error(req.full_url, 404, b"not found")

        self.urlopen.side_effect = urlopen
        status, payload = self.call(
            API_PREFIX + "/accept",
            {"intake_id": "year-2026", "estimates": [], "plan": {}},
        )
        self.assertEqual(status, 502)
        self.assertEqual(payload["error"], "plan_unavailable")
        self.assertIn("not available yet", payload["message"])

    def test_accept_rejects_a_missing_plan(self) -> None:
        status, payload = self.call(API_PREFIX + "/accept", {"intake_id": "year-2026", "estimates": []})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "bad_request")
        self.urlopen.assert_not_called()


class BadRequestTest(SeancePlanTest):
    def test_missing_and_invalid_ids(self) -> None:
        status, payload = self.call(API_PREFIX, {})
        self.assertEqual(status, 400)
        self.assertIn("intake_id", payload["message"])

        status, payload = self.call(API_PREFIX, {"intake_id": "has space"})
        self.assertEqual(status, 400)
        self.assertIn("intake_id", payload["message"])

        status, payload = self.call(API_PREFIX, ["nope"])
        self.assertEqual(status, 400)
        self.assertIn("object", payload["message"])

        status, payload = self.call(API_PREFIX, raw=b"{")
        self.assertEqual(status, 400)
        self.assertIn("JSON", payload["message"])
        self.urlopen.assert_not_called()


class ClientContractTest(unittest.TestCase):
    def test_overlay_is_black_and_white_with_both_profiles(self) -> None:
        html = (UI / "index.html").read_text(encoding="utf-8")
        css = (UI / "seance.css").read_text(encoding="utf-8")
        js = (UI / "seance.js").read_text(encoding="utf-8")
        self.assertIn('data-profile', html)
        self.assertIn("wos.profile", html)
        self.assertIn("seance.js", html)
        self.assertIn('data-profile="phone"', css)
        self.assertIn('data-profile="eink"', css)
        self.assertIn("[AGENT]", css)
        colors = set(re.findall(r"(?<![\w-])#[0-9a-fA-F]{3,8}\b", css))
        self.assertTrue(colors <= {"#000", "#fff", "#000000", "#ffffff"})
        self.assertNotIn("rgb(", css.lower())
        for line in css.splitlines():
            lowered = line.lower()
            if "animation" in lowered or "transition" in lowered:
                self.assertIn("none", lowered)
        self.assertIn("/api/seance/plan", js)
        self.assertIn("/api/seance/plan/accept", js)
        self.assertIn("POST /api/plan/generate", js)
        self.assertIn("GET /api/intake/{id}", js)
        self.assertIn("notice", js)
        self.assertIn("wos.profile", js)
        self.assertNotIn("ANTHROPIC", js)
        self.assertNotIn("@keyframes", css)


if __name__ == "__main__":
    unittest.main()
