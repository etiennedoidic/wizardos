"""File-backed dev database for one shared intake document.

Python 3.12 standard library only. Each intake is a JSON document at
``<data dir>/intakes/<id>.json`` using schema ``wizardos/intake@1``
(see ``docs/data_format.md``). The task objects in that file are the
objects :func:`core.planner.plan` reads. Plan items in the same file
point at those tasks by ``id``.

The directory is ``WOS_DATA_DIR`` or ``~/.wos-dev``. ``--data`` overrides
both.

Writes go to a temporary file in the same directory, then ``fsync``, then
``os.replace``. A failure before the replace leaves the previous file
untouched and removes the temporary file. Every intake or plan write also
copies the document to ``<data>/history/<kind>-YYYYMMDD-HHMMSS.json``.
The last 50 snapshots of each kind are kept. ``reset`` leaves history in
place. ``reset --hard`` deletes it.

No model is called. ``WOS_AI=off`` changes nothing. ``by`` records
provenance (``human`` or ``agent``) and defaults to ``human``.

Commands, from the repository root::

    python3 -m core.devdb reset --data DIR
    python3 -m core.devdb reset --data DIR --hard
    python3 -m core.devdb seed --data DIR
    python3 -m core.devdb export --data DIR
"""

from __future__ import annotations

import argparse
import contextvars
import json
import os
import tempfile
import threading
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA_ID = "wizardos/intake@1"
DEMO_ID = "demo"
HISTORY_KEEP = 50

_locks_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}

_TASK_TYPES = frozenset(
    {"planning", "work", "sprint", "recurring", "habit-reserved", "wait"}
)
_BY = frozenset({"human", "llm_written", "llm_formatted"})


class DevDBError(ValueError):
    """The record or the request cannot be stored. HTTP 400."""

    status = 400
    code = "bad_request"

    def __init__(self, message: str, *, status: int | None = None, code: str | None = None) -> None:
        super().__init__(message)
        if status is not None:
            self.status = status
        if code is not None:
            self.code = code


class ConflictError(DevDBError):
    """``base_version`` is not the stored version. HTTP 409. Nothing is written."""

    status = 409
    code = "conflict"

    def __init__(self, message: str, *, base_version: int | None, version: int | None) -> None:
        super().__init__(message)
        self.base_version = base_version
        self.version = version


class NotFoundError(DevDBError):
    """No record has that id. HTTP 404."""

    status = 404
    code = "not_found"


def default_data_dir() -> Path:
    """Return ``$WOS_DATA_DIR`` or ``~/.wos-dev``."""

    raw = os.environ.get("WOS_DATA_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".wos-dev"


def atomic_write_bytes(path: Path, payload: bytes) -> None:
    """Write ``payload`` by temp file, ``fsync``, and ``os.replace``.

    The destination is not opened for writing. If anything fails before
    ``os.replace``, the destination is unchanged and the temporary file
    is removed.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: str | None = None
    try:
        fd, temporary = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
        )
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
        _fsync_dir(path.parent)
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def atomic_write_json(path: Path, document: Any) -> bytes:
    """Serialize ``document`` and write it with :func:`atomic_write_bytes`."""

    payload = _dumps(document)
    atomic_write_bytes(path, payload)
    return payload


class DevDB:
    """JSON documents under a data directory. One lock per directory."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        data_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(data_dir, 0o700)
        except OSError:
            pass
        self._lock = _lock_for(data_dir)

    @classmethod
    def open(cls, data_dir: Path | str | None = None) -> DevDB:
        directory = Path(data_dir).expanduser() if data_dir is not None else default_data_dir()
        return cls(directory)

    def close(self) -> None:
        return None

    def __enter__(self) -> DevDB:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # -- intake -------------------------------------------------------------

    def get_intake(self, intake_id: str) -> dict[str, Any] | None:
        _token(intake_id, "id")
        path = self._intake_path(intake_id)
        if not path.is_file():
            return None
        return _load_file(path)

    def put_intake(
        self,
        intake_id: str,
        document: Mapping[str, Any],
        base_version: int | None,
    ) -> dict[str, Any]:
        """Create or replace an intake. A stale ``base_version`` does not write."""

        _token(intake_id, "id")
        if not isinstance(document, Mapping):
            raise DevDBError("intake body must be an object")

        def op(current: dict[str, Any] | None) -> dict[str, Any]:
            if current is None:
                if base_version is not None:
                    raise ConflictError(
                        f"base_version {base_version} does not match; intake is new",
                        base_version=base_version,
                        version=None,
                    )
                version = 1
            else:
                version = int(current["version"])
                if base_version != version:
                    raise ConflictError(
                        f"base_version {base_version} != current {version}",
                        base_version=base_version,
                        version=version,
                    )
                version = version + 1
            return _compile_document(intake_id, document, current, version)

        return self._mutate(intake_id, op, kind="intake")

    def ensure_intake(self, intake_id: str, *, intake_date: str | None = None) -> dict[str, Any]:
        found = self.get_intake(intake_id)
        if found is not None:
            return found
        body: dict[str, Any] = {"categories": []}
        if intake_date is not None:
            body["intake_date"] = intake_date
        return self.put_intake(intake_id, body, None)

    def delete_intake(self, intake_id: str) -> None:
        _token(intake_id, "id")
        path = self._intake_path(intake_id)
        with self._lock:
            if path.is_file():
                path.unlink()
            _delete_markdown_for(self.data_dir, intake_id)

    # -- tasks, notes, plan items ------------------------------------------

    def list_tasks(self, intake_id: str) -> list[dict[str, Any]]:
        doc = self.get_intake(intake_id)
        if doc is None:
            return []
        return list(doc["tasks"])

    def get_task(self, task_id: int, intake_id: str | None = None) -> dict[str, Any] | None:
        for doc in self._docs(intake_id):
            for task in doc["tasks"]:
                if int(task["id"]) == int(task_id):
                    return task
        return None

    def tasks_depending_on(self, task_id: int, intake_id: str) -> list[dict[str, Any]]:
        found = []
        for task in self.list_tasks(intake_id):
            if int(task_id) in [int(item) for item in task.get("depends_on") or []] and int(task["id"]) != int(task_id):
                found.append(task)
        return found

    def ensure_list(
        self,
        intake_id: str,
        category_name: str,
        list_name: str,
        *,
        category_rank: int = 1,
        list_rank: int = 1,
        plan: str = "",
    ) -> tuple[int, int]:
        """Get or create a category and list. Personal and Chores are ordinary names."""

        def op(current: dict[str, Any] | None) -> dict[str, Any]:
            if current is None:
                raise NotFoundError("intake not found")
            _ensure_list_record(
                current,
                category_name,
                list_name,
                category_rank=category_rank,
                list_rank=list_rank,
                plan=plan,
            )
            current["version"] = int(current["version"]) + 1
            current["updated"] = _now()
            current["step"] = "intake"
            return current

        self._mutate(intake_id, op, kind="intake")
        doc = self.get_intake(intake_id)
        if doc is None:
            raise NotFoundError("intake not found")
        category = next(item for item in doc["categories"] if item["name"] == category_name)
        task_list = next(item for item in category["lists"] if item["name"] == list_name)
        return int(category["id"]), int(task_list["id"])

    def add_tasks(
        self,
        intake_id: str,
        tasks: Sequence[Mapping[str, Any]],
        *,
        category_id: int | None,
        list_id: int | None,
        source_note: str | None,
    ) -> list[dict[str, Any]]:
        created_ids: list[int] = []

        def op(current: dict[str, Any] | None) -> dict[str, Any]:
            if current is None:
                raise NotFoundError("intake not found")
            new_tasks = _append_tasks(
                current,
                tasks,
                category_id=category_id,
                list_id=list_id,
                source_note=source_note,
            )
            created_ids.extend(int(task["id"]) for task in new_tasks)
            current["version"] = int(current["version"]) + 1
            current["updated"] = _now()
            current["step"] = "intake"
            return current

        doc = self._mutate(intake_id, op, kind="intake")
        wanted = set(created_ids)
        return [task for task in doc["tasks"] if int(task["id"]) in wanted]

    def add_note(
        self,
        note_id: str,
        *,
        intake_id: str | None,
        kind: str,
        text: str,
        by: str = "human",
    ) -> dict[str, Any]:
        _token(note_id, "id")
        if intake_id is None:
            raise DevDBError("intake_id is required")
        if not isinstance(text, str) or not text.strip():
            raise DevDBError("text is empty")
        kind_text = _dump_kind(kind)
        actor = _by(by)

        def op(current: dict[str, Any] | None) -> dict[str, Any]:
            if current is None:
                raise NotFoundError("intake not found")
            if any(note["id"] == note_id for note in current["notes"]):
                current_version = next(int(note["version"]) for note in current["notes"] if note["id"] == note_id)
                raise ConflictError(
                    f"note {note_id} already exists at version {current_version}",
                    base_version=None,
                    version=current_version,
                )
            current["notes"].append(
                {
                    "id": note_id,
                    "version": 1,
                    "kind": kind_text,
                    "text": text,
                    "by": actor,
                    "created": _now(),
                    "cat": None,
                }
            )
            current["version"] = int(current["version"]) + 1
            current["updated"] = _now()
            current["step"] = "intake"
            return current

        doc = self._mutate(intake_id, op, kind="intake")
        note = self._note_view(doc, next(item for item in doc["notes"] if item["id"] == note_id))
        return note

    def link_ref(self, intake_id: str, task_id: int, note_id: str) -> dict[str, Any]:
        """Append ``note_id`` to the task's refs and fill an empty source_note."""

        if type(task_id) is not int:
            raise DevDBError("task_id must be an integer")
        _token(note_id, "id")

        def op(current: dict[str, Any] | None) -> dict[str, Any]:
            if current is None:
                raise NotFoundError("intake not found")
            task = next(
                (item for item in current["tasks"] if int(item["id"]) == task_id),
                None,
            )
            if task is None:
                raise NotFoundError(f"task {task_id} not found")
            refs = [str(item) for item in task.get("refs") or []]
            if note_id not in refs:
                refs.append(note_id)
            task["refs"] = refs
            if not task.get("source_note"):
                task["source_note"] = note_id
            current["version"] = int(current["version"]) + 1
            current["updated"] = _now()
            current["step"] = "intake"
            return current

        doc = self._mutate(intake_id, op, kind="intake")
        task = next(item for item in doc["tasks"] if int(item["id"]) == task_id)
        return task

    def get_note(self, note_id: str) -> dict[str, Any] | None:
        for doc in self._docs(None):
            for note in doc["notes"]:
                if note["id"] == note_id:
                    return self._note_view(doc, note)
        return None

    def list_notes(self, intake_id: str | None = None) -> list[dict[str, Any]]:
        notes: list[dict[str, Any]] = []
        for doc in self._docs(intake_id):
            for note in doc["notes"]:
                notes.append(self._note_view(doc, note))
        notes.sort(key=lambda note: (str(note.get("created") or ""), str(note["id"])))
        return notes

    def next_note_id(self, intake_id: str) -> str:
        taken = {note["id"] for doc in self._docs(None) for note in doc["notes"]}
        stem = _token(intake_id, "id")
        number = 1
        while True:
            candidate = f"dump-{stem}-{number}"
            if candidate not in taken:
                return candidate
            number += 1

    def replace_plan_items(
        self,
        intake_id: str,
        items: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        def op(current: dict[str, Any] | None) -> dict[str, Any]:
            if current is None:
                raise NotFoundError("intake not found")
            next_id = _max_plan_id(self) + 1
            stored = []
            for raw in items:
                stored.append(_plan_item(intake_id, next_id, raw))
                next_id += 1
            current["plan_items"] = stored
            current["step"] = "plan"
            current["version"] = int(current["version"]) + 1
            current["updated"] = _now()
            return current

        doc = self._mutate(intake_id, op, kind="plan")
        return list(doc["plan_items"])

    def list_plan_items(
        self,
        intake_id: str | None,
        start: str | None,
        end: str | None,
        task_ids: Sequence[int] | None = None,
    ) -> list[dict[str, Any]]:
        wanted = None if task_ids is None else {int(task_id) for task_id in task_ids}
        found: list[dict[str, Any]] = []
        for doc in self._docs(intake_id):
            for item in doc["plan_items"]:
                if wanted is not None:
                    raw_id = item.get("task_id")
                    if raw_id is None or int(raw_id) not in wanted:
                        continue
                if start is not None and end is not None:
                    if item["start"] <= end and item["end"] >= start:
                        found.append(item)
                else:
                    found.append(item)
        found.sort(
            key=lambda item: (
                item["start"],
                item.get("rank") is None,
                item.get("rank") if item.get("rank") is not None else 0,
                item["id"],
            )
        )
        return found

    def get_plan_item(self, item_id: int) -> dict[str, Any] | None:
        for doc in self._docs(None):
            for item in doc["plan_items"]:
                if int(item["id"]) == int(item_id):
                    return item
        return None

    def patch_plan_item(
        self,
        item_id: int,
        base_version: int | None,
        fields: Mapping[str, Any],
    ) -> dict[str, Any]:
        if base_version is None:
            raise DevDBError("base_version is required")
        _positive_int(base_version, "base_version")
        changes = _item_changes(fields)
        found_intake: str | None = None

        def scan() -> str:
            for doc in self._docs(None):
                for item in doc["plan_items"]:
                    if int(item["id"]) == int(item_id):
                        return str(doc["id"])
            raise NotFoundError("plan item not found")

        with self._lock:
            found_intake = scan()

        def op(current: dict[str, Any] | None) -> dict[str, Any]:
            if current is None:
                raise NotFoundError("plan item not found")
            item = next((row for row in current["plan_items"] if int(row["id"]) == int(item_id)), None)
            if item is None:
                raise NotFoundError("plan item not found")
            current_version = int(item["version"])
            if base_version != current_version:
                raise ConflictError(
                    f"base_version {base_version} != current {current_version}",
                    base_version=base_version,
                    version=current_version,
                )
            if "start" in changes:
                item["start"] = changes["start"]
            if "end" in changes:
                item["end"] = changes["end"]
            if "done" in changes:
                item["done"] = changes["done"]
            if "rank" in changes:
                item["rank"] = changes["rank"]
            item["version"] = current_version + 1
            current["version"] = int(current["version"]) + 1
            current["updated"] = _now()
            current["step"] = "plan"
            return current

        doc = self._mutate(found_intake, op, kind="plan")
        item = next(row for row in doc["plan_items"] if int(row["id"]) == int(item_id))
        return item

    def plan_items_for_task(
        self,
        task_id: int,
        intake_id: str | None = None,
    ) -> list[dict[str, Any]]:
        found = []
        for doc in self._docs(intake_id):
            for item in doc["plan_items"]:
                if item.get("task_id") is not None and int(item["task_id"]) == int(task_id):
                    found.append(item)
        found.sort(key=lambda item: (item["start"], item["id"]))
        return found

    def export_markdown(self, intake_id: str | None = None) -> list[Path]:
        """Write one Grimoire chapter per category, ``grimoire/intake/<slug>.md``."""

        docs = self._docs(intake_id)
        if intake_id is not None and not docs:
            raise NotFoundError("intake not found")
        written: list[Path] = []
        root = self.data_dir / "grimoire" / "intake"
        for doc in docs:
            keep: set[Path] = set()
            used: set[str] = set()
            for category in doc["categories"]:
                slug = _slug(str(category["name"])) or "category"
                if slug in used:
                    slug = f"{slug}-{category['id']}"
                used.add(slug)
                path = root / f"{slug}.md"
                body = render_category_markdown(doc, category)
                atomic_write_bytes(path, body.encode("utf-8"))
                written.append(path)
                keep.add(path.resolve())
            _delete_stale_markdown(self.data_dir, str(doc["id"]), keep)
        return written

    # -- internals ----------------------------------------------------------

    def _mutate(self, intake_id: str, fn, *, kind: str) -> dict[str, Any]:
        with self._lock:
            current = self.get_intake(intake_id)
            doc = fn(current)
            self._persist(doc, kind=kind)
            return doc

    def _persist(self, doc: dict[str, Any], *, kind: str) -> None:
        _project(doc)
        payload = atomic_write_json(self._intake_path(str(doc["id"])), doc)
        self._snapshot(kind, payload)
        if kind == "intake":
            self.export_markdown(str(doc["id"]))

    def _snapshot(self, kind: str, payload: bytes) -> None:
        if kind not in {"intake", "plan"}:
            raise DevDBError("history kind must be intake or plan")
        directory = self.data_dir / "history"
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        path = directory / f"{kind}-{stamp}.json"
        number = 2
        while path.exists():
            path = directory / f"{kind}-{stamp}-{number}.json"
            number += 1
        atomic_write_bytes(path, payload)
        _prune_history(directory, kind, HISTORY_KEEP)

    def _docs(self, intake_id: str | None) -> list[dict[str, Any]]:
        if intake_id is not None:
            doc = self.get_intake(intake_id)
            return [] if doc is None else [doc]
        docs = []
        folder = self.data_dir / "intakes"
        if not folder.is_dir():
            return []
        for path in sorted(folder.glob("*.json")):
            docs.append(_load_file(path))
        return docs

    def _intake_path(self, intake_id: str) -> Path:
        return self.data_dir / "intakes" / f"{_token(intake_id, 'id')}.json"

    def _note_view(self, doc: Mapping[str, Any], note: Mapping[str, Any]) -> dict[str, Any]:
        view = dict(note)
        view["intake_id"] = doc["id"]
        note_id = note["id"]
        view["tasks"] = [
            task
            for task in doc["tasks"]
            if task.get("source_note") == note_id or note_id in (task.get("refs") or [])
        ]
        return view


def render_category_markdown(doc: Mapping[str, Any], category: Mapping[str, Any]) -> str:
    """One Grimoire chapter: the category, its goals, and its tasks."""

    lines = [
        f"<!-- intake:{doc['id']} category:{category['id']} -->",
        f"# {category['name']}",
        "",
        f"schema: {SCHEMA_ID}",
        f"by: {category.get('by', 'human')}",
    ]
    if category.get("plan"):
        lines.append(f"plan: {category['plan']}")
    lines.extend(["", "## Goals", ""])
    names = _goal_names(category)
    for name in names:
        lines.append(f"- {name}")
    lines.append("")
    tasks = [task for task in doc["tasks"] if task.get("category_id") == category["id"]]
    lists = list(category.get("lists") or [])
    if not lists and tasks:
        lists = [{"id": None, "name": "Tasks"}]
    for task_list in lists:
        lines.append(f"## {task_list['name']}")
        lines.append("")
        if task_list.get("id") is None:
            members = [task for task in tasks if not task.get("parent_id")]
        else:
            members = [
                task
                for task in tasks
                if task.get("goal_id") == task_list["id"] and not task.get("parent_id")
            ]
        if not members:
            lines.append("No tasks yet.")
            lines.append("")
            continue
        for task in members:
            lines.extend(_task_markdown(doc, task, tasks, depth=0))
    return "\n".join(lines).rstrip() + "\n"


def reset(data_dir: Path | str | None = None, *, hard: bool = False) -> Path:
    """Remove intake documents and chapter exports.

    History snapshots stay unless ``hard`` is true.
    """

    directory = Path(data_dir).expanduser() if data_dir is not None else default_data_dir()
    directory.mkdir(parents=True, exist_ok=True)
    intake_dir = directory / "intakes"
    if intake_dir.is_dir():
        for path in intake_dir.glob("*.json"):
            path.unlink()
    chapter_dir = directory / "grimoire" / "intake"
    if chapter_dir.is_dir():
        for path in chapter_dir.glob("*.md"):
            path.unlink()
    if hard:
        history = directory / "history"
        if history.is_dir():
            for path in history.glob("*.json"):
                path.unlink()
    return directory


def seed(data_dir: Path | str | None = None) -> Path:
    """Load the synthetic demo, a Dump note, a plan, and chapter files.

    Replaces the ``demo`` intake only. History snapshots are not deleted.
    """

    directory = Path(data_dir).expanduser() if data_dir is not None else default_data_dir()
    with DevDB.open(directory) as db:
        db.delete_intake(DEMO_ID)
        db.put_intake(DEMO_ID, _seed_document(), None)
        _seed_dump(db)
    from core.plan_api import generate_plan

    with DevDB.open(directory) as db:
        generate_plan(db, DEMO_ID)
    return directory / "intakes" / f"{DEMO_ID}.json"


def export_chapters(data_dir: Path | str | None = None, intake_id: str | None = None) -> list[Path]:
    with DevDB.open(data_dir) as db:
        return db.export_markdown(intake_id)


# The inbox hook runs after ``open_from_request`` returns. The directory
# stays visible on this context until the hook reads it.
_ACTIVE_DATA_DIR: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
    "wos_active_data_dir",
    default=None,
)


def active_data_dir() -> Path | None:
    """Data directory of the request open that just finished, if any."""

    return _ACTIVE_DATA_DIR.get()


def clear_active_data_dir() -> None:
    """Drop the directory remembered for the scroll hook."""

    _ACTIVE_DATA_DIR.set(None)


def request_data_dir(request: Any) -> Path:
    config = getattr(request, "config", None)
    data_dir = getattr(config, "data_dir", None) if config is not None else None
    if data_dir is None:
        return default_data_dir()
    return Path(data_dir)


def request_json(request: Any) -> dict[str, Any]:
    parser = getattr(request, "json", None)
    try:
        if callable(parser):
            data = parser()
        else:
            body = getattr(request, "body", b"") or b""
            if isinstance(body, str):
                body = body.encode("utf-8")
            if not body:
                raise DevDBError("expected a JSON body")
            data = json.loads(body.decode("utf-8"))
    except DevDBError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DevDBError("invalid JSON") from exc
    if not isinstance(data, dict):
        raise DevDBError("JSON body must be an object")
    return data


def optional_version(payload: Mapping[str, Any]) -> int | None:
    if "base_version" not in payload:
        return None
    return _positive_int(payload["base_version"], "base_version")


@contextmanager
def open_from_request(request: Any) -> Iterator[DevDB]:
    directory = request_data_dir(request)
    _ACTIVE_DATA_DIR.set(directory)
    db = DevDB.open(directory)
    try:
        yield db
    finally:
        db.close()


def error_body(exc: DevDBError) -> tuple[int, dict[str, Any]]:
    body: dict[str, Any] = {"error": exc.code, "message": str(exc)}
    if isinstance(exc, ConflictError):
        body["base_version"] = exc.base_version
        body["version"] = exc.version
    return exc.status, body


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m core.devdb")
    parser.add_argument("command", choices=("reset", "seed", "export"))
    parser.add_argument("--data", default=None, help="data directory (default: WOS_DATA_DIR or ~/.wos-dev)")
    parser.add_argument("--hard", action="store_true", help="reset also deletes history snapshots")
    parser.add_argument("--intake", default=None, help="export one intake id")
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "reset":
        path = reset(args.data, hard=args.hard)
    elif args.command == "seed":
        path = seed(args.data)
    else:
        written = export_chapters(args.data, args.intake)
        for item in written:
            print(item)
        return 0
    print(path)
    return 0


def _seed_document() -> dict[str, Any]:
    """Synthetic household. No personal names or notes."""

    return {
        "intake_date": "2026-06-01",
        "horizon_end": "2026-06-28",
        "hours_per_week": 20,
        "blocked_dates": ["2026-06-06"],
        "by": "human",
        "answers": {
            "focus": "Keep a synthetic demo house in order.",
            "horizon": "The rest of June 2026.",
        },
        "categories": [
            {
                "name": "Personal",
                "rank": 1,
                "plan": "demo-2026",
                "by": "human",
                "goals": ["Chores"],
                "lists": [
                    {
                        "name": "Chores",
                        "rank": 1,
                        "tasks": [
                            {
                                "key": "water",
                                "title": "Water the synthetic fern",
                                "type": "work",
                                "est_minutes": 30,
                                "est_source": "fixture",
                                "goal_rank": 1,
                                "by": "human",
                                "cost_items": [
                                    {"label": "demo plant food", "amount": 499, "currency": "USD"}
                                ],
                                "refs": ["shelf-a"],
                                "steps": [
                                    {
                                        "key": "dry",
                                        "title": "Let the soil rest",
                                        "type": "work",
                                        "kind": "wait",
                                        "wait_days": 2,
                                        "goal_rank": 2,
                                    },
                                    {
                                        "key": "next",
                                        "title": "Plan the next watering",
                                        "type": "work",
                                        "est_minutes": 45,
                                        "est_source": "fixture",
                                        "plan_later": True,
                                        "depends_on": ["dry"],
                                        "goal_rank": 3,
                                    },
                                ],
                            },
                            {
                                "key": "windows",
                                "title": "Check the demo windows",
                                "type": "recurring",
                                "recur": "weekly on monday",
                                "est_minutes": 20,
                                "est_source": "fixture",
                                "goal_rank": 4,
                                "recur_rule": {
                                    "season_days": 7,
                                    "break_days": 0,
                                    "per_week": [1],
                                },
                            },
                        ],
                    }
                ],
            }
        ],
    }


def _seed_dump(db: DevDB) -> None:
    note = db.add_note(
        "dump-demo-1",
        intake_id=DEMO_ID,
        kind="Dump",
        text="Brain dump for the demo: buy soap after the synthetic fern is watered.",
        by="human",
    )
    category_id, list_id = db.ensure_list(DEMO_ID, "Personal", "Chores", plan="demo-2026")
    db.add_tasks(
        DEMO_ID,
        [
            {
                "key": "soap",
                "title": "Buy demo soap",
                "type": "work",
                "est_minutes": 25,
                "est_source": "fixture",
                "goal_rank": 5,
                "depends_on": ["water"],
                "refs": ["dump-demo-1"],
                "by": "human",
            }
        ],
        category_id=category_id,
        list_id=list_id,
        source_note=note["id"],
    )


def _compile_document(
    intake_id: str,
    body: Mapping[str, Any],
    previous: dict[str, Any] | None,
    version: int,
) -> dict[str, Any]:
    flat = body.get("schema") == SCHEMA_ID and isinstance(body.get("tasks"), list)
    categories = _compile_categories(body, previous)
    if flat:
        tasks = _compile_flat_tasks(body["tasks"], categories)
        notes = _compile_notes(body.get("notes") or [])
        plan_items = _compile_plan_items(intake_id, body.get("plan_items") or [])
    else:
        tasks = _compile_nested_tasks(body, categories, previous)
        notes = list(previous["notes"]) if previous else []
        plan_items = []
    intake_date = body.get("intake_date", None if previous is None else previous.get("intake_date"))
    horizon_end = body.get("horizon_end", None if previous is None else previous.get("horizon_end"))
    if intake_date is not None:
        intake_date = _day(intake_date, "intake_date")
    if horizon_end is not None:
        horizon_end = _day(horizon_end, "horizon_end")
    if "hours_per_week" in body:
        hours = _hours(body.get("hours_per_week"))
    elif previous is not None:
        hours = previous.get("hours_per_week")
    else:
        hours = None
    if "blocked_dates" in body:
        blocked = _blocked(body.get("blocked_dates"))
    elif previous is not None:
        blocked = list(previous.get("blocked_dates") or [])
    else:
        blocked = []
    answers = _compile_answers(intake_id, body, previous)
    start = _compile_start(body, previous, intake_date)
    year = _compile_year(body, previous, start)
    progress = _compile_progress(answers, body, previous)
    return {
        "schema": SCHEMA_ID,
        "id": intake_id,
        "session": intake_id,
        "version": version,
        "year": year,
        "updated": _now(),
        "step": "intake",
        "by": _by(body.get("by", None if previous is None else previous.get("by"))),
        "helper": _helper(body.get("helper", "" if previous is None else previous.get("helper"))),
        "start": start,
        "intake_date": start,
        "horizon_end": horizon_end,
        "hours_per_week": hours,
        "blocked_dates": blocked,
        **_schedule_fields(body, previous),
        "answers": answers,
        "progress": progress,
        "categories": categories,
        "tasks": tasks,
        "notes": notes,
        "plan_items": plan_items,
    }


def empty_intake(intake_id: str) -> dict[str, Any]:
    """A session that has never been saved. Nothing is written.

    ``answers`` is empty and ``progress.finished`` is false, matching the
    session intake. ``categories`` is an empty list so a planner can read
    the same object.
    """

    _token(intake_id, "id")
    year = datetime.now(timezone.utc).year
    return {
        "schema": SCHEMA_ID,
        "id": intake_id,
        "session": intake_id,
        "version": None,
        "year": year,
        "updated": None,
        "step": "intake",
        "by": "human",
        "helper": "",
        "start": None,
        "intake_date": None,
        "horizon_end": None,
        "hours_per_week": None,
        "blocked_dates": [],
        "commitments": [],
        "week_template": {name: [] for name in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")},
        "waking_window": {"start": "07:00", "end": "22:00"},
        "resolution": "hour",
        "free_hours_per_week": None,
        "free_days": [],
        "answers": [],
        "progress": {
            "answered": 0,
            "qids": [],
            "finished": False,
            "finish_id": None,
        },
        "categories": [],
        "tasks": [],
        "notes": [],
        "plan_items": [],
    }


def _compile_start(body: Mapping[str, Any], previous: dict[str, Any] | None, intake_date: str | None) -> str | None:
    if "start" in body:
        if body.get("start") is None:
            return intake_date
        return _day(body.get("start"), "start")
    return intake_date


def _compile_year(body: Mapping[str, Any], previous: dict[str, Any] | None, start: str | None) -> int:
    if isinstance(start, str):
        return int(start[:4])
    if type(body.get("year")) is int and 1 <= body["year"] <= 9999:
        return body["year"]
    if previous is not None and type(previous.get("year")) is int:
        return int(previous["year"])
    return datetime.now(timezone.utc).year


def _compile_answers(
    intake_id: str,
    body: Mapping[str, Any],
    previous: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    if "answers" in body:
        raw = body.get("answers") or []
    elif previous is not None:
        raw = previous.get("answers") or []
    else:
        raw = []
    return _answers_list(intake_id, raw)


def _answers_list(session: str, raw: Any) -> list[dict[str, Any]]:
    """Peon 2's answer records. A qid-to-text object is accepted and stored as that list."""

    if isinstance(raw, Mapping):
        items = []
        for key, value in raw.items():
            if isinstance(value, Mapping):
                item = dict(value)
                item.setdefault("qid", str(key))
                item.setdefault("body", "")
            else:
                item = {"qid": str(key), "body": "" if value is None else str(value)}
            items.append(item)
        raw = items
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise DevDBError("answers must be a list")
    answers: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw_item in raw:
        if not isinstance(raw_item, Mapping):
            raise DevDBError("answer must be an object")
        qid = _token(raw_item.get("qid"), "qid")
        if qid in seen:
            raise DevDBError(f"duplicate qid {qid}")
        seen.add(qid)
        answer_id = raw_item.get("id")
        if not isinstance(answer_id, str) or not answer_id.strip():
            answer_id = f"intake.{session}.{qid}"
        else:
            answer_id = answer_id.strip()
        body = raw_item.get("body")
        if not isinstance(body, str):
            body = "" if body is None else str(body)
        created = raw_item.get("created") if isinstance(raw_item.get("created"), str) else _now()
        answers.append(
            {
                "session": session,
                "qid": qid,
                "id": answer_id,
                "author": "human",
                "kind": "intake",
                "category": session,
                "version": _positive_int(raw_item.get("version", 1), "answer version"),
                "created": created,
                "body": body,
            }
        )
    return answers


def _compile_progress(
    answers: list[dict[str, Any]],
    body: Mapping[str, Any],
    previous: dict[str, Any] | None,
) -> dict[str, Any]:
    finish_id = None
    if isinstance(body.get("progress"), Mapping) and "finish_id" in body["progress"]:
        finish_id = body["progress"].get("finish_id")
    elif previous is not None and isinstance(previous.get("progress"), Mapping):
        finish_id = previous["progress"].get("finish_id")
    if not isinstance(finish_id, str) or not finish_id.strip():
        finish_id = None
    else:
        finish_id = finish_id.strip()
    return {
        "answered": len(answers),
        "qids": [item["qid"] for item in answers],
        "finished": finish_id is not None,
        "finish_id": finish_id,
    }


def _project(doc: dict[str, Any]) -> dict[str, Any]:
    """Nest the flat task records under each goal and refresh session progress.

    ``tasks`` stays the list the planner reads. ``categories[].goals`` and
    ``categories[].lists`` are the same goals, with parent tasks and their
    ``steps``. ``minutes`` mirrors ``est_minutes``. ``cost`` is the integer
    total Seance reads.
    """

    doc["session"] = doc["id"]
    start = doc.get("start") or doc.get("intake_date")
    doc["start"] = start
    doc["intake_date"] = start
    answers = doc.get("answers") if isinstance(doc.get("answers"), list) else []
    doc["answers"] = answers
    progress = doc.get("progress") if isinstance(doc.get("progress"), dict) else {}
    finish_id = progress.get("finish_id")
    if not isinstance(finish_id, str) or not finish_id.strip():
        finish_id = None
    else:
        finish_id = finish_id.strip()
    doc["progress"] = {
        "answered": len(answers),
        "qids": [item["qid"] for item in answers if isinstance(item, dict) and item.get("qid")],
        "finished": finish_id is not None,
        "finish_id": finish_id,
    }
    tasks = [task for task in doc.get("tasks") or [] if isinstance(task, dict)]
    seen = {int(task["id"]) for task in tasks if task.get("id") is not None}
    extra: list[dict[str, Any]] = []
    for task in tasks:
        for step in list(task.get("steps") or []):
            if not isinstance(step, dict) or step.get("id") is None:
                continue
            if int(step["id"]) in seen:
                continue
            copy = dict(step)
            copy["parent_id"] = task.get("id")
            copy.pop("steps", None)
            extra.append(copy)
            seen.add(int(copy["id"]))
        task.pop("steps", None)
        _sync_estimate(task)
    for task in extra:
        _sync_estimate(task)
    tasks.extend(extra)
    doc["tasks"] = tasks
    children: dict[int, list[dict[str, Any]]] = {}
    parents: list[dict[str, Any]] = []
    for task in tasks:
        parent = task.get("parent_id")
        if parent:
            children.setdefault(int(parent), []).append(task)
        else:
            parents.append(task)
    by_goal: dict[int, list[dict[str, Any]]] = {}
    direct: dict[int, list[dict[str, Any]]] = {}
    for task in parents:
        nested = dict(task)
        nested["steps"] = [dict(child) for child in children.get(int(task["id"]), [])]
        if task.get("goal_id") is not None:
            by_goal.setdefault(int(task["goal_id"]), []).append(nested)
        elif task.get("category_id") is not None:
            direct.setdefault(int(task["category_id"]), []).append(nested)
    for category in doc.get("categories") or []:
        shells = []
        for item in category.get("lists") or []:
            if not isinstance(item, dict) or item.get("id") is None or "name" not in item:
                continue
            shells.append(
                {
                    "id": int(item["id"]),
                    "name": item["name"],
                    "rank": int(item["rank"]) if type(item.get("rank")) is int else 1,
                    "by": item.get("by") or "human",
                    "version": int(item["version"]) if type(item.get("version")) is int else 1,
                }
            )
        goals = []
        for shell in shells:
            goal = dict(shell)
            goal["tasks"] = by_goal.get(int(shell["id"]), [])
            goals.append(goal)
        category["goals"] = goals
        category["lists"] = goals
        owned = direct.get(int(category["id"]))
        if owned:
            category["tasks"] = owned
        elif "tasks" in category:
            del category["tasks"]
    from core.schedule_api import annotate_tasks

    annotate_tasks(doc)
    return doc


def _sync_estimate(task: dict[str, Any]) -> None:
    minutes = task.get("est_minutes")
    if type(minutes) is int and minutes >= 0:
        task["minutes"] = minutes
    elif type(task.get("minutes")) is int and task["minutes"] >= 0:
        task["est_minutes"] = task["minutes"]
    else:
        task.pop("minutes", None)
    if type(task.get("cost")) is not int:
        total = 0
        found = False
        for item in task.get("cost_items") or []:
            if isinstance(item, dict) and type(item.get("amount")) is int and item["amount"] >= 0:
                total += item["amount"]
                found = True
        if found:
            task["cost"] = total
        else:
            task.pop("cost", None)


def _compile_categories(body: Mapping[str, Any], previous: dict[str, Any] | None) -> list[dict[str, Any]]:
    raw = body.get("categories")
    if raw is None:
        raw = [] if previous is None else previous["categories"]
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise DevDBError("categories must be a list")
    previous_by_name = {}
    if previous is not None:
        for category in previous["categories"]:
            previous_by_name[category["name"]] = category
    categories: list[dict[str, Any]] = []
    used_ids: set[int] = set()
    for index, category in enumerate(raw):
        if not isinstance(category, Mapping):
            raise DevDBError("category must be an object")
        name = _label_text(category.get("name")) or _label_text(category.get("title"))
        name = _required_text(name, "category name")
        prior = previous_by_name.get(name)
        allocated = False
        if "id" in category and category["id"] is not None:
            category_id = _positive_int(category["id"], "category id")
        elif prior is not None:
            category_id = int(prior["id"])
        else:
            category_id = _fresh_id(used_ids, [item["id"] for item in categories])
            allocated = True
        if not allocated and category_id in used_ids:
            raise DevDBError(f"duplicate category id {category_id}")
        used_ids.add(category_id)
        lists = _compile_lists(category, prior)
        _merge_goal_shells(lists, category.get("goals"), prior)
        categories.append(
            {
                "id": category_id,
                "name": name,
                "rank": _positive_int(category.get("rank", index + 1), "category rank"),
                "plan": category.get("plan") if isinstance(category.get("plan"), str) else "",
                "by": _by(category.get("by")),
                "version": 1 if prior is None else int(prior["version"]) + 1,
                "goals": [item["name"] for item in lists],
                "lists": lists,
            }
        )
    categories.sort(key=lambda item: (item["rank"], item["id"]))
    return categories


def _compile_lists(category: Mapping[str, Any], prior: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    raw = category.get("lists")
    if raw is None:
        raw = []
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise DevDBError("lists must be a list")
    prior_by_name = {}
    if prior is not None:
        for item in prior.get("lists") or []:
            prior_by_name[item["name"]] = item
    lists: list[dict[str, Any]] = []
    used: set[int] = set()
    for index, task_list in enumerate(raw):
        if not isinstance(task_list, Mapping):
            raise DevDBError("list must be an object")
        name = _label_text(task_list.get("name")) or _label_text(task_list.get("title"))
        name = _required_text(name, "list name")
        previous = prior_by_name.get(name)
        allocated = False
        if "id" in task_list and task_list["id"] is not None:
            list_id = _positive_int(task_list["id"], "list id")
        elif previous is not None:
            list_id = int(previous["id"])
        else:
            list_id = _fresh_id(used, [item["id"] for item in lists])
            allocated = True
        if not allocated and list_id in used:
            raise DevDBError(f"duplicate list id {list_id}")
        used.add(list_id)
        lists.append(
            {
                "id": list_id,
                "name": name,
                "rank": _positive_int(task_list.get("rank", index + 1), "list rank"),
                "by": _by(task_list.get("by")),
                "version": 1 if previous is None else int(previous["version"]) + 1,
            }
        )
    lists.sort(key=lambda item: (item["rank"], item["id"]))
    return lists


def _merge_goal_shells(
    lists: list[dict[str, Any]],
    goals: Any,
    prior: Mapping[str, Any] | None,
) -> None:
    """Add goal names or goal objects that are not already lists."""

    if goals is None:
        return
    if isinstance(goals, (str, bytes)) or not isinstance(goals, Sequence):
        raise DevDBError("goals must be a list")
    prior_by_name: dict[str, Mapping[str, Any]] = {}
    if prior is not None:
        for item in list(prior.get("lists") or []) + [
            item for item in prior.get("goals") or [] if isinstance(item, Mapping)
        ]:
            if isinstance(item, Mapping) and isinstance(item.get("name"), str):
                prior_by_name[item["name"]] = item
    for index, goal in enumerate(goals):
        if isinstance(goal, str):
            name = _required_text(goal, "goal")
            rank: object = len(lists) + 1
            actor = None
            given_id = None
        elif isinstance(goal, Mapping):
            name = _required_text(_label_text(goal.get("name")) or _label_text(goal.get("title")), "goal")
            rank = goal.get("rank", index + 1)
            actor = goal.get("by")
            given_id = goal.get("id")
        else:
            raise DevDBError("goal must be a name or an object")
        if any(item["name"] == name for item in lists):
            continue
        previous = prior_by_name.get(name)
        if given_id is not None:
            list_id = _positive_int(given_id, "goal id")
        elif previous is not None and previous.get("id") is not None:
            list_id = int(previous["id"])
        else:
            list_id = _fresh_id({int(item["id"]) for item in lists}, [int(item["id"]) for item in lists])
        if any(int(item["id"]) == list_id for item in lists):
            raise DevDBError(f"duplicate goal id {list_id}")
        lists.append(
            {
                "id": list_id,
                "name": name,
                "rank": _positive_int(rank, "goal rank"),
                "by": _by(actor),
                "version": 1 if previous is None else int(previous.get("version") or 0) + 1,
            }
        )


def _task_groups(category: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    lists = [item for item in category.get("lists") or [] if isinstance(item, Mapping)]
    goals = [item for item in category.get("goals") or [] if isinstance(item, Mapping)]
    if any(isinstance(item.get("tasks"), list) and item.get("tasks") for item in lists):
        return lists
    if goals:
        return goals
    return lists


def _group_name(task_list: Mapping[str, Any]) -> str:
    return _label_text(task_list.get("name")) or _label_text(task_list.get("title")) or ""


def _compile_nested_tasks(
    body: Mapping[str, Any],
    categories: list[dict[str, Any]],
    previous: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    raw_categories = body.get("categories") or []
    drafted: list[tuple[Mapping[str, Any], int | None, int | None]] = []
    if isinstance(raw_categories, list):
        for category in raw_categories:
            if not isinstance(category, Mapping):
                continue
            match = next((item for item in categories if item["name"] == category.get("name")), None)
            if match is None:
                continue
            groups = _task_groups(category)
            for task_list in groups:
                listed = next((item for item in match["lists"] if item["name"] == _group_name(task_list)), None)
                if listed is None:
                    continue
                for task in task_list.get("tasks") or []:
                    drafted.append((task, int(match["id"]), int(listed["id"])))
            for task in category.get("tasks") or []:
                if isinstance(task, Mapping):
                    drafted.append((task, int(match["id"]), None))
    tasks = _materialize(drafted, [])
    if previous is not None:
        keys = {task.get("key") for task in tasks}
        ids = {int(task["id"]) for task in tasks}
        for old in previous["tasks"]:
            if not old.get("source_note"):
                continue
            if int(old["id"]) in ids or (old.get("key") and old["key"] in keys):
                continue
            tasks.append(dict(old))
    for task in tasks:
        _apply_names({"categories": categories}, task)
    return tasks


def _compile_flat_tasks(raw: Sequence[Any], categories: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(raw, (str, bytes)):
        raise DevDBError("tasks must be a list")
    known_categories = {int(item["id"]): item for item in categories}
    known_lists = {
        int(task_list["id"]): (category, task_list)
        for category in categories
        for task_list in category["lists"]
    }
    tasks = []
    used: set[int] = set()
    for raw_task in raw:
        if not isinstance(raw_task, Mapping):
            raise DevDBError("task must be an object")
        supplied_id = raw_task.get("id") is not None
        task_id = (
            _positive_int(raw_task.get("id"), "task id")
            if supplied_id
            else _fresh_id(used, list(used))
        )
        if supplied_id and task_id in used:
            raise DevDBError(f"duplicate task id {task_id}")
        task = _task_record(
            raw_task,
            task_id=task_id,
            parent_id=_optional_positive(raw_task.get("parent_id"), "parent_id"),
            category_id=_optional_positive(raw_task.get("category_id"), "category_id"),
            list_id=_optional_positive(raw_task.get("list_id") or raw_task.get("goal_id"), "goal_id"),
            source_note=raw_task.get("source_note") if isinstance(raw_task.get("source_note"), str) else None,
            depends_on=_flat_depends(raw_task.get("depends_on")),
        )
        task["steps"] = raw_task.get("steps") or []
        if task_id not in used:
            used.add(task_id)
        if task["category_id"] is not None and int(task["category_id"]) in known_categories:
            task["category"] = known_categories[int(task["category_id"])]["name"]
        if task["goal_id"] is not None and int(task["goal_id"]) in known_lists:
            category, task_list = known_lists[int(task["goal_id"])]
            task["list"] = task_list["name"]
            task["list_id"] = int(task_list["id"])
            if task["category_id"] is None:
                task["category_id"] = int(category["id"])
                task["category"] = category["name"]
        tasks.append(task)
    _absorb_steps(tasks, categories)
    for task in tasks:
        _apply_names({"categories": categories}, task)
    return tasks


def _compile_notes(raw: Sequence[Any]) -> list[dict[str, Any]]:
    if isinstance(raw, (str, bytes)):
        raise DevDBError("notes must be a list")
    notes = []
    for note in raw:
        if not isinstance(note, Mapping):
            raise DevDBError("note must be an object")
        notes.append(
            {
                "id": _token(note.get("id"), "note id"),
                "version": _positive_int(note.get("version", 1), "note version"),
                "kind": _dump_kind(note.get("kind", "Dump")),
                "text": _required_text(note.get("text"), "text"),
                "by": _by(note.get("by")),
                "created": note.get("created") if isinstance(note.get("created"), str) else _now(),
                "cat": note.get("cat"),
            }
        )
    return notes


def _compile_plan_items(intake_id: str, raw: Sequence[Any]) -> list[dict[str, Any]]:
    if isinstance(raw, (str, bytes)):
        raise DevDBError("plan_items must be a list")
    items = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise DevDBError("plan item must be an object")
        items.append(_plan_item(intake_id, _positive_int(item.get("id"), "plan item id"), item, version=_positive_int(item.get("version", 1), "plan item version")))
    return items


def _materialize(
    drafted: list[tuple[Mapping[str, Any], int | None, int | None]],
    existing: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Flatten nested steps into the same task records the planner reads."""

    flat: list[dict[str, Any]] = []
    pending: list[tuple[dict[str, Any], Any]] = []
    keys: dict[str, int] = {}
    for task in existing:
        if task.get("key"):
            keys[str(task["key"])] = int(task["id"])
    used = {int(task["id"]) for task in existing}

    def walk(raw: Mapping[str, Any], parent_id: int | None, category_id: int | None, list_id: int | None, source_note: str | None) -> None:
        task_id = _fresh_id(used, list(used))
        used.add(task_id)
        note = raw.get("source_note", source_note)
        if note is not None and not isinstance(note, str):
            raise DevDBError("source_note must be a string or null")
        record = _task_record(
            raw,
            task_id=task_id,
            parent_id=parent_id,
            category_id=category_id,
            list_id=list_id,
            source_note=note,
            depends_on=[],
        )
        key = raw.get("key")
        if isinstance(key, str) and key.strip():
            key = key.strip()
            if key in keys:
                raise DevDBError(f"duplicate task key {key}")
            keys[key] = task_id
            record["key"] = key
        flat.append(record)
        pending.append((record, raw.get("depends_on")))
        steps = raw.get("steps") or []
        if isinstance(steps, (str, bytes)) or not isinstance(steps, Sequence):
            raise DevDBError("steps must be a list")
        for step in steps:
            if not isinstance(step, Mapping):
                raise DevDBError("step must be an object")
            walk(step, task_id, category_id, list_id, note)

    for raw, category_id, list_id in drafted:
        if not isinstance(raw, Mapping):
            raise DevDBError("task must be an object")
        walk(raw, None, category_id, list_id, raw.get("source_note") if isinstance(raw.get("source_note"), str) else None)
    for record, depends in pending:
        record["depends_on"] = list(_resolve_depends(depends, keys))
    return flat


def _append_tasks(
    doc: dict[str, Any],
    tasks: Sequence[Mapping[str, Any]],
    *,
    category_id: int | None,
    list_id: int | None,
    source_note: str | None,
) -> list[dict[str, Any]]:
    drafted = []
    for raw in tasks:
        if not isinstance(raw, Mapping):
            raise DevDBError("task must be an object")
        drafted.append((raw, category_id, list_id))
    # Existing keys must resolve, and new tasks are appended.
    existing = list(doc["tasks"])
    added = _materialize(drafted, existing)
    for task in added:
        if source_note is not None:
            task["source_note"] = source_note
        _apply_names(doc, task)
    # _materialize assigns fresh ids ignoring existing ids when `used` starts
    # from existing. It also resolves depends_on against existing keys.
    # Re-run depends for new tasks only: _materialize already did, including existing keys.
    doc["tasks"].extend(added)
    return added


def _task_record(
    raw: Mapping[str, Any],
    *,
    task_id: int,
    parent_id: int | None,
    category_id: int | None,
    list_id: int | None,
    source_note: str | None,
    depends_on: list[int],
) -> dict[str, Any]:
    title = _required_text(_label_text(raw.get("title")) or _label_text(raw.get("name")), "title")
    task_type = raw.get("type") or ("wait" if _is_wait(raw.get("kind")) else "work")
    if not isinstance(task_type, str) or task_type not in _TASK_TYPES:
        raise DevDBError("type must be planning, work, sprint, recurring, habit-reserved, or wait")
    kind = _kind(raw.get("kind"))
    if task_type == "wait":
        kind = "wait"
    recur = raw.get("recur", raw.get("recur_text"))
    record = {
        "id": task_id,
        "version": _positive_int(raw.get("version", 1), "task version"),
        "title": title,
        "type": task_type,
        "by": _by(raw.get("by")),
        "category_id": category_id,
        "goal_id": list_id,
        "list_id": list_id,
        "parent_id": parent_id,
        "key": raw.get("key").strip() if isinstance(raw.get("key"), str) and raw.get("key").strip() else None,
        "est_minutes": _optional_nonneg(raw.get("est_minutes"), "est_minutes"),
        "est_source": _optional_text(raw.get("est_source"), "est_source"),
        "sprint_days": _optional_positive(raw.get("sprint_days"), "sprint_days"),
        "recur": _optional_text(recur, "recur"),
        "recur_rule": _recur_rule(raw.get("recur_rule")),
        "kind": kind,
        "wait_days": _optional_positive(raw.get("wait_days"), "wait_days"),
        "plan_later": _flag(raw.get("plan_later", False), "plan_later"),
        "accepted": _accepted(raw.get("accepted", True)),
        "rejected_steps": _string_list(raw.get("rejected_steps") or [], "rejected_steps"),
        "session_hours": _optional_session_hours(raw.get("session_hours")),
        "span_days": _optional_span_days(raw.get("span_days")),
        "wait_for": _optional_text(raw.get("wait_for"), "wait_for"),
        "depends_on": list(depends_on),
        "wait_text": _optional_text(raw.get("wait_text"), "wait_text"),
        "goal_rank": _optional_positive(raw.get("goal_rank"), "goal_rank"),
        "cost_items": _object_list(raw.get("cost_items", []), "cost_items"),
        "refs": _string_list(raw.get("refs", []), "refs"),
        "source_note": source_note,
        "done": raw.get("done") is True,
        "notes": raw.get("notes") if isinstance(raw.get("notes"), str) else "",
        "category": raw.get("category") if isinstance(raw.get("category"), str) else None,
        "list": raw.get("list") if isinstance(raw.get("list"), str) else None,
    }
    _apply_input_estimates(record, raw)
    return record


def _flat_depends(value: Any) -> list[int]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise DevDBError("depends_on must be a list of task keys or ids")
    found: list[int] = []
    for item in value:
        if isinstance(item, bool) or isinstance(item, str):
            continue
        if isinstance(item, int):
            if item not in found:
                found.append(item)
            continue
        raise DevDBError("depends_on must be a list of task keys or ids")
    return found


def _absorb_steps(tasks: list[dict[str, Any]], categories: list[dict[str, Any]]) -> None:
    """Pull nested ``steps`` into the flat task list when they are not already there."""

    del categories
    seen = {int(task["id"]) for task in tasks}
    keys = {str(task["key"]): int(task["id"]) for task in tasks if task.get("key")}
    extra: list[dict[str, Any]] = []
    for task in tasks:
        raw_steps = task.pop("steps", None) or []
        if isinstance(raw_steps, (str, bytes)) or not isinstance(raw_steps, Sequence):
            raise DevDBError("steps must be a list")
        for step in raw_steps:
            if not isinstance(step, Mapping):
                raise DevDBError("step must be an object")
            if step.get("id") is not None and int(step["id"]) in seen:
                continue
            step_id = (
                _positive_int(step.get("id"), "task id")
                if step.get("id") is not None
                else _fresh_id(seen, list(seen))
            )
            if step_id in seen:
                continue
            seen.add(step_id)
            record = _task_record(
                step,
                task_id=step_id,
                parent_id=int(task["id"]),
                category_id=task.get("category_id"),
                list_id=task.get("goal_id"),
                source_note=task.get("source_note") if isinstance(task.get("source_note"), str) else None,
                depends_on=list(_resolve_depends(step.get("depends_on"), keys)),
            )
            key = record.get("key")
            if isinstance(key, str):
                if key in keys:
                    raise DevDBError(f"duplicate task key {key}")
                keys[key] = step_id
            extra.append(record)
    tasks.extend(extra)


def _apply_input_estimates(record: dict[str, Any], raw: Mapping[str, Any]) -> None:
    minutes = record.get("est_minutes")
    if minutes is None and "minutes" in raw and raw.get("minutes") is not None:
        minutes = _optional_nonneg(raw.get("minutes"), "minutes")
    if minutes is None and raw.get("hours") is not None and "minutes" not in raw:
        hours = raw.get("hours")
        if isinstance(hours, bool) or not isinstance(hours, (int, float)):
            raise DevDBError("hours must be a number")
        minutes = max(0, int(round(float(hours) * 60)))
    record["est_minutes"] = minutes
    if minutes is not None:
        record["minutes"] = minutes
    cost = None
    if "cost" in raw and raw.get("cost") is not None:
        cost = _optional_nonneg(raw.get("cost"), "cost")
    elif "cost_cents" in raw and raw.get("cost_cents") is not None:
        cost = _optional_nonneg(raw.get("cost_cents"), "cost_cents")
    if cost is None:
        total = 0
        found = False
        for item in record.get("cost_items") or []:
            if isinstance(item, dict) and type(item.get("amount")) is int and item["amount"] >= 0:
                total += item["amount"]
                found = True
        if found:
            cost = total
    if cost is not None:
        record["cost"] = cost


def _apply_names(doc: Mapping[str, Any], task: dict[str, Any]) -> None:
    for category in doc["categories"]:
        if task.get("category_id") is not None and int(category["id"]) == int(task["category_id"]):
            task["category"] = category["name"]
        for task_list in category["lists"]:
            if task.get("goal_id") is not None and int(task_list["id"]) == int(task["goal_id"]):
                task["list"] = task_list["name"]
                task["list_id"] = int(task_list["id"])
                if task.get("category_id") is None:
                    task["category_id"] = int(category["id"])
                    task["category"] = category["name"]


def _ensure_list_record(
    doc: dict[str, Any],
    category_name: str,
    list_name: str,
    *,
    category_rank: int,
    list_rank: int,
    plan: str,
) -> None:
    category = next((item for item in doc["categories"] if item["name"] == category_name), None)
    if category is None:
        category = {
            "id": _fresh_id(set(), [int(item["id"]) for item in doc["categories"]]),
            "name": category_name,
            "rank": category_rank,
            "plan": plan,
            "by": "human",
            "version": 1,
            "goals": [],
            "lists": [],
        }
        doc["categories"].append(category)
    elif plan and not category.get("plan"):
        category["plan"] = plan
    if list_name not in category["goals"]:
        category["goals"].append(list_name)
    task_list = next((item for item in category["lists"] if item["name"] == list_name), None)
    if task_list is None:
        taken = [int(item["id"]) for cat in doc["categories"] for item in cat["lists"]]
        category["lists"].append(
            {
                "id": _fresh_id(set(taken), taken),
                "name": list_name,
                "rank": list_rank,
                "by": "human",
                "version": 1,
            }
        )


def _rank_int(value: object, field: str) -> int:
    if type(value) is not int:
        raise DevDBError(f"{field} must be an integer")
    return value


def _depends_ids(value: object) -> list[int]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)) or not isinstance(value, list):
        raise DevDBError("depends_on must be a list of task ids")
    found: list[int] = []
    for item in value:
        if type(item) is not int:
            raise DevDBError("depends_on must be a list of task ids")
        if item not in found:
            found.append(item)
    return found


def _plan_item(intake_id: str, item_id: int, raw: Mapping[str, Any], version: int = 1) -> dict[str, Any]:
    return {
        "id": item_id,
        "version": version,
        "intake_id": intake_id,
        "task_id": None if raw.get("task_id") is None else int(raw["task_id"]),
        "title": _required_text(raw.get("title"), "title"),
        "type": _required_text(raw.get("type"), "type"),
        "start": _day(raw.get("start"), "start"),
        "end": _day(raw.get("end"), "end"),
        "hours": raw.get("hours") if isinstance(raw.get("hours"), (int, float)) and not isinstance(raw.get("hours"), bool) else 0,
        "done": bool(raw.get("done")),
        "rank": None if raw.get("rank") is None else _positive_int(raw.get("rank"), "rank"),
        "notes": raw.get("notes") if isinstance(raw.get("notes"), str) else "",
        "wait": bool(raw.get("wait")),
        "category": raw.get("category") if isinstance(raw.get("category"), str) else "",
        "list": raw.get("list") if isinstance(raw.get("list"), str) else "",
        "source_note": raw.get("source_note") if isinstance(raw.get("source_note"), str) else None,
        "refs": _string_list(raw.get("refs", []), "refs"),
        "category_rank": _rank_int(raw.get("category_rank", 0), "category_rank"),
        "goal_rank": _rank_int(raw.get("goal_rank", 0), "goal_rank"),
        "depends_on": _depends_ids(raw.get("depends_on", [])),
        "by": _by(raw.get("by")),
    }


def _item_changes(fields: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {"start", "end", "done", "rank"}
    unknown = [key for key in fields if key not in allowed and key != "base_version"]
    if unknown:
        raise DevDBError("unknown plan item field: " + ", ".join(sorted(unknown)))
    changes: dict[str, Any] = {}
    if "start" in fields:
        changes["start"] = _day(fields["start"], "start")
    if "end" in fields:
        changes["end"] = _day(fields["end"], "end")
    if "done" in fields:
        if type(fields["done"]) is not bool:
            raise DevDBError("done must be true or false")
        changes["done"] = fields["done"]
    if "rank" in fields:
        changes["rank"] = _positive_int(fields["rank"], "rank")
    return changes


def _task_markdown(doc: Mapping[str, Any], task: Mapping[str, Any], tasks: Sequence[Mapping[str, Any]], depth: int) -> list[str]:
    heading = "###" if depth == 0 else "####"
    lines = [f"{heading} {task['title']}", ""]
    lines.append(f"- id: {task['id']}")
    lines.append(f"- type: {task['type']}")
    lines.append(f"- by: {task.get('by', 'human')}")
    if task.get("kind"):
        lines.append(f"- kind: {task['kind']}")
    if task.get("wait_days"):
        lines.append(f"- wait_days: {task['wait_days']}")
    if task.get("plan_later"):
        lines.append("- plan_later: true")
    if task.get("type") == "planning" or task.get("session_hours") is not None:
        hours = task.get("session_hours")
        lines.append(f"- session_hours: {1.5 if hours is None else hours}")
    if task.get("type") == "planning" or task.get("span_days") is not None:
        span = task.get("span_days")
        lines.append(f"- span_days: {5 if span is None else span}")
    if task.get("wait_for"):
        lines.append(f"- wait_for: {task['wait_for']}")
    if task.get("goal_rank"):
        lines.append(f"- goal_rank: {task['goal_rank']}")
    if task.get("recur"):
        lines.append(f"- recur_text: {task['recur']}")
    if task.get("recur_rule"):
        lines.append("- recur_rule: " + json.dumps(task["recur_rule"], ensure_ascii=False, sort_keys=True))
    if task.get("depends_on"):
        lines.append("- depends_on: " + ", ".join(str(item) for item in task["depends_on"]))
    if task.get("wait_text"):
        lines.append(f"- wait_text: {task['wait_text']}")
    if task.get("cost_items"):
        lines.append("- cost_items: " + json.dumps(task["cost_items"], ensure_ascii=False, sort_keys=True))
    if task.get("refs"):
        lines.append("- refs: " + ", ".join(str(item) for item in task["refs"]))
    if task.get("source_note"):
        lines.append(f"- source_note: {task['source_note']}")
    quoted: list[str] = []
    if isinstance(task.get("source_note"), str):
        quoted.append(task["source_note"])
    for ref in task.get("refs") or []:
        if ref not in quoted:
            quoted.append(ref)
    for note_id in quoted:
        note = next((item for item in doc["notes"] if item["id"] == note_id), None)
        if note is None:
            continue
        lines.extend(["", f"Source note `{note['id']}` ({note.get('by', 'human')}):", ""])
        for paragraph in str(note["text"]).splitlines() or [""]:
            lines.append(f"> {paragraph}")
    lines.append("")
    for child in tasks:
        if child.get("parent_id") == task["id"]:
            lines.extend(_task_markdown(doc, child, tasks, depth + 1))
    return lines


def _max_plan_id(db: DevDB) -> int:
    highest = 0
    for doc in db._docs(None):
        for item in doc["plan_items"]:
            highest = max(highest, int(item["id"]))
    return highest


def _delete_markdown_for(data_dir: Path, intake_id: str) -> None:
    root = data_dir / "grimoire" / "intake"
    if not root.is_dir():
        return
    marker = f"<!-- intake:{intake_id} "
    for path in root.glob("*.md"):
        try:
            head = path.read_text(encoding="utf-8")[:200]
        except OSError:
            continue
        if head.startswith(marker) or f"<!-- intake:{intake_id} " in head:
            path.unlink()


def _delete_stale_markdown(data_dir: Path, intake_id: str, keep: set[Path]) -> None:
    root = data_dir / "grimoire" / "intake"
    if not root.is_dir():
        return
    marker = f"<!-- intake:{intake_id} "
    for path in root.glob("*.md"):
        if path.resolve() in keep:
            continue
        try:
            head = path.read_text(encoding="utf-8")[:200]
        except OSError:
            continue
        if marker in head:
            path.unlink()


def _prune_history(directory: Path, kind: str, keep: int) -> None:
    files = sorted(
        path
        for path in directory.glob(f"{kind}-*.json")
        if path.is_file()
    )
    extra = files[:-keep] if keep > 0 else files
    # sorted name order is chronological for this stamp format, except
    # same-second suffixes sort after the unsuffixed file. Drop the oldest.
    if len(files) <= keep:
        return
    for path in files[: len(files) - keep]:
        path.unlink()
    del extra


def _load_file(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DevDBError(f"unreadable intake file {path.name}", status=500, code="internal_error") from exc
    if not isinstance(data, dict):
        raise DevDBError(f"intake file {path.name} is not an object", status=500, code="internal_error")
    _migrate_actor(data)
    return data


def _dumps(document: Any) -> bytes:
    return (
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _fresh_id(used: set[int], existing: list[int]) -> int:
    taken = set(used) | {int(item) for item in existing}
    number = 1
    while number in taken:
        number += 1
    used.add(number)
    return number


def _resolve_depends(value: Any, keys: Mapping[str, int]) -> tuple[int, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise DevDBError("depends_on must be a list of task keys or ids")
    found: list[int] = []
    for item in value:
        if isinstance(item, bool):
            raise DevDBError("depends_on must be a list of task keys or ids")
        if isinstance(item, int):
            resolved = item
        elif isinstance(item, str) and item.strip() in keys:
            resolved = keys[item.strip()]
        elif isinstance(item, str) and item.strip().isdigit():
            resolved = int(item.strip())
        else:
            raise DevDBError(f"depends_on unknown task {item!r}")
        if resolved not in found:
            found.append(resolved)
    return tuple(found)


def _token(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DevDBError(f"{field} is required")
    text = value.strip()
    if "/" in text or "\\" in text or "\x00" in text or len(text) > 128:
        raise DevDBError(f"{field} is not valid")
    return text


def _required_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DevDBError(f"{field} is required")
    return value.strip()


def _optional_text(value: object, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise DevDBError(f"{field} must be a string or null")
    text = value.strip()
    return text or None


def _optional_session_hours(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DevDBError("session_hours must be a number")
    if value <= 0:
        raise DevDBError("session_hours must be positive")
    return float(value)


def _optional_span_days(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int:
        raise DevDBError("span_days must be an integer")
    return value


def _positive_int(value: object, field: str) -> int:
    if type(value) is not int or value < 1:
        raise DevDBError(f"{field} must be an integer >= 1")
    return value


def _optional_positive(value: object, field: str) -> int | None:
    if value is None:
        return None
    return _positive_int(value, field)


def _optional_nonneg(value: object, field: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise DevDBError(f"{field} must be an integer >= 0")
    return value


def _flag(value: object, field: str) -> bool:
    if value is None or value is False:
        return False
    if value is True:
        return True
    if type(value) is int and value in (0, 1):
        return value == 1
    raise DevDBError(f"{field} must be true or false")


def _kind(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise DevDBError("kind must be 'wait' or null")
    text = value.strip().casefold()
    if not text:
        return None
    if text != "wait":
        raise DevDBError("kind must be 'wait' or null")
    return "wait"


def _is_wait(value: object) -> bool:
    return isinstance(value, str) and value.strip().casefold() == "wait"


def _dump_kind(value: object) -> str:
    if value is None:
        return "Dump"
    if not isinstance(value, str) or value.strip().casefold() != "dump":
        raise DevDBError("kind must be Dump")
    return "Dump"


def _by(value: object) -> str:
    if value is None or value == "human":
        return "human"
    if value == "agent":
        return "llm_written"
    if value not in _BY:
        raise DevDBError("by must be human, llm_written, or llm_formatted")
    return str(value)


def _accepted(value: object) -> bool:
    if value is None or value is True:
        return True
    if value is False:
        return False
    raise DevDBError("accepted must be true or false")


def _schedule_fields(body: Mapping[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
    from core.schedule_api import compile_schedule_fields

    return compile_schedule_fields(dict(body), previous)


def _migrate_actor(value: object) -> None:
    if isinstance(value, dict):
        if value.get("by") == "agent":
            value["by"] = "llm_written"
        for item in value.values():
            _migrate_actor(item)
    elif isinstance(value, list):
        for item in value:
            _migrate_actor(item)


def _helper(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise DevDBError("helper must be a string")
    return value


def _hours(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DevDBError("hours_per_week must be a number")
    if value < 0:
        raise DevDBError("hours_per_week must be >= 0")
    return float(value)


def _blocked(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, (bytes, bytearray)) or not isinstance(value, Sequence):
        raise DevDBError("blocked_dates must be a list")
    return [_day(item, "blocked_dates") for item in value]


def _day(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise DevDBError(f"{field} must be YYYY-MM-DD")
    text = value.strip()
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d")
    except ValueError as exc:
        raise DevDBError(f"{field} must be YYYY-MM-DD") from exc
    if parsed.strftime("%Y-%m-%d") != text:
        raise DevDBError(f"{field} must be YYYY-MM-DD")
    return text


def _object_list(value: object, field: str) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise DevDBError(f"{field} must be a list")
    items: list[Any] = []
    for item in value:
        if isinstance(item, Mapping):
            items.append({str(key): item[key] for key in item})
        else:
            items.append(item)
    return items


def _string_list(value: object, field: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise DevDBError(f"{field} must be a list")
    found: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise DevDBError(f"{field} must be a list of strings")
        found.append(item)
    return found


def _recur_rule(value: object) -> Any:
    if value is None:
        return None
    if isinstance(value, (Mapping, list)):
        return json.loads(json.dumps(value))
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise DevDBError("recur_rule must be JSON") from exc
    raise DevDBError("recur_rule must be an object, a JSON string, or null")


def _label_text(value: object) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        return text or None
    return None


def _goal_names(category: Mapping[str, Any]) -> list[str]:
    names: list[str] = []
    for goal in category.get("goals") or []:
        if isinstance(goal, str) and goal.strip():
            names.append(goal.strip())
        elif isinstance(goal, Mapping):
            name = _label_text(goal.get("name")) or _label_text(goal.get("title"))
            if name:
                names.append(name)
    if not names:
        for item in category.get("lists") or []:
            if isinstance(item, Mapping) and item.get("name"):
                names.append(str(item["name"]))
    return names


def _slug(name: str) -> str:
    cleaned = []
    dash = False
    for char in name.strip().casefold():
        if char.isalnum():
            cleaned.append(char)
            dash = False
        elif not dash:
            cleaned.append("-")
            dash = True
    return "".join(cleaned).strip("-")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _lock_for(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _locks[key] = lock
        return lock


if __name__ == "__main__":
    raise SystemExit(main())
