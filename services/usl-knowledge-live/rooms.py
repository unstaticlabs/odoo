"""Live rooms: one shared document per canvas or note, and its file in Git.

Nothing a person wrote may be lost. An editor keeps each change on its device
until this service says it is on disk; a card deleted while someone else changes
it comes back; and every change goes to a journal, so `history.py` can show a
file as it was at any moment, also between two Git versions.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import glob
import hashlib
import itertools
import json
import logging
import os
import re
import secrets
import signal
import struct
import time
import unicodedata
from pathlib import Path, PurePosixPath
from urllib.parse import quote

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
import note_doc

_logger = logging.getLogger("usl.knowledge.live")

MESSAGE_JSON = 100
CLOSE_EXPIRED, CLOSE_AGAIN = 4401, 4409
# How long a pass of Odoo lasts, and how long Odoo may go on giving passes for the old
# place of a file that moved: until its own transaction ends.
PASS, MOVING = 15 * 60, 15
MOVES = 5000
# How long a move waits for a synchronisation, in seconds: Odoo does not wait for ever.
LOCKED = 10
SAVE_IDLE, SAVE_MAX = 0.8, 5.0
COMMIT_IDLE, COMMIT_MAX = 30.0, 300.0
FILE_POLL = 1.0
STALE_LOCK = 60.0
VERSIONS = 100
# How each kind of file becomes a shared document, and a file again.
KINDS = {".canvas": canvas_doc, ".md": note_doc}
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


def kind_of(path: str):
    return KINDS[PurePosixPath(path).suffix.lower()]


def is_note(path: str) -> bool:
    return PurePosixPath(path).suffix == ".md"


def json_message(payload: dict) -> bytes:
    return bytes([MESSAGE_JSON]) + json.dumps(payload, ensure_ascii=False).encode()


def write_atomic(path: Path, content: bytes, *, unless=lambda: False) -> bool:
    """Replace a file in one step, and return only once it is on the disk.

    `unless` is asked last: it stops the write of a file someone just changed.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    try:
        with temporary.open("wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        if unless():
            temporary.unlink()
            return False
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    sync_folder(path.parent)
    return True


def plain_name(name: str) -> str:
    """The same for two names that some disks take for one."""
    return unicodedata.normalize("NFC", name).casefold()


def sync_folder(path: Path) -> None:
    folder = os.open(path, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def identity(user: dict) -> str:
    """Name somebody as Git does."""
    clean = [str(user[key]).translate({ord(c): None for c in "<>\n\r"}) for key in ("name", "login")]
    return f"{clean[0]} <{clean[1]}>"


SERVICE = {"name": "USL Knowledge", "login": "knowledge@localhost"}


def git_id(content: bytes, like: str) -> str:
    """The name Git gives to a content, as long as this other one."""
    digest = hashlib.sha1 if len(like) == 40 else hashlib.sha256
    return digest(b"blob %d\0" % len(content) + content).hexdigest()


def state_name(path: str) -> str:
    """Name the state files of a canvas or a note; two of them never share one."""
    return path.replace("%", "%25").replace("/", "%2F")


class Conflict(ValueError):
    """A file cannot move: `exists`, `unknown` or `name`."""


class GitError(RuntimeError):
    def __init__(self, code: int, said: str) -> None:
        super().__init__(said)
        self.code = code


class Journal:
    """Every change of one document, in order: one file a month, never rewritten."""

    HEAD = struct.Struct(">d?I")

    def __init__(self, path: Path) -> None:
        self.path = path

    def add(self, update: bytes, *, whole: bool = False) -> None:
        """Append a change, or the whole document when a file or a history starts."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        record, start = self.HEAD.pack(time.time(), whole, len(update)) + update, self.size()
        with self.path.open("ab", buffering=0) as file:
            try:
                if file.write(record) < len(record):
                    raise OSError(errno.ENOSPC, "Only a part of the change was written")
            except OSError:
                # Nothing after a half-written change could be read.
                file.truncate(start)
                raise

    def read(self, start: int = 0):
        """Yield (time, whole, update); a last record cut by a crash is left out."""
        with contextlib.suppress(FileNotFoundError), self.path.open("rb") as file:
            file.seek(start)
            while len(head := file.read(self.HEAD.size)) == self.HEAD.size:
                moment, whole, size = self.HEAD.unpack(head)
                update = file.read(size)
                if len(update) < size:
                    return
                yield moment, whole, update

    def repair(self, start: int = 0) -> None:
        """Cut a half-written last record: what follows it could not be read."""
        good = start + sum(self.HEAD.size + len(update) for _moment, _whole, update in self.read(start))
        if good < self.size():
            os.truncate(self.path, good)

    def replay(self, doc: Doc, start: int = 0) -> None:
        """Bring a document up to date. A damaged journal is set aside, whole."""
        self.repair(start)
        try:
            for _moment, _whole, update in self.read(start):
                doc.apply_update(update)
        except ValueError:
            aside = self.path.with_name(f"{self.path.name}.unreadable-{time.time_ns()}")
            _logger.exception("A change cannot be read, its journal becomes %s", aside.name)
            os.replace(self.path, aside)

    def size(self) -> int:
        return self.path.stat().st_size if self.path.exists() else 0


def journals(state_root: Path, path: str) -> list[Journal]:
    """Every journal of a document, oldest first."""
    return [Journal(file) for file in sorted((state_root / "journal").glob(f"{glob.escape(state_name(path))}.????-??"))]


class Client:
    def __init__(self, send, user: dict, *, can_write: bool) -> None:
        self.send, self.user, self.can_write = send, user, can_write
        # Changes received on this connection: the editor forgets its own copy
        # of a change once this service says that many are on the disk.
        self.received = 0
        # Its file moved, or another one has its name.
        self.away = False
        self.deleting: dict[str, list] = {}
        self.awareness_ids: set[int] = set()
        self.queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=2000)


class Room:
    def __init__(self, store: Store, path: str) -> None:
        self.store, self.kind = store, kind_of(path)
        self._go(path)
        self.doc = Doc()
        self.awareness = Awareness(self.doc)
        self.clients: set[Client] = set()
        self.base: dict = self.kind.parse("")
        self.base_state = self.doc.get_update()
        self.epoch = secrets.token_hex(8)
        self.dirty_since: float | None = None
        self.changed_at = 0.0
        self.changes = 0
        self._files: tuple[int, set[str]] = (-1, set())
        self.stamp: tuple | None = None
        self.authors: dict[str, dict] = {}
        self.problem: str | None = None
        # The last version of the Git server that this document has.
        self.brought: str | None = None
        # The file no longer says what the document says: write it in any case.
        self.rewrite = False
        # The version from Git whose line breaks the file takes, the next time it is written.
        self.form: dict | None = None
        # The note was deleted: nothing is written until somebody changes it.
        self.gone = False
        # A version from Git is being merged: the document stays in memory.
        self.merging = False
        # The journal lacks something: it needs the whole document next.
        self.gap = False
        self.retry_at = 0.0
        # Runs while the version that a restored one replaces goes into Git.
        self.keeping: asyncio.Task | None = None
        # The latest notice of Odoo about each record that changed a zone's field.
        self.notices: dict[tuple, float] = {}
        # Whether the Git server has what the file says, as the pages know it, and that version of the file.
        self.in_git: bool | None = None
        self._version: tuple = (None, "")
        self._load()

    # -- file ---------------------------------------------------------------

    def _go(self, path: str) -> None:
        self.path, self.file, name = path, self.store.resolve(path), state_name(path)
        self.state_file = self.store.state_root / f"{name}.state"
        self.journal = Journal(self.store.state_root / "journal" / f"{name}.{time.strftime('%Y-%m')}")

    def move(self, path: str) -> None:
        """Go on at another place. The pages ask Odoo for a pass there, and send what is not confirmed."""
        self._go(path)
        self.gap = self.gap or not self.journal.size()
        try:
            self._keep_state()
        except OSError:
            _logger.exception("%s moved, but its state cannot be written yet", path)
            self.dirty_since = self.dirty_since or time.monotonic()
        self.send_away()

    def send_away(self) -> None:
        for client in list(self.clients):
            self.clients.discard(client)
            client.away = True
            self.post(client, CLOSE_EXPIRED)

    def _file_stamp(self) -> tuple | None:
        try:
            stat = self.file.stat()
        except FileNotFoundError:
            return None
        return stat.st_mtime_ns, stat.st_size

    def _load(self) -> None:
        known = self._load_state()
        if not known:
            self.stamp = self._file_stamp()
            try:
                data = self.kind.read(self.file.read_bytes().decode() if self.stamp else "")
            except ValueError as error:
                # It opens without a card, says so, and fills once the file is repaired.
                _logger.warning("The file of %s cannot be read: %s", self.path, error)
                data, self.problem = self.kind.parse(""), f"unreadable: {error}"
            self.kind.fill(self.doc, data)
            self.base, self.base_state = data, self.doc.get_update()
            self.journal.repair()
            self.gap = True
            # Obsidian shows a new note at once.
            self.rewrite = self.stamp is None and self.kind is note_doc
        if (gone := self.store.gone_file(self.path)).exists():
            if self.file.exists():
                gone.unlink()
            else:
                self.gone = True
        self._subscription = self.doc.observe(self._on_change)
        try:
            if known:
                self.read_outside_edits()
            if (known or self.rewrite) and not self.problem:
                self._write()
            else:
                # From the first visit on: an editor that lost the connection
                # merges its offline work best when it finds the same history again.
                self._keep_state()
        except OSError:
            # A full disk: the canvas opens, and the editors keep what they write.
            _logger.exception("%s is open but cannot be saved yet", self.path)
            self.dirty_since = time.monotonic()

    def _load_state(self) -> bool:
        """Resume the history of this canvas, with what a crash left unsaved."""
        if not self.state_file.exists():
            return False
        try:
            header, _, blob = self.state_file.read_bytes().partition(b"\n")
            saved = json.loads(header)
            base_state, state = blob[: saved["split"]], blob[saved["split"] :]
            written, offset = saved["journal"]
            Doc().apply_update(state)
        except Exception:
            # Editors replay the changes they still hold on a new history.
            _logger.exception("The state of %s cannot be read, its file starts a new history", self.path)
            os.replace(self.state_file, self.state_file.with_name(f"{self.state_file.name}.unreadable-{time.time_ns()}"))
            return False
        self.doc.apply_update(state)
        self.epoch, self.base, self.base_state = saved["epoch"], saved["base"], base_state
        self.brought = saved.get("brought")
        # By month: a file that moved had another name.
        written = written[-7:]
        for journal in journals(self.store.state_root, self.path):
            if (month := journal.path.name[-7:]) >= written:
                journal.replay(self.doc, offset if month == written else 0)
        self.gap = not self.journal.size()
        return True

    def _keep_state(self) -> None:
        if self.gap:
            self.journal.add(self.doc.get_update(), whole=True)
            self.gap = False
        header = {
            "epoch": self.epoch,
            "base": self.base,
            "split": len(self.base_state),
            "journal": [self.journal.path.name, self.journal.size()],
            "brought": self.brought,
        }
        write_atomic(self.state_file, json.dumps(header, ensure_ascii=False).encode() + b"\n" + self.base_state + self.doc.get_update())

    def _confirm(self) -> None:
        """Tell each editor how many of its changes are on the disk."""
        self.dirty_since = None
        for client in list(self.clients):
            self.confirm(client)

    def confirm(self, client: Client) -> None:
        self.post(client, json_message({"type": "status", "got": client.received, "problem": self._said()}))

    def _said(self) -> str | None:
        return "unreadable" if self.problem else "deleted" if self.gone else None

    def remove(self) -> None:
        """The file was deleted, with all that the document says: tell the pages that show it."""
        self.gone, self.stamp = True, None
        for client in list(self.clients):
            self.confirm(client)

    def _back(self) -> None:
        self.gone, self.rewrite = False, True
        self.store.gone_file(self.path).unlink(missing_ok=True)

    def read_outside_edits(self) -> None:
        stamp = self._file_stamp()
        if stamp is not None and stamp == self.stamp:
            return
        if self.gone:
            if stamp is None:
                return
            self._back()
            self.rewrite = False
        raw = self.file.read_bytes() if stamp else b""
        if not raw.strip() and self.kind.says(self.base):
            # Gone or emptied: a copy that stopped half-way, never a decision to
            # delete everything. It is written again from the document.
            if not self.rewrite:
                _logger.warning("The file of %s was missing or empty, it is written again", self.path)
            self.stamp, self.problem, self.rewrite = stamp, None, True
            self.dirty_since = self.dirty_since or time.monotonic()
            return
        if stamp is None:
            self.stamp = None
            return
        try:
            data = self.kind.parse(raw.decode())
            # Written by this service just before a crash: not an outside edit.
            ours = data == self.kind.export(self.doc, self.base)
            if data != self.base and not ours:
                self.kind.merge_file(self.doc, self.base_state, self.base, data)
        except Exception as error:
            # Never overwrite a file we cannot read, also when only one value in
            # it is odd. The document stays safe in the state file, and is
            # written once the file is repaired.
            _logger.exception("The file of %s cannot be read, it is left as it is", self.path)
            self.problem, self.stamp = f"unreadable: {error}", stamp
            self._keep_state()
            self._confirm()
            return
        was_unreadable, self.problem, self.stamp = self.problem, None, stamp
        if was_unreadable:
            self.dirty_since = self.dirty_since or time.monotonic()
        if data == self.base:
            return
        if ours:
            self.base, self.base_state = data, self.doc.get_update()
            return
        self.base = data
        self.store.to_commit(self)
        # Write at once: the next outside edit is compared with a file that says
        # exactly what the document says.
        self._write()

    def _write(self) -> bool:
        if self.gone:
            self._keep_state()
            self._confirm()
            return False
        data = self.kind.export(self.doc, self.form or self.base)
        changed = data != self.base or self.rewrite
        if changed:
            if not write_atomic(self.file, self.kind.serialize(data).encode(), unless=lambda: self._file_stamp() != self.stamp):
                # Another program saved it meanwhile: its work comes in first.
                return self.save()
            self.stamp, self.rewrite = self._file_stamp(), False
            self.store.wrote(self.path)
        self.form = None
        self.base, self.base_state = data, self.doc.get_update()
        self._keep_state()
        if changed or self.authors:
            self.store.to_commit(self)
        self._confirm()
        return changed

    def save(self) -> bool:
        if self.keeping and not self.merging:
            return False
        self.read_outside_edits()
        if self.problem:
            self._keep_state()
            self._confirm()
            return False
        return self._write()

    async def bring(self, old: str, new: str, version: str) -> None:
        """Merge what Git changed between two versions of the file.

        Raise ValueError when the new one cannot be read: Git keeps it, and people
        go on with theirs.
        """
        self.merging = True
        try:
            self.save()
            mine = self.kind.export(self.doc, self.base)
            if self.gone:
                # Somebody made a new one in Git, which says nothing of the deleted one.
                old = self.kind.serialize(mine)
            edit = await asyncio.to_thread(self.kind.replay_versions, self.doc.get_update(), mine, old, new)
            if self.gone:
                self._back()
            self.kind.take(self.doc, mine, edit)
            self.brought = version
            if self.kind is note_doc:
                self.form = note_doc.parse(new)
            if self.problem:
                # This version repairs the file; Git also keeps the one that could not be read.
                self.problem, self.rewrite, self.stamp = None, True, self._file_stamp()
            self.save()
        finally:
            self.merging = False

    def keep_version(self) -> None:
        """Have the document as it is now among its versions, before it says something else."""
        if self.keeping:
            return
        self.save()
        self.keeping = asyncio.create_task(self._keep())

    async def _keep(self) -> None:
        try:
            for pause in (0.2, 1, 3, 0):
                await self.store.commit(self.path)
                if self.path not in self.store.pending:
                    return
                await asyncio.sleep(pause)
        finally:
            self.keeping = None

    def save_due(self) -> bool:
        if self.dirty_since is None:
            return False
        now = time.monotonic()
        return now >= self.retry_at and (now - self.changed_at >= SAVE_IDLE or now - self.dirty_since >= SAVE_MAX)

    def tell_git(self) -> None:
        """Compare the file with the one that the Git server has, whatever brought it there."""
        folder = self.store.folder_of(self.path)
        said = None
        if self.store.leaves(folder):
            there = self.store.sent.get(folder, {}).get(str(PurePosixPath(self.path).relative_to(folder)))
            if there and self.stamp and self.stamp != self._version[0]:
                self._version = self.stamp, git_id(self.file.read_bytes(), there)
            said = bool(there and self.stamp) and self.dirty_since is None and self._version[1] == there
        if said != self.in_git:
            self.in_git = said
            self.broadcast(json_message({"type": "git", "has": said}))

    def files(self) -> set[str]:
        """The files its cards show. A page asks for its images all at once."""
        if self._files[0] != self.changes:
            self._files = self.changes, {node.get("file") for node in canvas_doc.export(self.doc)["nodes"]}
        return self._files[1]

    # -- live ---------------------------------------------------------------

    def _on_change(self, event) -> None:
        self.changed_at = time.monotonic()
        self.dirty_since = self.dirty_since or self.changed_at
        if event.update != b"\x00\x00":
            self.changes += 1
            if self.gone:
                self._back()
            try:
                self.journal.add(event.update)
            except OSError:
                # Not confirmed: the editors keep it until a save succeeds.
                self.gap = True
            self.broadcast(create_update_message(event.update))

    def broadcast(self, message: bytes) -> None:
        for client in list(self.clients):
            self.post(client, message)

    def post(self, client: Client, message: bytes | int) -> None:
        try:
            client.queue.put_nowait(message)
        except asyncio.QueueFull:
            # Too slow to follow: drop it, it resynchronises when it reconnects.
            self.clients.discard(client)
            client.queue = asyncio.Queue()
            client.queue.put_nowait(b"")

    def join(self, client: Client) -> None:
        self.clients.add(client)
        images = str(PurePosixPath(self.path).parent / "images")
        self.post(client, json_message({"type": "hello", "epoch": self.epoch, "canWrite": client.can_write, "images": images}))
        self.post(client, json_message({"type": "git", "has": self.in_git}))
        self.post(client, json_message({"type": "status", "got": 0, "problem": self._said()}))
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
        if client.away:
            # What it says now is not confirmed: it says it again when it is back.
            return
        kind = message[0]
        if kind == YMessageType.SYNC:
            writes = message[1] in (YSyncMessageType.SYNC_STEP2, YSyncMessageType.SYNC_UPDATE)
            if writes and not client.can_write:
                return
            deleting, client.deleting = (client.deleting, {}) if writes else ({}, client.deleting)
            before = self.changes
            reply = handle_sync_message(message[1:], self.doc)
            if reply is not None:
                self.post(client, reply)
            if writes:
                if self.changes > before:
                    # Who only opens a document wrote nothing in it.
                    self.authors[client.user["login"]] = client.user
                client.received += 1
                if deleting:
                    canvas_doc.revive(self.doc, canvas_doc.unseen(self.doc, deleting))
                if self.dirty_since is None:
                    # Nothing new, as after a reconnection: it is on the disk.
                    self.confirm(client)
        elif kind == MESSAGE_JSON and client.can_write:
            said = json.loads(message[1:])
            if said.get("type") == "replacing":
                # An earlier version follows, in the next message.
                self.keep_version()
            elif said.get("type") == "merge" and self.kind is note_doc:
                self.authors[client.user["login"]] = client.user
                note_doc.merge(self.doc, said["was"], said["now"])
                client.received += 1
                if self.dirty_since is None:
                    self.confirm(client)
            elif said.get("type") == "deleting" and self.kind is canvas_doc:
                # Follows in the next message; tells what the person read on each.
                client.deleting = {i: [dict(version) for version in seen] for i, seen in said["cards"].items()}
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
    """Every canvas and note below one folder, and the Git repositories that hold them.

    The folder is a repository. A folder in it that has its own is another one:
    `repositories.py` keeps those up to date with a Git server.
    """

    def __init__(self, root: Path, state_root: Path) -> None:
        self.root, self.state_root = root.resolve(), state_root
        self.rooms: dict[str, Room] = {}
        # How many times a document was opened or moved: a reading in a thread learns that its files may have changed.
        self.opened = 0
        self.pending: dict[str, dict] = {}
        self.git_lock = asyncio.Lock()
        # The files that moved, oldest first.
        self.moves: list[dict] = []
        # Told which folder has something new, and says whether it goes to a Git server.
        self.committed = lambda folder: None
        self.leaves = lambda folder: False
        # The files that the Git server of each folder has, by name, with their version.
        self.sent: dict[str, dict[str, str]] = {}
        # Told which file says something new.
        self.wrote = lambda path: None
        # Told which file Odoo gave another name.
        self.moved = lambda source, target: None
        # Called with the notes that Git renamed while nobody had them open.
        self.renamed = lambda names: None

    def resolve(self, path: str, suffixes=tuple(KINDS)) -> Path:
        pure = PurePosixPath(path)
        if pure.is_absolute() or any(part.startswith(".") for part in pure.parts) or pure.suffix.lower() not in suffixes:
            raise ValueError("Unexpected path")
        target = (self.root / pure).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError("Unexpected path")
        return target

    def room(self, path: str) -> Room:
        if path not in self.rooms:
            self.opened += 1
            self.rooms[path] = Room(self, path)
        return self.rooms[path]

    def peek(self, path: str) -> tuple[dict, str | None]:
        """What a canvas or a note says at this moment, for a reader that changes nothing.

        An open document holds what people wrote, saved or not. Without one, its last state,
        the changes that the journal holds after it, and the file give what the next visit
        opens, as `Room` does, in memory only: nothing is opened, written, repaired or set
        aside. With it comes what its pages are told: `unreadable` when its file holds
        something that no document can show, or None. Raise ValueError for a path that no
        document can have.
        """
        self.resolve(path)
        if room := self.rooms.get(path):
            return room.kind.export(room.doc, room.base), "unreadable" if room.problem else None
        return self.stored(path)

    async def look(self, path: str) -> tuple[dict, str | None]:
        """`peek`, with the reading of a closed document in a thread: a file and its journal can be long to read."""
        if path not in self.rooms:
            opened = self.opened
            found = await asyncio.to_thread(self.stored, path)
            # A page that opened a document meanwhile may have written it between two reads of the thread.
            if self.opened == opened:
                return found
        return self.peek(path)

    def stored(self, path: str) -> tuple[dict, str | None]:
        """What `peek` finds when nobody has the document open. It opens none, so it can run in a thread."""
        file, kind = self.resolve(path), kind_of(path)
        raw = file.read_bytes() if file.is_file() else b""
        if not (last := self._last_state(path)):
            try:
                data, problem = kind.read(raw.decode()), None
            except ValueError:
                # As `Room._load`: it opens without a card, and says so.
                data, problem = kind.parse(""), "unreadable"
            doc = Doc()
            kind.fill(doc, data)
            return kind.export(doc, data), problem
        doc, base, base_state = last
        problem = None
        # As `Room.read_outside_edits`: an empty file is a copy that stopped half-way, one that
        # cannot be read waits to be repaired, and what another program saved is merged.
        if raw.strip():
            try:
                data = kind.parse(raw.decode())
                if data not in (base, kind.export(doc, base)):
                    kind.merge_file(doc, base_state, base, data)
            except Exception:
                problem = "unreadable"
        return kind.export(doc, base), problem

    def _last_state(self, path: str) -> tuple[Doc, dict, bytes] | None:
        """The document as `Room._load_state` finds it, without the repairs that it writes."""
        try:
            header, _, blob = (self.state_root / f"{state_name(path)}.state").read_bytes().partition(b"\n")
            saved = json.loads(header)
            base_state, state = blob[: saved["split"]], blob[saved["split"] :]
            written, offset = saved["journal"]
            doc = Doc()
            doc.apply_update(state)
        except Exception:
            # None, or one that the next visit sets aside: it starts from the file.
            return None
        written = written[-7:]
        for journal in journals(self.state_root, path):
            if (month := journal.path.name[-7:]) >= written:
                # A change that cannot be read ends what its journal gives, as when it is set aside.
                with contextlib.suppress(ValueError):
                    for _moment, _whole, update in journal.read(offset if month == written else 0):
                        doc.apply_update(update)
        return doc, saved["base"], base_state

    def gone_file(self, path: str) -> Path:
        """Tells that a note was deleted: a page that was left open does not write it again."""
        return self.state_root / f"{state_name(path)}.gone"

    def remove(self, path: str) -> None:
        """Take a note that was deleted off the disk."""
        if (self.state_root / f"{state_name(path)}.state").exists():
            self.gone_file(path).touch()
        # Asked for again with each merge: Odoo hears of it once.
        with contextlib.suppress(FileNotFoundError):
            (self.root / path).unlink()
            self.wrote(path)
        if room := self.rooms.get(path):
            room.remove()

    # -- moves --------------------------------------------------------------

    @property
    def _moves_file(self) -> Path:
        return self.state_root / "moves.json"

    def _keep_moves(self) -> None:
        write_atomic(self._moves_file, json.dumps(self.moves, ensure_ascii=False).encode())

    def moved_to(self, path: str) -> str | None:
        """Where the file that had this name last went, unless there is another one now."""
        place = None
        for move in self.moves:
            if move["to"] == path:
                place = None
            elif move["from"] == place or (move["from"] == path and not move.get("over")):
                place = move["to"]
        return None if place and (path in self.rooms or self._named(path)) else place

    def came_from(self, path: str) -> str | None:
        """The name before the last move that gave this one."""
        return next((move["from"] for move in reversed(self.moves) if move["to"] == path), None)

    def used_again(self, path: str) -> None:
        """Another file has the name that one left: what happens to it says nothing of the former one."""
        if over := [move for move in self.moves if move["from"] == path and not move.get("over")]:
            for move in over:
                move["over"] = True
            self._keep_moves()

    def not_told(self, source: str, target: str) -> None:
        """Odoo does not know of a move: it did not wait for its end, or Git asked for it. The reports tell it."""
        for move in self.moves:
            if (move["from"], move["to"]) == (source, target):
                move["untold"] = True
        self._keep_moves()
        self.wrote(source)
        self.wrote(target)

    def untold(self) -> set[str]:
        """The names before and after each move that Odoo does not know of."""
        return {name for move in self.moves if move.get("untold") for name in (move["from"], move["to"])}

    def is_untold(self, path: str) -> bool:
        return any(move["from"] == path and move.get("untold") for move in self.moves)

    def names_before(self, path: str) -> list[str]:
        """The names that Odoo may still have for a file, the latest first."""
        names = [path]
        for move in reversed(self.moves):
            if move["to"] == names[-1] and move.get("untold"):
                names.append(move["from"])
        return names[1:]

    def told(self, path: str, names: list[str]) -> None:
        """Odoo has the new name of a file. Until then it gives passes for the former ones."""
        for move in self.moves:
            if move["to"] in (path, *names) and move["from"] in names and move.get("untold"):
                move |= {"untold": False, "told": time.time()}
        self._keep_moves()

    async def take_name(self, source: str, target: str) -> None:
        """Give a note the name it has in Git; the caller holds the lock."""
        await self._new_move(source, target, [], untold=True)
        self.wrote(source)
        await self._commit_moves(self.folder_of(target))

    def left(self, path: str, signed: float) -> bool:
        """Whether a pass is for the file that this place had before a move."""
        last = next((move for move in reversed(self.moves) if path in (move["from"], move["to"])), None)
        if last and last["from"] == path:
            return bool(last.get("untold")) or signed < last.get("told", last["at"]) + MOVING
        # Another file may have had this name: Odoo means that one until it knows of both moves.
        return bool(last) and (self.is_untold(path) or signed < last.get("told", last["at"] - 1))

    async def move(self, source: str, target: str, edits: list[dict], apart: list[str] = (), new: bool = False) -> None:
        """Give a canvas or a note another path, with its history, and change what other files say of it.

        The canvases of the folders `apart` keep its former name: their readers may not know
        the new one. A `new` note may have no file yet. Safe to ask twice.
        """
        self.resolve(source), self.resolve(target)
        if source == target:
            return
        async with asyncio.timeout(LOCKED):
            await self.git_lock.acquire()
        try:
            if any(self.placing(self.folder_of(path)).exists() for path in (source, target)):
                raise RuntimeError("The last synchronisation is not complete yet")
            move = next((move for move in reversed(self.moves) if target in (move["from"], move["to"])), None)
            if move and (move["from"], move["to"]) == (source, target) and self._named(target) and not self._named(source):
                # Odoo asks again, as its transaction starts again: it still gives passes for the old place.
                move |= {"at": time.time(), "untold": False}
                self._keep_moves()
                if move["edits"] is not None:
                    await self._finish_move(move)
            else:
                if self.is_untold(source):
                    # Another note may have this name now: Odoo means the one that left it.
                    raise Conflict("unknown")
                if new and not self._named(source):
                    self.room(source)
                if room := self.rooms.get(source):
                    room.save()
                # Odoo gives this name, so it knows the moves that led to it, also when its last answer was lost.
                if names := self.names_before(source):
                    self.told(source, names)
                edits = [*edits, *await asyncio.to_thread(self._keep_files, source, target)]
                move = await self._new_move(source, target, edits, apart=[*apart])
            self.moved(source, target)
            for folder in list(move["uncommitted"]):
                try:
                    await self._commit_moves(folder)
                except (RuntimeError, OSError):
                    _logger.exception("The move of %s to %s is not committed yet", source, target)
                    now = time.monotonic()
                    self.pending.setdefault(target, {"since": now, "last": now, "authors": {}, "paths": {target}})
        finally:
            self.git_lock.release()

    async def _new_move(self, source: str, target: str, edits: list[dict], **said) -> dict:
        if room := self.rooms.get(source):
            room.save()
        try:
            # What was written before the move is a version of its own.
            await self._commit_pending(source)
        except (RuntimeError, OSError):
            _logger.exception("Commit of %s failed, it goes with the move", source)
        # Nothing waits from here until the file has moved: nobody writes in between.
        if room := self.rooms.get(source):
            room.save()
        self._check_move(source, target)
        self._set_aside(source, target)
        move = {"from": source, "to": target, "at": time.time(), "edits": edits, "uncommitted": {}, **said}
        self.moves = [*self.moves[1 - MOVES:], move]
        try:
            self._keep_moves()
            (self.root / target).parent.mkdir(parents=True, exist_ok=True)
            os.rename(self.root / source, self.root / target)
        except OSError:
            # A full disk: nothing moved.
            self.moves.remove(move)
            raise
        await self._finish_move(move)
        return move

    def _keep_files(self, source: str, target: str) -> list[dict]:
        """What to change in a note for its images to stay the same ones from another folder."""
        here, there = PurePosixPath(source).parent, PurePosixPath(target).parent
        if here == there or not is_note(source) or not self._named(source):
            return []
        edits = []
        for link, name, write in note_doc.links(note_doc.plain((self.root / source).read_text("utf-8", "replace"))):
            shown = PurePosixPath(name).suffix not in KINDS and self.find_file(source, name)
            if not shown or not (self.root / shown).is_file():
                continue
            beside = "/" in name and os.path.normpath(here / name) == shown
            if beside or self.find_file(target, name) != shown:
                edits.append({"path": target, "old": link, "new": write(os.path.relpath(shown, there))})
        return edits

    def _named(self, path: str) -> bool:
        """Whether a file has this very name, also on a disk that takes capitals for small letters."""
        file = self.root / path
        return file.parent.is_dir() and file.name in os.listdir(file.parent)

    def _check_move(self, source: str, target: str) -> None:
        if not self._named(source):
            raise Conflict("unknown")
        if PurePosixPath(source).suffix != PurePosixPath(target).suffix or not self.shared(PurePosixPath(target)):
            raise Conflict("name")
        file = self.root / target
        room = self.rooms.get(target)
        # One of the folders may be the name of a file.
        if (room and not room.gone) or any(folder.is_file() for folder in file.parents):
            raise Conflict("exists")
        same = {name for name in os.listdir(file.parent) if plain_name(name) == plain_name(file.name)} if file.parent.is_dir() else set()
        if any(file.with_name(name) != self.root / source for name in same):
            raise Conflict("exists")

    def _set_aside(self, source: str, target: str) -> None:
        """Free the name of a file that was deleted. What is known of it stays on this server."""
        if room := self.rooms.pop(target, None):
            room.send_away()
        self.gone_file(target).unlink(missing_ok=True)
        mine = {journal.path.name.casefold() for journal in journals(self.state_root, source)} | {f"{state_name(source)}.state".casefold()}
        for file in [self.state_root / f"{state_name(target)}.state", *(journal.path for journal in journals(self.state_root, target))]:
            if file.exists() and file.name.casefold() not in mine:
                os.replace(file, file.with_name(f"{file.name}.before-{time.time_ns()}"))

    async def _finish_move(self, move: dict) -> None:
        """Do the rest once the file has its new name; after a stop, it does it again."""
        source, target = move["from"], move["to"]
        room, old, new = self.rooms.pop(source, None), self.root / source, self.root / target
        self.opened += 1
        states = [self.state_root / f"{state_name(source)}.state", *(journal.path for journal in journals(self.state_root, source))]
        for file in states:
            if file.exists():
                os.replace(file, file.with_name(state_name(target) + file.name[len(state_name(source)):]))
        for folder in {old.parent, new.parent, *(file.parent for file in states)}:
            if folder.exists():
                sync_folder(folder)
        with contextlib.suppress(OSError):
            os.removedirs(old.parent)
        if room:
            self.rooms[target] = room
            room.move(target)
        self.wrote(target)

        changed = {target}
        showing = {*await asyncio.to_thread(self._showing, source), *(path for path, room in self.rooms.items() if room.kind is canvas_doc)}
        for path in showing:
            if path.split("/")[0] not in move.get("apart", []) and canvas_doc.move_file(self.room(path).doc, source, target):
                changed.add(path)
        links: dict[str, dict[str, str]] = {}
        for edit in move["edits"]:
            links.setdefault(edit["path"], {}).setdefault(edit["old"], edit["new"])
        changed |= {path for path, changes in links.items() if self._replace(path, changes)}
        for path in changed:
            if room := self.rooms.get(path):
                try:
                    room.save()
                except OSError:
                    _logger.exception("%s cannot be saved yet", path)
        for path in {source, *changed}:
            move["uncommitted"].setdefault(self.folder_of(path), []).append(path)
        move["edits"] = None
        try:
            self._keep_moves()
        except OSError:
            _logger.exception("The end of the move of %s to %s is not written yet", source, target)

    def _showing(self, source: str) -> list[str]:
        """The canvases with a card that shows this file."""
        found = []
        for file in self.root.rglob("*.canvas"):
            path = PurePosixPath(file.relative_to(self.root))
            if self.shared(path):
                with contextlib.suppress(ValueError, OSError):
                    if canvas_doc.shows(canvas_doc.parse(file.read_bytes().decode()), source):
                        found.append(str(path))
        return found

    def _replace(self, path: str, changes: dict[str, str]) -> bool:
        with contextlib.suppress(ValueError):
            if self.resolve(path).is_file() and self.shared(PurePosixPath(path)):
                room = self.room(path)
                return not room.problem and room.kind.replace(room.doc, changes)
        return False

    async def _commit_moves(self, folder: str) -> None:
        """Commit the moves of a repository, each with all that it changed; the caller holds the lock."""
        for move in self.moves:
            if not (paths := move["uncommitted"].get(folder)):
                continue
            self._clear_stale_locks(folder)
            await self.git("reset", "--quiet", at=folder)
            # With the images that were just put on them.
            waiting = [entry for path in paths if (entry := self.pending.get(path))]
            files = {*paths, *(name for entry in waiting for name in entry["paths"] if self.folder_of(name) == folder)} - {move["from"]}
            names = [str(PurePosixPath(path).relative_to(folder)) for path in sorted(files) if self._named(path)]
            if move["from"] in paths:
                await self.git("rm", "--cached", "--quiet", "--ignore-unmatch", "--", str(PurePosixPath(move["from"]).relative_to(folder)), at=folder)
            if names:
                await self.git("add", "--force", "--", *names, at=folder)
            if await self.git("diff", "--cached", "--name-only", at=folder):
                people = {login: user for entry in waiting for login, user in entry["authors"].items()}
                body = "".join(f"\nCo-authored-by: {identity(user)}" for user in people.values())
                message = f"docs: move {move['from']} to {move['to']}" + (f"\n{body}" if body else "")
                await self.git("commit", "--quiet", "--author", identity(SERVICE), "-m", message, at=folder)
                self.committed(folder)
            for path in paths:
                self.pending.pop(path, None)
            del move["uncommitted"][folder]
            self._keep_moves()

    def to_commit(self, room: Room, extra: str | None = None) -> None:
        now = time.monotonic()
        entry = self.pending.setdefault(room.path, {"since": now, "authors": {}, "paths": set()})
        entry["last"] = now
        entry["authors"].update(room.authors)
        entry["paths"].add(extra or room.path)
        room.authors = {}

    def folder_of(self, path: str) -> str:
        """The folder whose repository holds a file; empty for the shared one."""
        first = PurePosixPath(path).parts[:1]
        return first[0] if first and self.root.joinpath(*first, ".git").exists() else ""

    def folders(self) -> list[str]:
        """Each folder with a repository; the shared one comes first."""
        return ["", *(git.parent.name for git in sorted(self.root.glob("*/.git")))]

    async def prepare(self) -> None:
        """Start the Git folder of a new server, and commit what a stop left behind."""
        self.root.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            self.moves = json.loads(self._moves_file.read_text("utf-8"))
        # A stop in the middle of a move, which Odoo then takes for one that failed.
        for move in [move for move in self.moves if move["edits"] is not None]:
            if self._named(move["from"]):
                self.moves.remove(move)
            else:
                await self._finish_move(move)
                self.not_told(move["from"], move["to"])
        try:
            await self.start_git()
        except (RuntimeError, OSError):
            # People can work without Git: their files are on the disk.
            _logger.exception("Git does not work in %s, nothing is committed yet", self.root)
            return
        for folder in self.folders():
            try:
                # A stop at the wrong moment leaves a lock or a damaged index, which
                # stops every commit: start from a new index, the same as HEAD.
                for name in ("index.lock", "index"):
                    (self.root / folder / ".git" / name).unlink(missing_ok=True)
                await self.git("reset", "--quiet", at=folder)
                files = await self._uncommitted(folder)
            except (RuntimeError, OSError):
                _logger.exception("Git does not work in %s, nothing is committed yet", self.root / folder)
                continue
            if files:
                now = time.monotonic()
                self.pending[folder] = {"since": now, "last": now, "authors": {}, "paths": files}

    async def start_git(self, folder: str = "") -> None:
        """Make the repository of a folder, or complete one that a stop left unfinished."""
        git = self.root / folder / ".git"
        try:
            await self.git("rev-parse", "--git-dir", at=folder)
        except GitError:
            (git / "HEAD").unlink(missing_ok=True)
            await self.git("init", "--quiet", "--initial-branch=main", at=folder)
        # A file goes in and out as it is, whatever the repository says about it.
        write_atomic(git / "info" / "attributes", b"* -text -ident !filter !working-tree-encoding\n")
        self.clear_transfers(folder)

    def clear_transfers(self, folder: str) -> None:
        """Remove what a transfer that was stopped had received."""
        for file in (self.root / folder / ".git" / "objects").glob("pack/tmp_*"):
            file.unlink(missing_ok=True)

    async def _uncommitted(self, folder: str) -> set[str]:
        """Files of this service that were saved and are not committed yet."""
        changed = await self.git("ls-files", "-z", "--others", "--modified", at=folder)
        # A name that ends with a slash is a folder with a repository of its own.
        files = (PurePosixPath(folder, name) for name in changed.split("\0") if name and not name.endswith("/"))
        # One that is missing is put back, never deleted.
        return {str(file) for file in files if self.shared(file) and (self.root / file).exists()}

    async def commit_folder(self, folder: str) -> None:
        """Commit everything of one folder now; the caller holds the lock.

        It starts again from the last commit: a command that failed may have left
        some files half-way, and they would look as if they were committed.
        """
        for path, room in list(self.rooms.items()):
            if self.folder_of(path) == folder and room.dirty_since is not None:
                room.save()
        if self.placing(folder).exists():
            return
        self._clear_stale_locks(folder)
        await self._commit_moves(folder)
        await self.git("reset", "--quiet", at=folder)
        for path in [path for path in self.pending if self.folder_of(path) == folder]:
            await self._commit_pending(path)
        if files := await self._uncommitted(folder):
            await self._commit(folder, {"authors": {}, "paths": files})

    def shown(self, folder: str, images: set[str], but: set[str] = frozenset()) -> set[str]:
        """Which of these images the canvases and the notes of a folder show, `but` some of them."""
        root = self.root / folder
        files = [file for end in KINDS for file in root.rglob(f"*{end}") if file.is_file() and str(file.relative_to(root)) not in but]
        texts = "\n".join(file.read_text("utf-8", "replace") for file in files)
        # A link of a note may write a space as %20.
        return {name for name in images if (short := PurePosixPath(name).name) in texts or quote(short) in texts}

    def find_file(self, path: str, wanted: str, files: set[str] | None = None) -> str | None:
        """The image, or another file, that a note names in the folder of its project, on the disk or among `files`.

        As Obsidian does: from the folder of the note, from the top, or by the end of
        its path wherever it is. A note that moved still shows its images. One that is not
        there may be in an earlier version: its name is then the first of these.
        """
        project, end = PurePosixPath(path).parts[0], PurePosixPath(wanted)
        if not end.suffix:
            return None
        names = [os.path.normpath(place / end) for place in (PurePosixPath(path).parent, PurePosixPath())]
        names = [name for name in names if name.startswith(f"{project}/") and "/." not in name]
        if here := next((name for name in names if (name in files if files is not None else (self.root / name).is_file())), None):
            return here
        parts, found = tuple(part for part in end.parts if part not in ("..", "/")), []
        if files is not None:
            found = [name for name in files if name.startswith(f"{project}/") and "/." not in name and PurePosixPath(name).parts[-len(parts):] == parts]
            return min(found, key=lambda name: (name.count("/"), name), default=None)
        for folder, folders, files in os.walk(self.root / project):
            folders[:] = [name for name in folders if not name.startswith(".")]
            name = PurePosixPath(Path(folder).relative_to(self.root), parts[-1])
            if parts[-1] in files and name.parts[-len(parts):] == parts:
                found.append(str(name))
        return min(found, key=lambda name: (name.count("/"), name), default=next(iter(names), None))

    @staticmethod
    def shared(file: PurePosixPath) -> bool:
        """Whether people work on such a file here: a canvas, a note, or an image next to one."""
        try:
            name = state_name(str(file)).encode()
        except UnicodeEncodeError:
            return False
        if any(part.startswith(".") for part in file.parts):
            return False
        # The files that keep the state of a document are named after its whole path. An image has none.
        return len(name) < 230 if file.suffix in KINDS else file.parent.name == "images" and file.suffix.lower() in IMAGE_TYPES

    async def git(self, *arguments: str, at: str = "", stdin: bytes | None = None, env: dict | None = None, raw: bool = False) -> str | bytes:
        # What a repository holds never runs a program, nor points outside of it.
        settings = [part for setting in ("core.symlinks=false", "core.hooksPath=/dev/null", "gc.auto=200") for part in ("-c", setting)]
        # The repository of this very folder: one that is damaged is never replaced by the one above.
        above = {"GIT_CEILING_DIRECTORIES": f"{self.root}:{self.root.parent}"}
        process = await asyncio.create_subprocess_exec(
            "git", *settings, "-C", str(self.root / at), *arguments, start_new_session=True,
            env={**os.environ, "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0", "GIT_LITERAL_PATHSPECS": "1", **above, **(env or {})},
            stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, error = await process.communicate(stdin)
        except BaseException:
            # With the programs it started, such as ssh.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
            raise
        if process.returncode:
            raise GitError(process.returncode, error.decode(errors="replace")[-1000:])
        # A file name may be anything.
        return out if raw else out.decode(errors="surrogateescape")

    async def commit(self, path: str) -> None:
        try:
            async with self.git_lock:
                await self._commit_pending(path)
        except (RuntimeError, OSError):
            _logger.exception("Commit of %s failed, it stays queued", path or "the canvases")

    def placing(self, folder: str) -> Path:
        """Tells which files of the last merge are not on the disk yet.

        While it is there, a file that is missing or old is not what a person
        did: nothing is committed before the next synchronisation puts them.
        """
        return self.root / folder / ".git" / "usl-placing"

    async def _commit_pending(self, path: str) -> None:
        if self.placing(self.folder_of(path)).exists() or not (entry := self.pending.pop(path, None)):
            return
        try:
            await self._commit_moves(self.folder_of(path))
            await self._commit(path, entry)
        except BaseException:
            retry = self.pending.setdefault(path, entry)
            retry["paths"] |= entry["paths"]
            retry["authors"] = entry["authors"] | retry["authors"]
            retry["since"] = retry["last"] = time.monotonic()
            raise

    async def _commit(self, path: str, entry: dict) -> None:
        authors = list(entry["authors"].values()) or [SERVICE]
        body = "\n".join(f"Co-authored-by: {identity(user)}" for user in authors[1:])
        message = f"docs: update {path or 'notes and canvases'}" + (f"\n\n{body}" if body else "")
        folder = self.folder_of(path)
        # A card added and removed at once on a new canvas leaves no file. A folder that
        # got its own repository meanwhile has its files committed there.
        files = [name for name in sorted(entry["paths"]) if self.folder_of(name) == folder and (self.root / name).exists()]
        paths = [str(PurePosixPath(name).relative_to(folder)) for name in files]
        if self.leaves(folder) and (images := {name for name in paths if PurePosixPath(name).suffix not in KINDS}):
            # A new image goes to a Git server with a file that shows it.
            known = (await self.git("ls-files", "-z", "--", *images, at=folder)).split("\0")
            unused = images.difference(known, await asyncio.to_thread(self.shown, folder, images))
            paths = [name for name in paths if name not in unused]
        if not paths:
            return
        self._clear_stale_locks(folder)
        # Also an image that the repository tells Git to ignore.
        await self.git("add", "--force", "--", *paths, at=folder)
        if await self.git("diff", "--cached", "--name-only", "--", *paths, at=folder):
            await self.git("commit", "--quiet", "--author", identity(authors[0]), "-m", message, "--", *paths, at=folder)
            self.committed(folder)

    async def versions(self, path: str, skip: int = 0) -> dict:
        """What a file said before, newest first: the versions Git keeps of it, after the first `skip`."""
        if room := self.rooms.get(path):
            if room.keeping:
                await room.keeping
            if room.dirty_since is not None:
                room.save()
        await self.commit(path)
        found, end = [], skip + VERSIONS
        for folder, name, since, until in self._homes(path):
            # The first parent of a merge is what this file said before it. A history that
            # was replaced for a Git server is still here, under refs/usl/before.
            said = await self.git(
                "log", "--ignore-missing", "HEAD", "--glob=refs/usl/before/*", "--first-parent", "-m",
                "--raw", "--no-abbrev", "--diff-filter=AM", f"--max-count={2 * end + 2}",
                *([f"--since={since}"] if since else []), *([f"--until={until}"] if until else []),
                "--format=%x1e%H%x1f%at%x1f%an%x1f%(trailers:key=Co-authored-by,valueonly,separator=%x1f)%x1f", "--", name, at=folder,
            )
            for version, moment, *people, change in (entry.split("\x1f") for entry in said.split("\x1e")[1:]):
                names = [person.partition(" <")[0] for person in people if person]
                said_then = {"id": version, "at": int(moment), "by": [name for name in names if name != SERVICE["name"]]}
                found.append((change.split()[3], said_then))
        # A new history begins with what the one before ends with: that is one version, the older one.
        found = [(content, [*same][-1][1]) for content, same in itertools.groupby(found, lambda version: version[0])]
        folder, name, *_when = self._homes(path)[0]
        now = (self.root / path).exists() and (await self.git("hash-object", "--", name, at=folder)).strip()
        found = [version for index, (content, version) in enumerate(found) if index or content != now]
        return {"versions": found[skip:end], "more": len(found) > end}

    async def version(self, path: str, version: str) -> dict:
        if (said := await self.then(path, version)) is None:
            raise ValueError("No such version")
        kind = kind_of(path)
        return kind.version(kind.parse(said.decode(errors="surrogateescape")))

    async def then(self, path: str, version: str) -> bytes | None:
        """What an earlier version had in a file, or None when it did not have that file."""
        return (await self._then(path, version))[2]

    async def find_then(self, path: str, version: str, wanted: str) -> str | None:
        """The image that an earlier version of a note shows. It may have come after the version, or be gone since."""
        folder, name, text = await self._then(path, version)
        path = str(PurePosixPath(folder, name))
        if text is not None:
            files = (await self.git("ls-tree", "-r", "-z", "--name-only", version, at=folder)).split("\0")
            if found := await asyncio.to_thread(lambda: self.find_file(path, wanted, {str(PurePosixPath(folder, file)) for file in files if file})):
                return found
        return await asyncio.to_thread(self.find_file, path, wanted)

    async def _then(self, path: str, version: str) -> tuple[str, str, bytes | None]:
        if not re.fullmatch(r"[0-9a-f]{40,64}", version):
            raise ValueError("Unexpected version")
        for folder, name, *_when in self._homes(path):
            # Unlike a plain read, this tells a file that is not there from a failure.
            asked = f"{version}:{name}\0".encode(errors="surrogateescape")
            said = await self.git("cat-file", "--batch", "-z", at=folder, stdin=asked, raw=True)
            if found := re.match(rb"[0-9a-f]+ blob (\d+)\n", said):
                return folder, name, said[found.end():found.end() + int(found[1])]
        return "", path, None

    def _homes(self, path: str) -> list[tuple[str, str, int, int | None]]:
        """Where Git may know a file, as (repository, name in it, since when, until when), the latest first.

        A project that got its own repository has its first versions in the shared one, and
        a file that moved has them under its former names, which others may have had since.
        """
        homes, until = [], None
        for move in [*reversed(self.moves), None]:
            if move and (path not in (move["from"], move["to"]) or (until and move["at"] > until)):
                continue
            since = int(move["at"]) + (move["from"] == path) if move else 0
            for folder in dict.fromkeys((self.folder_of(path), "")):
                homes.append((folder, str(PurePosixPath(path).relative_to(folder)), since, until))
            if move and move["from"] == path:
                # What had this name before is another file.
                break
            if move:
                path, until = move["from"], int(move["at"])
        return homes

    def _clear_stale_locks(self, folder: str) -> None:
        """Remove what a Git command leaves behind when it is killed."""
        git = self.root / folder / ".git"
        for lock in [*git.glob("*.lock"), *(git / "refs").rglob("*.lock")]:
            with contextlib.suppress(FileNotFoundError):
                if time.time() - lock.stat().st_mtime > STALE_LOCK:
                    lock.unlink()
                    _logger.warning("Removed a Git lock older than %s seconds: %s", STALE_LOCK, lock)

    async def run(self) -> None:
        """Save, read outside edits and commit, for every open file."""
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
                    if poll:
                        room.tell_git()
                    if not room.clients and not room.merging and room.dirty_since is None and now - room.changed_at > 60:
                        del self.rooms[path]
                except Exception:
                    room.retry_at = now + SAVE_MAX
                    _logger.exception("%s could not be saved", path)
            for path, entry in list(self.pending.items()):
                due = now - entry["last"] >= COMMIT_IDLE or now - entry["since"] >= COMMIT_MAX
                # A large merge holds the lock for a while: the files of the others are still saved.
                if due and not self.git_lock.locked():
                    await self.commit(path)

    async def close(self) -> None:
        for path, room in list(self.rooms.items()):
            if room.keeping:
                await room.keeping
            try:
                if room.dirty_since is not None:
                    room.save()
            except Exception:
                _logger.exception("%s could not be saved, its journal has the last changes", path)
        for path in list(self.pending):
            await self.commit(path)

    async def follow(self, path: str, model: str, record_id: int, field: str | None, value, at: float = 0, *, still: bool = False) -> list[str]:
        """Apply a change made in Odoo to one canvas.

        Without a field, the card only shows its new data. `still`: the change
        came from a card dropped here, so an older one no longer moves it. `at`
        is when Odoo changed the record: two changes may arrive in another order.
        """
        room = self.room(path)
        refresh = json_message({"type": "records", "refs": [[model, record_id]]})
        key = (model, record_id, field)
        if field:
            if at < room.notices.get(key, 0):
                return []
            room.notices[key] = at
            # Kept a little while for the older changes still on their way.
            room.changed_at = time.monotonic()
        if not field or still:
            room.broadcast(refresh)
            return []
        before = canvas_doc.record_zones(room.doc, model, record_id, field)
        for _ in range(50):
            if not room.dragging(before.keys()):
                break
            await asyncio.sleep(0.2)
        if room.notices[key] > at:
            # Odoo said something newer meanwhile.
            return []
        # Someone who held the card dropped it in another zone: their drop decides.
        after = canvas_doc.record_zones(room.doc, model, record_id, field)
        dropped = {card for card, zone in after.items() if zone != before.get(card, zone)}
        moved = canvas_doc.follow_record(room.doc, model, record_id, field, value, skip=dropped)
        room.broadcast(refresh)
        return moved
