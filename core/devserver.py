"""One local server for the WizardOS dev UI and the registered APIs.

Python 3.12 standard library only (``http.server``). From the
repository root::

    python3 -m core.devserver --port 8733 --static DIR --data DIR

``--data`` is the dev database directory (``WOS_DATA_DIR`` or
``~/.wos-dev`` when omitted). The process serves that directory's
static files and every route registered by:

* plan export (``GET /api/plan/{id}.json|.tsv|.ics``, one registrar).
  ``id`` is the id ``POST /api/plan/generate`` returns (``plan-<intake>``)
  and the file is that intake's stored plan items. A store plan id still
  exports from ``request.config.store`` when the dev plan is absent.
* ledger
* habit log
* intake (``GET`` and ``PUT /api/intake/{id}``)
* plan generate, items, and item patch
* schedule day, free day, and week
* provenance, step rejection, and budget
* grimoire inbox

A literal path wins over a ``{param}`` path, so ``GET /api/plan/items``
is the date-range view and not the plan-export file route.

No model is called. ``WOS_AI=off`` changes nothing here.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from core.tasks import Store

MAX_BODY = 2_000_000
_TEXT = "text/plain; charset=utf-8"
_JSON = "application/json; charset=utf-8"

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json",
    ".svg": "image/svg+xml",
    ".txt": "text/plain; charset=utf-8",
    ".ics": "text/calendar; charset=utf-8",
    ".tsv": "text/tab-separated-values; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


class HTTPError(Exception):
    def __init__(self, status: int, message: bytes, headers: dict[str, str] | None = None) -> None:
        super().__init__(status)
        self.status = status
        self.message = message
        self.headers = dict(headers or {})


class Request:
    def __init__(self, method, path, query, headers, body, params, config) -> None:
        self.method = method
        self.path = path
        self.query = query
        self.headers = headers
        self.body = body
        self.params = params
        self.config = config

    def json(self) -> Any:
        if not self.body:
            raise ValueError("Expected a JSON body")
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Invalid JSON") from exc


class Router:
    """``add`` / ``lookup``. More literal segments win over ``{param}``."""

    _METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}
    _PARAM = re.compile(r"^\{([A-Za-z_][A-Za-z0-9_]*)\}$")

    def __init__(self) -> None:
        self.routes: list[tuple[str, str, tuple, Any]] = []
        self._keys: set[tuple[str, str]] = set()

    def add(self, method: str, pattern: str, handler: Any) -> Any:
        method = method.upper()
        if method not in self._METHODS:
            raise ValueError(f"unsupported method {method}")
        if not isinstance(pattern, str) or not (
            pattern.startswith("/api/") or pattern == "/api"
        ):
            raise ValueError(f"API patterns must be under /api/: {pattern!r}")
        if len(pattern) > 1:
            pattern = pattern.rstrip("/")
        key = (method, pattern)
        if key in self._keys:
            raise ValueError(f"route already registered: {method} {pattern}")
        compiled = []
        for piece in pattern.split("/"):
            if not piece:
                continue
            match = self._PARAM.fullmatch(piece)
            if match:
                compiled.append(("param", match.group(1)))
            elif "{" in piece or "}" in piece:
                raise ValueError(f"bad pattern: {pattern}")
            else:
                compiled.append(("lit", piece))
        self._keys.add(key)
        self.routes.append((method, pattern, tuple(compiled), handler))
        return handler

    def lookup(self, method: str, parts: list[str]) -> tuple[Any, dict[str, str]]:
        method = method.upper()
        found = self._match(method, parts)
        if found is None and method == "HEAD":
            found = self._match("GET", parts)
        if found is not None:
            return found
        allow = sorted(
            {
                route_method
                for route_method, _pattern, compiled, _handler in self.routes
                if _fits(compiled, parts)
            }
        )
        if allow:
            raise HTTPError(405, b"method not allowed\n", {"Allow": ", ".join(allow)})
        raise HTTPError(404, b"not found\n")

    def _match(self, method: str, parts: list[str]):
        best = None
        best_literals = -1
        for route_method, _pattern, compiled, handler in self.routes:
            if route_method != method or len(compiled) != len(parts):
                continue
            params: dict[str, str] = {}
            literals = 0
            matched = True
            for got, (kind, value) in zip(parts, compiled):
                if kind == "param":
                    params[value] = got
                elif got != value:
                    matched = False
                    break
                else:
                    literals += 1
            if matched and literals > best_literals:
                best = (handler, params)
                best_literals = literals
        return best


def _fits(compiled, parts) -> bool:
    if len(compiled) != len(parts):
        return False
    for got, (kind, value) in zip(parts, compiled):
        if kind == "lit" and got != value:
            return False
    return True


class Config:
    def __init__(self, data_dir: Path, static_dir: Path, store: Store) -> None:
        self.data_dir = data_dir
        self.static_dir = static_dir
        self.store = store


def register_services(router: Router) -> None:
    """Register every dev API. Plan items are registered before plan export."""

    from core.budget_api import register as register_budget
    from core.grimoire_inbox import register as register_inbox
    from core.habit_log import register as register_habit
    from core.intake_api import register as register_intake
    from core.ledger import register as register_ledger
    from core.plan_api import register as register_plan
    from core.plan_export import register as register_export
    from core.provenance import register as register_provenance
    from core.schedule_api import register as register_schedule

    register_intake(router)
    register_plan(router)
    register_schedule(router)
    register_provenance(router)
    register_budget(router)
    register_inbox(router)
    register_ledger(router)
    register_habit(router)
    register_export(router)
    from core.scroll_suggest import register as register_suggest
    from core.seance import register as register_seance
    from core.seance_agent import register as register_agent
    from core.seance_plan import register as register_year

    register_agent(router)
    register_suggest(router)
    register_year(router)
    register_seance(router)


def build_router() -> Router:
    router = Router()
    register_services(router)
    return router


def encode_result(result: Any) -> tuple[int, str, bytes, dict[str, str]]:
    """Normalize a handler result the way the plan-export tests do."""

    if isinstance(result, tuple) and len(result) == 2 and type(result[0]) is int:
        status, payload = result
        headers: dict[str, str] = {}
        content_type = None
    elif hasattr(result, "status") and hasattr(result, "payload"):
        status = int(result.status)
        payload = result.payload
        headers = dict(getattr(result, "headers", None) or {})
        content_type = getattr(result, "content_type", None)
    else:
        status, payload, headers, content_type = 200, result, {}, None
    if payload is None:
        body = b""
        content_type = content_type or "application/octet-stream"
    elif isinstance(payload, (dict, list)):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        content_type = content_type or _JSON
    elif isinstance(payload, str):
        body = payload.encode("utf-8")
        content_type = content_type or _TEXT
    elif isinstance(payload, bytes):
        body = payload
        content_type = content_type or "application/octet-stream"
    else:
        body = json.dumps({"error": "internal", "message": "bad handler result"}).encode("utf-8") + b"\n"
        status = 500
        content_type = _JSON
    return status, content_type or "application/octet-stream", body, headers


def build_server(host: str, port: int, static_dir: Path, data_dir: Path) -> ThreadingHTTPServer:
    static_dir = static_dir.expanduser().resolve()
    data_dir = data_dir.expanduser().resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    # The accept thread and the handler thread share this connection.
    # request_lock serializes every use of it.
    config = Config(
        data_dir,
        static_dir,
        Store.open(data_dir / "plan.sqlite", check_same_thread=False),
    )
    router = build_router()
    handler = _handler_class(router, config)
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.config = config  # type: ignore[attr-defined]
    httpd.request_lock = threading.Lock()  # type: ignore[attr-defined]
    return httpd


def _handler_class(router: Router, config: Config):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_POST(self) -> None:
            self._dispatch("POST")

        def do_PUT(self) -> None:
            self._dispatch("PUT")

        def do_PATCH(self) -> None:
            self._dispatch("PATCH")

        def do_DELETE(self) -> None:
            self._dispatch("DELETE")

        def do_HEAD(self) -> None:
            self._dispatch("HEAD")

        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

        def _dispatch(self, method: str) -> None:
            with self.server.request_lock:  # type: ignore[attr-defined]
                self._dispatch_locked(method)

        def _dispatch_locked(self, method: str) -> None:
            parsed = urlsplit(self.path)
            parts = _parts(parsed.path)
            if parts and parts[0] == "api":
                self._api(method, parsed, parts)
                return
            if method not in {"GET", "HEAD"}:
                self._send(405, b"method not allowed\n", _TEXT, {"Allow": "GET, HEAD"})
                return
            self._static(method, parts)

        def _api(self, method: str, parsed, parts: list[str]) -> None:
            length = _content_length(self.headers.get("Content-Length"))
            if length is None:
                self._send(400, b"bad content-length\n", _TEXT, {})
                return
            if length > MAX_BODY:
                self._send(413, b"payload too large\n", _TEXT, {})
                return
            body = self.rfile.read(length) if length else b""
            try:
                handler, params = router.lookup(method, parts)
            except HTTPError as exc:
                self._send(exc.status, exc.message, _TEXT, exc.headers, method)
                return
            request = Request(
                method,
                parsed.path,
                parse_qs(parsed.query, keep_blank_values=True),
                {key: value for key, value in self.headers.items()},
                body,
                params,
                config,
            )
            try:
                result = handler(request)
            except Exception as exc:
                message = f"internal error: {exc}\n".encode("utf-8")
                self._send(500, message, _TEXT, {}, method)
                return
            status, content_type, payload, headers = encode_result(result)
            self._send(status, payload, content_type, headers, method)

        def _static(self, method: str, parts: list[str]) -> None:
            root = config.static_dir
            if not root.is_dir():
                self._send(404, b"not found\n", _TEXT, {}, method)
                return
            relative = Path(*parts) if parts else Path("index.html")
            target = _inside(root, relative)
            if target is None:
                self._send(404, b"not found\n", _TEXT, {}, method)
                return
            if target.is_dir():
                target = _inside(root, relative / "index.html")
                if target is None or not target.is_file():
                    self._send(404, b"not found\n", _TEXT, {}, method)
                    return
            if not target.is_file():
                self._send(404, b"not found\n", _TEXT, {}, method)
                return
            content_type = _CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
            payload = target.read_bytes()
            self._send(200, payload, content_type, {}, method)

        def _send(
            self,
            status: int,
            payload: bytes,
            content_type: str,
            headers: dict[str, str],
            method: str = "GET",
        ) -> None:
            if method == "HEAD":
                payload = b""
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            for key, value in headers.items():
                if key.lower() in {"content-type", "content-length"}:
                    continue
                self.send_header(key, value)
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(payload)

    return Handler


def _parts(path: str) -> list[str]:
    if "\\" in path or "\x00" in path:
        return []
    parts: list[str] = []
    for raw in path.split("/"):
        if not raw or raw == ".":
            continue
        decoded = unquote(raw)
        if decoded in ("", "."):
            continue
        if decoded == ".." or "/" in decoded or "\\" in decoded or "\x00" in decoded:
            return []
        parts.append(decoded)
    return parts


def _inside(root: Path, relative: Path) -> Path | None:
    try:
        target = (root / relative).resolve()
        target.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return target


def _content_length(raw: str | None) -> int | None:
    if raw is None or raw == "":
        return 0
    if not raw.isdigit():
        return None
    return int(raw)


def main(argv: list[str] | None = None) -> int:
    from core.devdb import default_data_dir

    parser = argparse.ArgumentParser(prog="python3 -m core.devserver")
    parser.add_argument("--port", type=int, default=8733)
    parser.add_argument("--static", type=Path, required=True)
    parser.add_argument("--data", type=Path, default=None)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.port < 0 or args.port > 65535:
        print("devserver: port must be 0..65535", file=sys.stderr)
        return 2
    data_dir = args.data if args.data is not None else default_data_dir()
    try:
        httpd = build_server(args.host, args.port, args.static, data_dir)
    except OSError as exc:
        print(f"devserver: {exc}", file=sys.stderr)
        return 1
    host, port = httpd.server_address[:2]
    print(
        f"WizardOS dev server http://{host}:{port}/ data={data_dir} static={args.static}",
        flush=True,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
