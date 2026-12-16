"""Every plugin route is registered once."""

from __future__ import annotations

import re
import unittest

from core.devserver import build_router

_PARAM = re.compile(r"\{[^/]+\}")


class PluginRouteTest(unittest.TestCase):
    def test_each_method_and_path_is_registered_once(self) -> None:
        router = build_router()
        seen: set[tuple[str, str]] = set()
        for method, pattern, _compiled, _handler in router.routes:
            normalized = _PARAM.sub("{}", pattern)
            key = (method, normalized)
            self.assertNotIn(key, seen, f"duplicate route {method} {pattern}")
            seen.add(key)
        paths = {pattern for _method, pattern, _compiled, _handler in router.routes}
        self.assertIn("/api/grimoire/inbox", paths)
        self.assertEqual(sum(1 for pattern in paths if pattern == "/api/grimoire/inbox"), 1)
        self.assertEqual(
            sum(1 for method, pattern, _compiled, _handler in router.routes if method == "POST" and pattern == "/api/grimoire/inbox"),
            1,
        )
        self.assertNotIn("/api/seance/actions/{id}/undo", paths)
        self.assertIn("/api/llm_actions", paths)
        self.assertIn("/api/llm_actions/{id}/undo", paths)
        self.assertIn("/api/tasks/{task_id}/steps", paths)
        self.assertIn("/api/tasks/{task_id}/steps/{step_id}", paths)
        self.assertIn("/api/tasks/{task_id}/steps/{step_id}/reject", paths)
        self.assertIn("/api/budget/{id}", paths)
        self.assertIn("/api/grimoire/inbox/suggestions/apply", paths)


if __name__ == "__main__":
    unittest.main()
