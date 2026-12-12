"""Local WizardOS HTTP server.

Binds to 127.0.0.1 only. Static pages are the source tree, not instance data:

* ``/shell/...`` → ``wizardos/shell`` (or ``<repo>/shell`` if that tree exists
  and the package one does not)
* ``/apps/<name>/ui/...`` → ``wizardos/apps/<name>/ui``

``WOS_ROOT`` selects the directory that contains ``shell`` and ``apps``.
``WOS_SHELL`` and ``WOS_APPS`` override each tree. Instance data is
``WOS_DATA`` (default ``~/wos/data``), created on startup. The listen port is
``WOS_PORT`` (default 8733). ``WOS_MAX_BODY`` is the largest request body the
server will read (default 50 MiB, the same default as the inbox). The host
URL is :attr:`ServerConfig.host_url` (``http://127.0.0.1:<port>``).

Other cores plug in by defining ``register(router)`` in
``wizardos.core.grimoire``, ``wizardos.core.inbox``,
``wizardos.core.chapters``, ``wizardos.core.seance``, or
``wizardos.core.horlogium``. Extra modules can
be named in ``WOS_PLUGINS`` (comma-separated). A handler receives a
:class:`Request` and returns a dict, a ``(status, payload)`` pair, or a
:class:`Response`. Raise :class:`HTTPError` for a JSON error.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LOG = logging.getLogger("wizardos.server")

CORE_PLUGINS = (
    "wizardos.core.grimoire",
    "wizardos.core.inbox",
    "wizardos.core.chapters",
    "wizardos.core.seance",
    "wizardos.core.horlogium",
)
APP_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
PARAM_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MAX_TARGET = 4096
DEFAULT_MAX_BODY = 8 * 1024 * 1024
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")

_MIME = {
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".txt": "text/plain; charset=utf-8",
    ".webmanifest": "application/manifest+json",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}


class HTTPError(Exception):
    """JSON error response. ``error`` is a stable code; ``message`` is plain text."""

    def __init__(self, status, error, message, headers=None):
        super().__init__(message)
        self.status = status
        self.error = error
        self.message = message
        self.headers = dict(headers or {})

    def response(self):
        return Response(
            self.status,
            {"error": self.error, "message": self.message},
            self.headers,
        )


class Response:
    def __init__(self, status=200, payload=None, headers=None, content_type=None):
        self.status = status
        self.payload = payload
        self.headers = dict(headers or {})
        self.content_type = content_type


class FileResponse(Response):
    def __init__(self, path, content_type):
        super().__init__(200, None, {}, content_type)
        self.file_path = path


class Request:
    """One API call. ``query`` values are lists, as from ``urllib.parse.parse_qs``."""

    def __init__(self, method, path, query, headers, body, params, config):
        self.method = method
        self.path = path
        self.query = query
        self.headers = headers
        self.body = body
        self.params = params
        self.config = config

    def json(self):
        if not self.body:
            raise HTTPError(400, "bad_request", "Expected a JSON body")
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise HTTPError(400, "bad_request", "Invalid JSON") from None


class Router:
    """Map ``METHOD /api/...`` patterns onto handlers. First match wins.

    ``/api/notes/{note_id}`` captures one path segment and does not consume
    a longer path. ``/api/chapters/{path*}`` captures the rest of the path
    (one or more segments, joined with ``/``). A ``{name*}`` capture is only
    valid as the last piece of a pattern. Register a fixed route before a
    wildcard that could match the same request.
    """

    def __init__(self):
        self._routes = []
        self._keys = set()

    def add(self, method, pattern, handler):
        method = method.upper()
        if method not in METHODS:
            raise ValueError(f"unsupported method {method}")
        pattern = _normalize_pattern(pattern)
        key = (method, pattern)
        if key in self._keys:
            raise ValueError(f"route already registered: {method} {pattern}")
        compiled = tuple(_compile_segment(piece, pattern) for piece in pattern.split("/") if piece)
        for index, (kind, _name) in enumerate(compiled):
            if kind == "rest" and index != len(compiled) - 1:
                raise ValueError(f"bad pattern: {pattern}")
        self._keys.add(key)
        self._routes.append((method, compiled, handler))
        return handler

    def route(self, method, pattern):
        def decorator(handler):
            return self.add(method, pattern, handler)

        return decorator

    def lookup(self, method, parts):
        method = method.upper()
        found = self._match(method, parts)
        if found is None and method == "HEAD":
            found = self._match("GET", parts)
        if found is not None:
            return found
        allow = sorted({route_method for route_method, compiled, _handler in self._routes if _fits(compiled, parts)})
        if allow:
            listed = ", ".join(allow)
            raise HTTPError(405, "method_not_allowed", "Method not allowed", {"Allow": listed})
        raise HTTPError(404, "not_found", "Not found")

    def _match(self, method, parts):
        for route_method, compiled, handler in tuple(self._routes):
            if route_method != method:
                continue
            params = _bind(compiled, parts)
            if params is not None:
                return handler, params
        return None


class ServerConfig:
    def __init__(self, host, port, data_dir, shell_dir, apps_dir, max_body=DEFAULT_MAX_BODY, plugins=CORE_PLUGINS):
        self.host = host
        self.port = port
        self.data_dir = Path(data_dir)
        self.shell_dir = Path(shell_dir)
        self.apps_dir = Path(apps_dir)
        self.max_body = max_body
        self.plugins = tuple(plugins)
        self.bound_port = None

    @property
    def host_url(self):
        """``http://127.0.0.1:<bound port>``. Clients use this and do not keep their own copy of the data."""

        port = self.bound_port if self.bound_port is not None else self.port
        return f"http://{self.host}:{port}"

    @classmethod
    def from_env(cls, environ=None):
        env = os.environ if environ is None else environ
        root = _env_path(env, "WOS_ROOT")
        shell, apps = default_static_dirs() if root is None else (root / "shell", root / "apps")
        shell = _env_path(env, "WOS_SHELL") or shell
        apps = _env_path(env, "WOS_APPS") or apps
        data = _env_path(env, "WOS_DATA") or (Path.home() / "wos" / "data")
        return cls(
            "127.0.0.1",
            _port(env),
            data,
            shell,
            apps,
            max_body=_max_body(env),
            plugins=_plugin_names(env),
        )


class Application:
    def __init__(self, config):
        self.config = config
        self.router = Router()
        _register_core(self.router)
        load_plugins(self.router, config.plugins)

    def handle(self, method, target, headers, body):
        if "\r" in target or "\n" in target or "\x00" in target:
            raise HTTPError(400, "bad_request", "Bad request target")
        if len(target) > MAX_TARGET:
            raise HTTPError(414, "uri_too_long", "URI too long")
        if not target.startswith("/"):
            raise HTTPError(400, "bad_request", "Bad request target")
        parsed = urllib.parse.urlsplit(target)
        parts = _decode_segments(parsed.path)
        if parts is None:
            raise HTTPError(403, "forbidden", "Invalid path")
        if parts[:1] == ["api"]:
            return self._api(method, parsed.path, parts, parsed.query, headers, body)
        if parts[:1] == ["shell"]:
            return self._static(method, parsed, self.config.shell_dir, parts[1:])
        if parts[:1] == ["apps"]:
            return self._app_ui(method, parsed, parts[1:])
        raise HTTPError(404, "not_found", "Not found")

    def _api(self, method, path, parts, query, headers, body):
        handler, params = self.router.lookup(method, parts)
        request = Request(
            method,
            path,
            urllib.parse.parse_qs(query, keep_blank_values=True),
            headers,
            body,
            params,
            self.config,
        )
        return normalize_result(handler(request))

    def _app_ui(self, method, parsed, parts):
        if len(parts) < 2 or parts[1] != "ui" or not APP_NAME.fullmatch(parts[0]):
            raise HTTPError(404, "not_found", "Not found")
        root = _ui_root(self.config.apps_dir, parts[0])
        return self._static(method, parsed, root, parts[2:])

    def _static(self, method, parsed, root, parts):
        if method not in ("GET", "HEAD"):
            raise HTTPError(405, "method_not_allowed", "Method not allowed", {"Allow": "GET, HEAD"})
        kind, found = locate(root, parts)
        if kind == "escape":
            raise HTTPError(403, "forbidden", "Invalid path")
        if kind == "dir":
            if not parsed.path.endswith("/"):
                location = parsed.path + "/"
                if parsed.query:
                    location = location + "?" + parsed.query
                return Response(302, b"", {"Location": location}, "text/plain; charset=utf-8")
            kind, found = locate(root, tuple(parts) + ("index.html",))
            if kind == "escape":
                raise HTTPError(403, "forbidden", "Invalid path")
            if kind != "file":
                raise HTTPError(404, "not_found", "Not found")
            return FileResponse(found, _content_type("index.html"))
        if kind == "file":
            name = parts[-1] if parts else "index.html"
            return FileResponse(found, _content_type(name))
        raise HTTPError(404, "not_found", "Not found")


class WOSServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    server_version = "WizardOS"
    protocol_version = "HTTP/1.1"

    def version_string(self):
        return self.server_version

    def log_request(self, code="-", size="-"):
        return

    def log_error(self, fmt, *args):
        LOG.error(fmt, *args)

    def _dispatch(self):
        status = 500
        try:
            status = self._send(self._respond())
        except HTTPError as err:
            status = self._send(err.response())
        except (BrokenPipeError, ConnectionResetError):
            status = 0
        except Exception:
            LOG.exception("unhandled error")
            status = self._send(HTTPError(500, "internal_error", "Internal server error").response())
        finally:
            path = self.path.split("?", 1)[0]
            LOG.info('%s "%s %s" %s', self.address_string(), self.command, path, status)

    def _respond(self):
        length = _content_length(self.headers.get("Content-Length"))
        if length > self.server.application.config.max_body:
            raise HTTPError(413, "payload_too_large", "Request body is too large")
        body = self.rfile.read(length) if length else b""
        if len(body) != length:
            raise HTTPError(400, "bad_request", "Incomplete request body")
        return self.server.application.handle(self.command, self.path, self.headers, body)

    def _send(self, response):
        if isinstance(response, FileResponse):
            return self._send_file(response)
        status, payload, content_type, headers = encode_response(response)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD" and payload:
            self.wfile.write(payload)
        return status

    def _send_file(self, response):
        try:
            handle = response.file_path.open("rb")
        except OSError:
            raise HTTPError(404, "not_found", "Not found") from None
        with handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise HTTPError(404, "not_found", "Not found")
            self.send_response(response.status)
            self.send_header("Content-Type", response.content_type)
            self.send_header("Content-Length", str(info.st_size))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command == "HEAD":
                return response.status
            while True:
                chunk = handle.read(64 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)
        return response.status


for _verb in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"):
    setattr(Handler, "do_" + _verb, Handler._dispatch)


def serve(config):
    """Create the data directory, load plugins, and bind 127.0.0.1. Does not serve yet."""
    if config.host != "127.0.0.1":
        raise ValueError("host must be 127.0.0.1")
    repo = str(Path(__file__).resolve().parents[2])
    if repo not in sys.path:
        sys.path.insert(0, repo)
    configure_logging()
    ensure_data_dir(config.data_dir)
    app = Application(config)
    httpd = WOSServer((config.host, config.port), Handler)
    httpd.application = app
    config.bound_port = httpd.server_address[1]
    LOG.info("listening on http://%s:%s data=%s", config.host, config.bound_port, config.data_dir)
    return httpd


def main(environ=None):
    configure_logging()
    try:
        httpd = serve(ServerConfig.from_env(environ))
    except ValueError as exc:
        LOG.error("%s", exc)
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        LOG.error("%s", exc)
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        LOG.info("shutting down")
    finally:
        httpd.shutdown()
        httpd.server_close()
    return 0


def configure_logging():
    if any(isinstance(handler, _StderrHandler) for handler in LOG.handlers):
        return
    handler = _StderrHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    LOG.propagate = False


def ensure_data_dir(path):
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        LOG.warning("could not set permissions on %s", path)


def load_plugins(router, names):
    import importlib
    import importlib.util

    for name in names:
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError, AttributeError):
            LOG.warning("plugin %s is not importable", name)
            continue
        if spec is None:
            continue
        module = importlib.import_module(name)
        register = getattr(module, "register", None)
        if not callable(register):
            LOG.warning("plugin %s has no register(router)", name)
            continue
        register(router)
        LOG.info("registered plugin %s", name)


def default_static_dirs():
    """Return ``(shell_dir, apps_dir)`` from the source tree.

    UI for this server is the repository, next to the Python package when
    those folders exist (``wizardos/shell``, ``wizardos/apps/<name>/ui``).
    A checkout that instead keeps ``shell`` and ``apps`` beside the package
    (what ``python -m http.server`` would publish from the repo root) is used
    when that is the tree that exists.
    """
    package = Path(__file__).resolve().parents[1]
    repo = package.parent
    for base in (package, repo):
        if (base / "shell").is_dir() or (base / "apps").is_dir():
            return base / "shell", base / "apps"
    return package / "shell", package / "apps"


def normalize_result(result):
    if isinstance(result, Response):
        return result
    if (
        isinstance(result, tuple)
        and len(result) == 2
        and isinstance(result[0], int)
        and not isinstance(result[0], bool)
    ):
        return Response(result[0], result[1])
    return Response(200, result)


def encode_response(response):
    payload = response.payload
    if payload is None:
        body = b""
        content_type = response.content_type or "application/octet-stream"
    elif isinstance(payload, (dict, list)):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        content_type = response.content_type or "application/json; charset=utf-8"
    elif isinstance(payload, str):
        body = payload.encode("utf-8")
        content_type = response.content_type or "text/plain; charset=utf-8"
    elif isinstance(payload, bytes):
        body = payload
        content_type = response.content_type or "application/octet-stream"
    else:
        raise HTTPError(500, "internal_error", "Internal server error")
    return response.status, body, content_type, response.headers


def locate(root, parts):
    """Return ``(kind, path)`` where kind is file, dir, missing, or escape."""
    try:
        root_real = root.resolve()
    except (OSError, RuntimeError):
        return "missing", None
    if not root_real.is_dir():
        return "missing", None
    current = root_real
    if not parts:
        return "dir", root_real
    for index, part in enumerate(parts):
        current = current / part
        try:
            resolved = current.resolve()
        except (OSError, RuntimeError):
            return "missing", None
        if not _inside(root_real, resolved):
            return "escape", None
        last = index == len(parts) - 1
        if not last:
            if not resolved.is_dir():
                return "missing", None
            current = resolved
            continue
        if resolved.is_file():
            return "file", resolved
        if resolved.is_dir():
            return "dir", resolved
        return "missing", None
    return "missing", None


def list_apps(apps_dir):
    try:
        root = apps_dir.resolve()
    except (OSError, RuntimeError):
        return []
    if not root.is_dir():
        return []
    names = []
    for child in root.iterdir():
        if not child.is_dir() or not APP_NAME.fullmatch(child.name):
            continue
        try:
            ui = (child / "ui").resolve()
        except (OSError, RuntimeError):
            continue
        if ui.is_dir() and _inside(root, ui):
            names.append(child.name)
    names.sort()
    return names


class _StderrHandler(logging.Handler):
    def emit(self, record):
        try:
            sys.stderr.write(self.format(record) + "\n")
            sys.stderr.flush()
        except Exception:
            self.handleError(record)


def _register_core(router):
    router.add("GET", "/api/health", _health)
    router.add("GET", "/api/status", _status)
    router.add("GET", "/api/apps", _apps)


def _health(_request):
    return {"ok": True, "service": "wizardos"}


def _status(request):
    config = request.config
    port = config.bound_port if config.bound_port is not None else config.port
    return {
        "ok": True,
        "service": "wizardos",
        "host": config.host,
        "port": port,
        "data_dir": str(config.data_dir),
        "apps": list_apps(config.apps_dir),
    }


def _apps(request):
    names = list_apps(request.config.apps_dir)
    return {"apps": [{"name": name, "ui": f"/apps/{name}/ui/"} for name in names]}


def _ui_root(apps_dir, name):
    try:
        apps_real = apps_dir.resolve()
        ui = (apps_dir / name / "ui").resolve()
    except (OSError, RuntimeError):
        raise HTTPError(404, "not_found", "Not found") from None
    if not _inside(apps_real, ui):
        raise HTTPError(403, "forbidden", "Invalid path")
    if not ui.is_dir():
        raise HTTPError(404, "not_found", "Not found")
    return apps_dir / name / "ui"


def _inside(root, path):
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _decode_segments(path):
    if "\\" in path or "\x00" in path:
        return None
    parts = []
    for raw in path.split("/"):
        if not raw or raw == ".":
            continue
        decoded = urllib.parse.unquote(raw)
        if decoded in ("", "."):
            continue
        if decoded == ".." or "/" in decoded or "\\" in decoded or "\x00" in decoded:
            return None
        parts.append(decoded)
    return parts


def _normalize_pattern(pattern):
    under_api = isinstance(pattern, str) and (pattern.startswith("/api/") or pattern == "/api")
    if not under_api:
        raise ValueError(f"API patterns must be under /api/: {pattern!r}")
    if len(pattern) > 1:
        pattern = pattern.rstrip("/")
    return pattern or "/"


def _compile_segment(piece, pattern):
    if piece.startswith("{") and piece.endswith("}"):
        name = piece[1:-1]
        if name.endswith("*"):
            bare = name[:-1]
            if not bare or not PARAM_NAME.fullmatch(bare):
                raise ValueError(f"bad pattern: {pattern}")
            return ("rest", bare)
        if not PARAM_NAME.fullmatch(name):
            raise ValueError(f"bad pattern: {pattern}")
        return ("param", name)
    if "{" in piece or "}" in piece:
        raise ValueError(f"bad pattern: {pattern}")
    return ("lit", piece)


def _bind(compiled, parts):
    """Return captured params, or None when ``parts`` does not fit ``compiled``.

    ``param`` takes one segment. ``rest`` (a ``{name*}`` piece) takes every
    remaining segment and must be last. A pattern with no ``rest`` still
    matches only when the segment counts are equal, so ``{id}`` does not
    swallow extra path pieces.
    """

    params = {}
    index = 0
    total = len(parts)
    for kind, value in compiled:
        if kind == "rest":
            if index >= total:
                return None
            params[value] = "/".join(parts[index:])
            index = total
        elif kind == "param":
            if index >= total:
                return None
            params[value] = parts[index]
            index += 1
        elif index >= total or parts[index] != value:
            return None
        else:
            index += 1
    if index != total:
        return None
    return params


def _fits(compiled, parts):
    return _bind(compiled, parts) is not None


def _content_type(name):
    suffix = Path(name).suffix.lower()
    return _MIME.get(suffix, "application/octet-stream")


def _content_length(raw):
    if raw is None or raw == "":
        return 0
    try:
        length = int(raw)
    except (TypeError, ValueError):
        raise HTTPError(400, "bad_request", "Bad Content-Length") from None
    if length < 0:
        raise HTTPError(400, "bad_request", "Bad Content-Length")
    return length


def _env_path(env, key):
    raw = env.get(key, "")
    if raw is None or raw == "":
        return None
    return Path(raw).expanduser()


def _max_body(env):
    """Return ``WOS_MAX_BODY`` or 50 MiB.

    50 MiB matches the inbox default (``WOS_INBOX_MAX_BYTES``) so a file the
    inbox is willing to keep is not rejected by the server first.
    """

    raw = env.get("WOS_MAX_BODY", "")
    if raw is None or str(raw).strip() == "":
        return 50 * 1024 * 1024
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        raise ValueError(
            f"WOS_MAX_BODY must be a non-negative integer, got {raw!r}"
        ) from None
    if value < 0:
        raise ValueError(f"WOS_MAX_BODY must be a non-negative integer, got {raw!r}")
    return value


def _port(env):
    raw = env.get("WOS_PORT", "")
    if raw is None or raw == "":
        raw = "8733"
    try:
        port = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"WOS_PORT must be an integer from 0 to 65535, got {raw!r}") from None
    if isinstance(port, bool) or port < 0 or port > 65535:
        raise ValueError(f"WOS_PORT must be an integer from 0 to 65535, got {raw!r}")
    return port


def _plugin_names(env):
    names = list(CORE_PLUGINS)
    for piece in env.get("WOS_PLUGINS", "").split(","):
        name = piece.strip()
        if name and name not in names:
            names.append(name)
    return tuple(names)


if __name__ == "__main__":
    raise SystemExit(main())
