"""HTTP tests for the WizardOS server. Run with python -m unittest."""

import http.client
import io
import json
import stat
import sys
import threading
import time
import unittest
from pathlib import Path

from wizardos.core.server import (
    HTTPError,
    Router,
    ServerConfig,
    default_static_dirs,
    main,
    serve,
)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self._tmp_dir())
        self.shell = self.tmp / "shell"
        self.apps = self.tmp / "apps"
        self.data = self.tmp / "data"
        (self.shell / "css").mkdir(parents=True)
        (self.shell / "index.html").write_text("<h1>shell</h1>\n", encoding="utf-8")
        (self.shell / "css" / "base.css").write_text("body{margin:0}\n", encoding="utf-8")
        (self.shell / "empty").mkdir()
        ui = self.apps / "pensieve" / "ui"
        ui.mkdir(parents=True)
        (ui / "intake.html").write_text("<h1>intake</h1>\n", encoding="utf-8")
        (self.apps / "pensieve" / "secret.txt").write_text("app-secret\n", encoding="utf-8")
        (self.tmp / "secret.txt").write_text("root-secret\n", encoding="utf-8")
        outside = self.tmp / "outside.txt"
        outside.write_text("outside-secret\n", encoding="utf-8")
        (self.shell / "leak.txt").symlink_to(outside)
        linked = self.shell / "linked"
        linked.mkdir()
        (linked / "index.html").symlink_to(self.tmp / "secret.txt")
        escaped_ui = self.tmp / "escaped-ui"
        escaped_ui.mkdir()
        (escaped_ui / "index.html").write_text("escaped-ui\n", encoding="utf-8")
        (self.apps / "evil").mkdir()
        (self.apps / "evil" / "ui").symlink_to(escaped_ui)

        self.httpd = serve(self._config())
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]
        self._wait_ready()

    def tearDown(self):
        httpd = getattr(self, "httpd", None)
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        thread = getattr(self, "thread", None)
        if thread is not None:
            thread.join(timeout=5)
        path = getattr(self, "_tmpdir", None)
        if path is not None:
            path.cleanup()

    def _tmp_dir(self):
        import tempfile

        self._tmpdir = tempfile.TemporaryDirectory()
        return self._tmpdir.name

    def _config(self, **kwargs):
        values = {
            "host": "127.0.0.1",
            "port": 0,
            "data_dir": self.data,
            "shell_dir": self.shell,
            "apps_dir": self.apps,
        }
        values.update(kwargs)
        return ServerConfig(**values)

    def _wait_ready(self):
        import time

        deadline = time.time() + 5
        last = None
        while time.time() < deadline:
            try:
                status, _headers, _body = self.request("GET", "/api/health")
            except OSError as exc:
                last = exc
            else:
                if status == 200:
                    return
            time.sleep(0.02)
        self.fail(f"server did not accept connections: {last}")

    def request(self, method, path, body=None, headers=None):
        return _request(self.port, method, path, body, headers)

    def test_binds_localhost_and_creates_private_data_dir(self):
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")
        self.assertTrue(self.data.is_dir())
        self.assertEqual(stat.S_IMODE(self.data.stat().st_mode), 0o700)

    def test_shell_and_app_ui_static_files(self):
        status, headers, body = self.request("GET", "/shell/")
        self.assertEqual(status, 200)
        self.assertIn(b"<h1>shell</h1>", body)
        self.assertIn("text/html", _header(headers, "Content-Type"))

        status, headers, body = self.request("GET", "/shell/css/base.css")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"body{margin:0}\n")
        self.assertIn("text/css", _header(headers, "Content-Type"))

        status, headers, _body = self.request("GET", "/shell")
        self.assertEqual(status, 302)
        self.assertEqual(_header(headers, "Location"), "/shell/")

        status, _headers, body = self.request("GET", "/apps/pensieve/ui/intake.html")
        self.assertEqual(status, 200)
        self.assertIn(b"<h1>intake</h1>", body)

        status, headers, _body = self.request("GET", "/apps/pensieve/ui")
        self.assertEqual(status, 302)
        self.assertEqual(_header(headers, "Location"), "/apps/pensieve/ui/")

        status, headers, body = self.request("HEAD", "/shell/index.html")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")
        self.assertGreater(int(_header(headers, "Content-Length")), 0)

    def test_health_status_and_app_list(self):
        status, headers, body = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertIn("application/json", _header(headers, "Content-Type"))
        self.assertEqual(json.loads(body), {"ok": True, "service": "wizardos"})
        self.assertEqual(_header(headers, "Cache-Control"), "no-store")

        status, _headers, body = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        status_doc = json.loads(body)
        self.assertTrue(status_doc["ok"])
        self.assertEqual(status_doc["host"], "127.0.0.1")
        self.assertEqual(status_doc["port"], self.port)
        self.assertEqual(status_doc["data_dir"], str(self.data))
        self.assertEqual(status_doc["apps"], ["pensieve"])

        status, _headers, body = self.request("GET", "/api/apps")
        self.assertEqual(status, 200)
        self.assertEqual(
            json.loads(body),
            {"apps": [{"name": "pensieve", "ui": "/apps/pensieve/ui/"}]},
        )

    def test_json_errors_for_missing_and_wrong_method(self):
        status, headers, body = self.request("GET", "/api/missing")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"], "not_found")
        self.assertIn("application/json", _header(headers, "Content-Type"))

        status, _headers, body = self.request("GET", "/no-such-page")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"], "not_found")

        status, _headers, body = self.request("GET", "/shell/empty/")
        self.assertEqual(status, 404)
        self.assertNotIn(b"base.css", body)

        status, headers, body = self.request("POST", "/api/health")
        self.assertEqual(status, 405)
        self.assertEqual(json.loads(body)["error"], "method_not_allowed")
        self.assertIn("GET", _header(headers, "Allow"))

        status, headers, _body = self.request("POST", "/shell/index.html")
        self.assertEqual(status, 405)
        self.assertIn("GET", _header(headers, "Allow"))

        status, _headers, body = self.request("GET", "/apps/pensieve/secret.txt")
        self.assertEqual(status, 404)
        self.assertNotIn(b"app-secret", body)

    def test_path_traversal_is_rejected(self):
        secret_paths = [
            "/shell/../secret.txt",
            "/shell/%2e%2e/secret.txt",
            "/shell/%2e%2e%2fsecret.txt",
            "/shell/css/../../secret.txt",
            "/apps/../secret.txt/ui/x",
            "/apps/pensieve/ui/../../secret.txt",
            "/apps/pensieve/ui/%2e%2e/%2e%2e/secret.txt",
            "/shell/css%2fbase.css",
            "/shell/leak.txt",
            "/shell/linked/",
            "/apps/evil/ui/",
            "/apps/evil/ui/index.html",
        ]
        for path in secret_paths:
            status, _headers, body = self.request("GET", path)
            self.assertIn(status, (403, 404), path)
            self.assertNotIn(b"root-secret", body, path)
            self.assertNotIn(b"outside-secret", body, path)
            self.assertNotIn(b"escaped-ui", body, path)
            self.assertNotIn(b"app-secret", body, path)

    def test_modules_can_register_routes(self):
        @self.httpd.application.router.route("POST", "/api/echo/{name}")
        def echo(request):
            return 201, {"name": request.params["name"], "got": request.json()}

        @self.httpd.application.router.route("GET", "/api/boom")
        def boom(_request):
            raise RuntimeError("secret-bug-detail")

        @self.httpd.application.router.route("GET", "/api/clash")
        def clash(_request):
            raise HTTPError(409, "conflict", "stale base_version")

        @self.httpd.application.router.route("GET", "/api/search")
        def search(request):
            return {"q": request.query.get("q", [""])[0]}

        status, _headers, body = self.request(
            "POST",
            "/api/echo/ada",
            body=json.dumps({"hi": 1}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body), {"name": "ada", "got": {"hi": 1}})

        status, _headers, body = self.request("POST", "/api/echo/ada", body=b"{")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"], "bad_request")

        status, _headers, body = self.request("GET", "/api/boom")
        self.assertEqual(status, 500)
        self.assertEqual(json.loads(body)["error"], "internal_error")
        self.assertNotIn(b"secret-bug-detail", body)

        status, _headers, body = self.request("GET", "/api/clash")
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["error"], "conflict")

        status, _headers, body = self.request("GET", "/api/search?q=blood")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["q"], "blood")

    def test_requests_are_logged_to_stderr(self):
        saved = sys.stderr
        buf = io.StringIO()
        sys.stderr = buf
        try:
            status, _headers, _body = self.request("GET", "/api/health")
            deadline = time.time() + 2
            while "/api/health" not in buf.getvalue() and time.time() < deadline:
                time.sleep(0.02)
        finally:
            sys.stderr = saved
        self.assertEqual(status, 200)
        logged = buf.getvalue()
        self.assertIn("GET", logged)
        self.assertIn("/api/health", logged)
        self.assertIn("200", logged)


class ConfigTests(unittest.TestCase):
    def test_defaults_and_overrides(self):
        cfg = ServerConfig.from_env({})
        shell, apps = default_static_dirs()
        package = Path(default_static_dirs.__code__.co_filename).resolve().parents[1]
        self.assertEqual(cfg.host, "127.0.0.1")
        self.assertEqual(cfg.port, 8733)
        self.assertEqual(cfg.data_dir, Path.home() / "wos" / "data")
        self.assertEqual(shell, package / "shell")
        self.assertEqual(apps, package / "apps")
        self.assertEqual(cfg.shell_dir, shell)
        self.assertEqual(cfg.apps_dir, apps)

        cfg = ServerConfig.from_env(
            {
                "WOS_PORT": "9001",
                "WOS_DATA": "~/wos-test-data",
                "WOS_ROOT": "/tmp/wos-root",
                "WOS_SHELL": "/tmp/wos-shell",
                "WOS_PLUGINS": "wizardos.core.grimoire, example.extra",
            }
        )
        self.assertEqual(cfg.port, 9001)
        self.assertEqual(cfg.data_dir, Path.home() / "wos-test-data")
        self.assertEqual(cfg.shell_dir, Path("/tmp/wos-shell"))
        self.assertEqual(cfg.apps_dir, Path("/tmp/wos-root/apps"))
        self.assertIn("example.extra", cfg.plugins)
        self.assertIn("wizardos.core.grimoire", cfg.plugins)

    def test_bad_port_and_host(self):
        with self.assertRaises(ValueError):
            ServerConfig.from_env({"WOS_PORT": "nope"})
        with self.assertRaises(ValueError):
            ServerConfig.from_env({"WOS_PORT": "70000"})
        self.assertEqual(main({"WOS_PORT": "nope"}), 2)
        cfg = ServerConfig("0.0.0.0", 0, Path("/tmp"), Path("/tmp"), Path("/tmp"))
        with self.assertRaises(ValueError):
            serve(cfg)

    def test_router_rejects_non_api_patterns(self):
        router = Router()
        with self.assertRaises(ValueError):
            router.add("GET", "/shell/index.html", lambda _request: {})
        with self.assertRaises(ValueError):
            router.add("GET", "/api/health", lambda _request: {})
            router.add("GET", "/api/health", lambda _request: {})


class PluginTests(unittest.TestCase):
    def test_plugin_register_hook(self):
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        plug = root / "plugsrc"
        plug.mkdir()
        (plug / "demo_plugin.py").write_text(
            "def register(router):\n"
            "    router.add('GET', '/api/plugin', lambda request: {'plugin': True})\n",
            encoding="utf-8",
        )
        sys.path.insert(0, str(plug))
        self.addCleanup(sys.path.remove, str(plug))
        cfg = ServerConfig(
            "127.0.0.1",
            0,
            root / "data",
            root / "shell",
            root / "apps",
            plugins=("demo_plugin", "wizardos.core.missing_plugin"),
        )
        httpd = serve(cfg)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        port = httpd.server_address[1]
        status, _headers, body = _request(port, "GET", "/api/plugin")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"plugin": True})
        self.assertTrue((root / "data").is_dir())


class RouterPatternTests(unittest.TestCase):
    """``{name}`` stays one segment. ``{path*}`` takes the rest. First match wins."""

    def test_single_segment_routes_do_not_swallow_extra_pieces(self):
        router = Router()
        router.add("GET", "/api/grimoire/search", lambda request: {"kind": "search"})
        router.add("GET", "/api/grimoire/{id}", lambda request: {"kind": "id", "id": request.params["id"]})
        router.add("GET", "/api/echo/{name}", lambda request: {"name": request.params["name"]})
        router.add("POST", "/api/chapters/move", lambda request: {"kind": "move"})
        router.add("GET", "/api/chapters", lambda request: {"kind": "tree"})
        router.add("GET", "/api/chapters/{path*}", lambda request: {"path": request.params["path"]})
        router.add("PUT", "/api/chapters/{path*}", lambda request: {"wrote": request.params["path"]})

        handler, params = router.lookup("GET", ["api", "grimoire", "search"])
        self.assertEqual(handler(_request_for(params))["kind"], "search")

        handler, params = router.lookup("GET", ["api", "grimoire", "spell-1"])
        self.assertEqual(params, {"id": "spell-1"})
        self.assertEqual(handler(_request_for(params))["kind"], "id")

        with self.assertRaises(HTTPError) as missing:
            router.lookup("GET", ["api", "grimoire", "spell-1", "extra"])
        self.assertEqual(missing.exception.status, 404)

        handler, params = router.lookup("GET", ["api", "echo", "ada"])
        self.assertEqual(params, {"name": "ada"})
        with self.assertRaises(HTTPError) as extra:
            router.lookup("GET", ["api", "echo", "ada", "more"])
        self.assertEqual(extra.exception.status, 404)

        handler, params = router.lookup("GET", ["api", "chapters"])
        self.assertEqual(handler(_request_for(params))["kind"], "tree")
        handler, params = router.lookup("GET", ["api", "chapters", "inbox", "sub", "note.md"])
        self.assertEqual(params["path"], "inbox/sub/note.md")
        handler, params = router.lookup("PUT", ["api", "chapters", "lore", "fire.md"])
        self.assertEqual(params["path"], "lore/fire.md")
        handler, params = router.lookup("POST", ["api", "chapters", "move"])
        self.assertEqual(handler(_request_for(params))["kind"], "move")

        with self.assertRaises(HTTPError) as wrong:
            router.lookup("POST", ["api", "chapters", "inbox", "note.md"])
        self.assertEqual(wrong.exception.status, 405)
        self.assertIn("GET", wrong.exception.headers["Allow"])
        self.assertIn("PUT", wrong.exception.headers["Allow"])

    def test_rest_capture_must_be_the_last_piece(self):
        router = Router()
        with self.assertRaises(ValueError):
            router.add("GET", "/api/{path*}/file.md", lambda request: {})
        with self.assertRaises(ValueError):
            router.add("GET", "/api/chapters/{*}", lambda request: {})
        with self.assertRaises(ValueError):
            router.add("GET", "/api/chapters/{path**}", lambda request: {})


class _Params:
    def __init__(self, params):
        self.params = params


def _request_for(params):
    return _Params(params)


def _header(headers, name):
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return ""


def _request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, dict(resp.getheaders()), resp.read()
    finally:
        conn.close()


if __name__ == "__main__":
    unittest.main()
