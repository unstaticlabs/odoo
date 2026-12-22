"""Live rooms: one shared document per canvas file, and its file in Git."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
from pathlib import Path, PurePosixPath

from pycrdt import (
    Awareness,
    Doc,
    YMessageType,
    YSyncMessageType,
    create_awareness_message,
    create_sync_message,
    create_update_message,
    handle_sync_message,
    read_message,
)

import canvas_doc

_logger = logging.getLogger("usl.knowledge.live")

MESSAGE_JSON = 100
SAVE_IDLE, SAVE_MAX = 0.8, 5.0
COMMIT_IDLE, COMMIT_MAX = 30.0, 300.0
FILE_POLL = 1.0
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


def json_message(payload: dict) -> bytes:
    return bytes([MESSAGE_JSON]) + json.dumps(payload, ensure_ascii=False).encode()


def write_atomic(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    temporary.write_bytes(content)
    os.replace(temporary, path)


class Client:
    def __init__(self, send, user: dict, *, can_write: bool) -> None:
        self.send, self.user, self.can_write = send, user, can_write
        self.awareness_ids: set[int] = set()
        self.queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=2000)


class Room:
    def __init__(self, store: Store, path: str) -> None:
        self.store, self.path = store, path
        self.file = store.resolve(path)
        self.state_file = store.state_root / (path.replace("/", "__") + ".state")
        self.doc = Doc()
        self.awareness = Awareness(self.doc)
        self.clients: set[Client] = set()
        self.base: dict = {"nodes": [], "edges": []}
        self.base_state = self.doc.get_update()
        self.epoch = secrets.token_hex(8)
        self.dirty_since: float | None = None
        self.changed_at = 0.0
        self.stamp: tuple | None = None
        self.authors: dict[str, dict] = {}
        self.problem: str | None = None
        self._load()
        self._subscription = self.doc.observe(self._on_change)

    # -- file ---------------------------------------------------------------

    def _file_stamp(self) -> tuple | None:
        try:
            stat = self.file.stat()
        except FileNotFoundError:
            return None
        return stat.st_mtime_ns, stat.st_size

    def _load(self) -> None:
        raw = self.file.read_text("utf-8") if self.file.exists() else ""
        self.stamp = self._file_stamp()
        data = canvas_doc.parse(raw)
        if self.state_file.exists():
            header, _, blob = self.state_file.read_bytes().partition(b"\n")
            saved = json.loads(header)
            base_state, state = blob[: saved["split"]], blob[saved["split"] :]
            self.epoch, self.base, self.base_state = saved["epoch"], saved["base"], base_state
            self.doc.apply_update(state)
            if data != self.base:
                canvas_doc.merge_file(self.doc, base_state, self.base, data)
                self.base = data
            self._write()
            return
        canvas_doc.fill(self.doc, data)
        self.base, self.base_state = data, self.doc.get_update()

    def _keep_state(self) -> None:
        header = {"epoch": self.epoch, "base": self.base, "split": len(self.base_state)}
        write_atomic(self.state_file, json.dumps(header, ensure_ascii=False).encode() + b"\n" + self.base_state + self.doc.get_update())

    def read_outside_edits(self) -> None:
        stamp = self._file_stamp()
        if stamp is None or stamp == self.stamp:
            return
        try:
            data = canvas_doc.parse(self.file.read_text("utf-8"))
        except ValueError as error:
            # Never overwrite a file we cannot read: stop saving and say so.
            self.problem = f"unreadable: {error}"
            self.broadcast(json_message({"type": "status", "saved": False, "problem": "unreadable"}))
            self.stamp = stamp
            return
        self.problem, self.stamp = None, stamp
        if data == self.base:
            return
        canvas_doc.merge_file(self.doc, self.base_state, self.base, data)
        self.base = data
        # Write at once: the next outside edit is compared with a file that says
        # exactly what the document says.
        self._write()

    def _write(self) -> bool:
        data = canvas_doc.export(self.doc, self.base)
        changed = data != self.base
        if changed:
            write_atomic(self.file, canvas_doc.serialize(data).encode())
            self.stamp = self._file_stamp()
        self.base, self.base_state, self.dirty_since = data, self.doc.get_update(), None
        self._keep_state()
        if changed or self.authors:
            self.store.to_commit(self)
        self.broadcast(json_message({"type": "status", "saved": True}))
        return changed

    def save(self) -> bool:
        self.read_outside_edits()
        return False if self.problem else self._write()

    def save_due(self) -> bool:
        if self.dirty_since is None:
            return False
        now = time.monotonic()
        return now - self.changed_at >= SAVE_IDLE or now - self.dirty_since >= SAVE_MAX

    # -- live ---------------------------------------------------------------

    def _on_change(self, event) -> None:
        self.changed_at = time.monotonic()
        self.dirty_since = self.dirty_since or self.changed_at
        if event.update != b"\x00\x00":
            self.broadcast(create_update_message(event.update))

    def broadcast(self, message: bytes) -> None:
        for client in list(self.clients):
            self.post(client, message)

    def post(self, client: Client, message: bytes) -> None:
        try:
            client.queue.put_nowait(message)
        except asyncio.QueueFull:
            # Too slow to follow: drop it, it resynchronises when it reconnects.
            self.clients.discard(client)
            client.queue = asyncio.Queue()
            client.queue.put_nowait(b"")

    def join(self, client: Client) -> None:
        self.clients.add(client)
        hello = {"type": "hello", "epoch": self.epoch, "canWrite": client.can_write, "saved": self.dirty_since is None}
        self.post(client, json_message(hello))
        self.post(client, create_sync_message(self.doc))
        present = [i for other in self.clients for i in other.awareness_ids]
        if present:
            self.post(client, create_awareness_message(self.awareness.encode_awareness_update(present)))

    def leave(self, client: Client) -> None:
        self.clients.discard(client)
        gone = [i for i in client.awareness_ids if i in self.awareness.states]
        if gone:
            self.awareness.remove_awareness_states(gone, "left")
            self.broadcast(create_awareness_message(self.awareness.encode_awareness_update(gone)))

    def receive(self, client: Client, message: bytes) -> None:
        kind = message[0]
        if kind == YMessageType.SYNC:
            writes = message[1] in (YSyncMessageType.SYNC_STEP2, YSyncMessageType.SYNC_UPDATE)
            if writes and not client.can_write:
                return
            reply = handle_sync_message(message[1:], self.doc)
            if reply is not None:
                self.post(client, reply)
            if writes:
                self.authors[client.user["login"]] = client.user
        elif kind == YMessageType.AWARENESS:
            before = {i: self.awareness.meta.get(i, {}).get("clock") for i in self.awareness.meta}
            self.awareness.apply_awareness_update(read_message(message[1:]), client)
            client.awareness_ids |= {i for i, meta in self.awareness.meta.items() if before.get(i) != meta.get("clock")}
            for other in self.clients:
                if other is not client:
                    self.post(other, message)

    def dragging(self, node_ids: set[str]) -> bool:
        return any(node_ids & set((state or {}).get("drag") or {}) for state in self.awareness.states.values())


class Store:
    """Every canvas below one Git checkout."""

    def __init__(self, root: Path, state_root: Path) -> None:
        self.root, self.state_root = root.resolve(), state_root
        self.rooms: dict[str, Room] = {}
        self.pending: dict[str, dict] = {}
        self.git_lock = asyncio.Lock()

    def resolve(self, path: str, suffixes=(".canvas",)) -> Path:
        pure = PurePosixPath(path)
        if pure.is_absolute() or any(part.startswith(".") for part in pure.parts) or pure.suffix.lower() not in suffixes:
            raise ValueError("Unexpected path")
        target = (self.root / pure).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError("Unexpected path")
        return target

    def room(self, path: str) -> Room:
        if path not in self.rooms:
            self.rooms[path] = Room(self, path)
        return self.rooms[path]

    def to_commit(self, room: Room, extra: str | None = None) -> None:
        now = time.monotonic()
        entry = self.pending.setdefault(room.path, {"since": now, "authors": {}, "paths": set()})
        entry["last"] = now
        entry["authors"].update(room.authors)
        entry["paths"].add(extra or room.path)
        room.authors = {}

    async def prepare(self) -> None:
        """Start the Git folder of a new server."""
        self.root.mkdir(parents=True, exist_ok=True)
        if not (self.root / ".git").exists():
            await self.git("init", "--quiet", "--initial-branch=main")

    async def git(self, *arguments: str) -> str:
        process = await asyncio.create_subprocess_exec(
            "git", "-C", str(self.root), *arguments, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        out, error = await process.communicate()
        if process.returncode:
            raise RuntimeError(error.decode()[-400:])
        return out.decode()

    async def commit(self, path: str) -> None:
        entry = self.pending.pop(path)
        authors = list(entry["authors"].values()) or [{"name": "USL Knowledge", "login": "knowledge@localhost"}]

        def identity(user):
            clean = [str(user[key]).translate({ord(c): None for c in "<>\n\r"}) for key in ("name", "login")]
            return f"{clean[0]} <{clean[1]}>"

        body = "\n".join(f"Co-authored-by: {identity(user)}" for user in authors[1:])
        message = f"docs: update {path}" + (f"\n\n{body}" if body else "")
        try:
            async with self.git_lock:
                await self.git("add", "--", *sorted(entry["paths"]))
                if await self.git("diff", "--cached", "--name-only", "--", *sorted(entry["paths"])):
                    await self.git("commit", "--quiet", "--author", identity(authors[0]), "-m", message, "--", *sorted(entry["paths"]))
        except (RuntimeError, OSError):
            _logger.exception("Commit of %s failed, it stays queued", path)
            retry = self.pending.setdefault(path, entry)
            retry["paths"] |= entry["paths"]
            retry["last"] = time.monotonic()

    async def run(self) -> None:
        """Save, read outside edits and commit, for every open canvas."""
        polled = 0.0
        while True:
            await asyncio.sleep(0.2)
            now = time.monotonic()
            poll, polled = (True, now) if now - polled >= FILE_POLL else (False, polled)
            for path, room in list(self.rooms.items()):
                try:
                    if poll:
                        room.read_outside_edits()
                    if room.save_due():
                        room.save()
                    if not room.clients and room.dirty_since is None and now - room.changed_at > 60:
                        del self.rooms[path]
                except Exception:
                    _logger.exception("Canvas %s could not be saved", path)
            for path, entry in list(self.pending.items()):
                if now - entry["last"] >= COMMIT_IDLE or now - entry["since"] >= COMMIT_MAX:
                    await self.commit(path)

    async def close(self) -> None:
        for room in self.rooms.values():
            if room.dirty_since is not None:
                room.save()
        for path in list(self.pending):
            await self.commit(path)

    async def follow(self, path: str, model: str, record_id: int, field: str | None, value) -> list[str]:
        """Apply a change made in Odoo to one canvas.

        Without a field the card stays where it is and only shows its new data.
        """
        room = self.room(path)
        refresh = json_message({"type": "records", "refs": [[model, record_id]]})
        if not field:
            room.broadcast(refresh)
            return []
        cards = {node["id"] for node in canvas_doc.record_nodes(canvas_doc.export(room.doc), model, record_id)}
        # Someone holding the card keeps it: their drop decides.
        for _ in range(50):
            if not room.dragging(cards):
                break
            await asyncio.sleep(0.2)
        moved = canvas_doc.follow_record(room.doc, model, record_id, field, value)
        room.broadcast(refresh)
        return moved
