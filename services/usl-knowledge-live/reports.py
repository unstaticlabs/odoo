"""Tell Odoo what the notes and the canvases say, for its search and its links.

Odoo gives a key with its list of repositories. With it, this service sends each file
once at its start, then after each change, wherever that came from. Odoo may be away or
refuse: what it did not take waits here, and nobody who writes waits for it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import Counter
from pathlib import Path, PurePosixPath

from rooms import KINDS, Store, is_note, kind_of, write_atomic

_logger = logging.getLogger("usl.knowledge.live")

FILES, BYTES = 200, 2 * 1024 * 1024
# How long nobody writes in a file before it goes, and the longest that it waits.
CALM, MOST = 3.0, 15.0
# How often to look for files that another program changed.
LOOK = 60.0
PAUSE = 60.0


class Reports:
    def __init__(self, store: Store, call, leaving=lambda path: False, stays=lambda path: None) -> None:
        # `call` gives the files to Odoo and returns its answer. `leaving`: Odoo deleted this one.
        # `stays`: when it did, for one that is here after all.
        self.store, self.call, self.leaving, self.stays = store, call, leaving, stays
        self.file = store.state_root / "reports.json"
        self.key: str | None = None
        # Odoo said that the key is too old: the next list of repositories has another one.
        self.refused = False
        # The notes that Odoo knows, to tell it when one is gone, also after a restart.
        self.known: set[str] = set()
        self.seen: dict[str, tuple] = {}
        # When each file that Odoo does not have yet changed first, and last.
        self.waiting: dict[str, tuple[float, float]] = {}
        # Files whose name Odoo does not know. It may have changed that name while it was told of them.
        self.new: set[str] = set()
        # The former names of notes renamed in Git while nobody had them open, until Odoo has the new one.
        self.names: dict[str, list[str]] = {}
        # Files of a folder that has no project yet.
        self.later: set[str] = set()
        self.looked = self.retry_at = float("-inf")
        self.pause, self.size = 0.0, FILES
        # The last commit of each repository that was read, and when each of its files changed.
        self.dates: dict[str, tuple[str, dict[str, int]]] = {}
        store.wrote, store.moved, store.renamed = self.soon, self.moved, self.renamed

    def load(self) -> None:
        try:
            saved = json.loads(self.file.read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            return
        self.key, self.known, self.names = saved["key"], {*saved["notes"]}, saved.get("names", {})

    def _keep(self) -> None:
        write_atomic(self.file, json.dumps({"key": self.key, "notes": sorted(self.known), "names": self.names}, ensure_ascii=False).encode())

    def renew(self, key: str | None) -> None:
        """Take the key that came with a list of repositories."""
        self.waiting |= dict.fromkeys(self.later - self.waiting.keys(), (float("-inf"),) * 2)
        self.later.clear()
        # Odoo is there: no need to wait any more.
        self.pause, self.retry_at = 0.0, float("-inf")
        if key:
            self.key, self.refused = key, False
            self._keep()

    def soon(self, path: str) -> None:
        now = time.monotonic()
        self.waiting[path] = (self.waiting.get(path, (now,))[0], now)

    def moved(self, source: str, target: str) -> None:
        """Odoo gave a file another name. It has this one now, also if the file leaves before it is sent."""
        # It gave it to the file that it knew by that name: the former ones are over.
        self.names.pop(source, None)
        self.known = self.known - {source} | ({target} if is_note(target) else set())
        self._keep_names()

    def renamed(self, names: dict[str, str]) -> None:
        """Git gave notes other names: {former name: new name}. They may reach Odoo in several calls."""
        owners = self._owners()
        for source, target in names.items():
            first, had = self._was(source, owners)
            if not self.store.is_untold(source) and owners.get(source, first) == first:
                had = [source, *had]
            self.names.pop(first, None)
            if had := [name for name in had if name != target]:
                self.names[target] = had
        if names:
            self._keep_names()

    def _owners(self) -> dict[str, str]:
        """Which note had each former name. By that name Odoo means the first one that left it."""
        return {name: new for new, had in [*self.names.items()] for name in had}

    def _was(self, path: str, owners: dict[str, str]) -> tuple[str, list[str]]:
        """The name of a note before the moves that Odoo does not know of, and all those that Odoo may still have for it."""
        before = self.store.names_before(path)
        first = before[-1] if before else path
        return first, [name for name in before if owners.get(name, first) == first] + self.names.get(first, [])

    def _keep_names(self) -> None:
        try:
            self._keep()
        except OSError:
            # A full disk. The files have moved: what is written here later says it.
            _logger.exception("New names of files are not written in the reports yet")

    async def run(self) -> None:
        while True:
            try:
                await self.step()
            except Exception:
                _logger.exception("What the files say cannot be sent to Odoo yet")
                self._wait()
            await asyncio.sleep(1)

    def _wait(self) -> None:
        self.pause = min(PAUSE, max(1.0, 2 * self.pause))
        self.retry_at = time.monotonic() + self.pause
        # One file that Odoo does not take must not keep the others back.
        self.size = max(1, self.size // 2)

    async def step(self) -> None:
        if not self.key or self.refused or time.monotonic() < self.retry_at:
            return
        if time.monotonic() - self.looked >= LOOK:
            found = await asyncio.to_thread(self._look)
            first, self.looked = self.looked == float("-inf"), time.monotonic()
            missing = (self.known | self.store.untold() if first else self.seen.keys()) - found.keys()
            for path in [*(path for path, stamp in found.items() if self.seen.get(path) != stamp), *missing]:
                self.waiting.setdefault(path, (float("-inf"),) * 2)
            self.seen = found
        now = time.monotonic()
        due = {path: when for path, when in self.waiting.items() if now - when[1] >= CALM or now - when[0] >= MOST}
        if due:
            await self._send(due)

    def _look(self) -> dict[str, tuple]:
        """Every canvas and note, with what tells that it changed."""
        found = {}

        def fail(error):
            # A folder that cannot be read does not mean that its notes are gone.
            raise error

        for folder, folders, files in os.walk(self.store.root, onerror=fail):
            folders[:] = [name for name in folders if not name.startswith(".")]
            place = Path(folder).relative_to(self.store.root)
            for name in files:
                path = PurePosixPath(place, name)
                if path.suffix in KINDS and self.store.shared(path) and (stamp := self._stamp(str(path))):
                    found[str(path)] = stamp
        return found

    def _stamp(self, path: str) -> tuple | None:
        try:
            stat = (self.store.root / path).stat()
        except FileNotFoundError:
            return None
        return stat.st_mtime_ns, stat.st_size

    def _read(self, paths: list[str], together: set[str]) -> tuple[list[dict], dict[str, tuple | None], dict[str, list[str]], list[str]]:
        """What some files say: as many as one call takes, their stamps, the names they left, and those that say nothing to Odoo."""
        said, stamps, left, silent, size, owners = [], {}, {}, [], 0, self._owners()
        for path in paths:
            if self.store.moved_to(path) and not self.store.is_untold(path):
                # Odoo moved it: it knows.
                silent.append(path)
                continue
            stamp, text = self._stamp(path), None
            if stamp:
                try:
                    text = kind_of(path).words((self.store.root / path).read_bytes().decode(errors="replace"))
                except (ValueError, FileNotFoundError):
                    # A canvas that cannot be read says what it said before.
                    silent.append(path)
                    continue
                # Two things that a database does not hold.
                text = text.replace("\0", "").encode(errors="replace")[:BYTES].decode(errors="ignore")
            elif not is_note(path):
                silent.append(path)
                continue
            size += len((text or "").encode())
            if said and size > BYTES and path not in together:
                break
            stamps[path], left[path] = stamp, self.store.names_before(path)
            more = {"was": self._was(path, owners)[1], "new": bool(stamp) and path in self.new, "stays": self.stays(path) if stamp else None}
            said.append({"path": path, "text": text, **{key: value for key, value in more.items() if value}})
        return said, stamps, left, silent

    async def _send(self, due: dict[str, tuple[float, float]]) -> None:
        # Notes may take the names of each other in Git: Odoo learns all their moves at once.
        together = self.store.untold()
        notes = [{new, *had} for new, had in self.names.items()]
        often = Counter(name for names in notes for name in names)
        together |= {name for names in notes if any(name in together or often[name] > 1 for name in names) for name in names}
        if together & due.keys():
            due |= dict.fromkeys(together - due.keys(), (float("-inf"),) * 2)
        # A note takes its new name before anything else is said of the former one.
        turns = {name: [new, *had] for new, had in self.names.items() for name in (new, *had)}
        due |= dict.fromkeys({name for path in due for name in turns.get(path, ())} - due.keys(), (float("-inf"),) * 2)
        # One that another program renamed is a file that is gone and a new one, which Odoo recognises
        # when they come together. After a failure, those that were not sent yet go first.
        order = due if self.pause else sorted(due, key=lambda path: PurePosixPath(path).name)
        wanted = [path for path in dict.fromkeys(name for path in order for name in turns.get(path, (path,))) if not self.leaving(path)]
        batch = wanted[: self.size]
        if together & {*batch}:
            batch = [*(path for path in wanted if path in together), *(path for path in batch if path not in together)]
        said, stamps, left, silent = await asyncio.to_thread(self._read, batch, together)
        for path in {*silent, *(due.keys() - {*wanted})}:
            self.waiting.pop(path, None)
        self.known -= {*silent}
        self.new -= {*silent}
        if not said:
            return
        for note in said:
            note["at"] = await self._changed_at(note["path"], stamps[note["path"]])
        try:
            answer = await asyncio.to_thread(self.call, self.key, said)
            if not isinstance(answer, dict) or "known" not in answer:
                raise ValueError(f"Odoo did not take {len(said)} files: {str(answer)[:200]}")
        except (OSError, ValueError) as error:
            if not self.pause:
                _logger.warning("Odoo does not know what the files say yet: %s", error)
            self._wait()
            for note in said:
                # The others go first.
                if when := self.waiting.pop(note["path"], None):
                    self.waiting[note["path"]] = when
            return
        if not answer["known"]:
            self.refused = True
            return
        self.pause, self.size = 0.0, min(FILES, 2 * self.size)
        known, names, new, later = set(self.known), len(self.names), {*answer.get("new", [])}, {*answer.get("later", [])}
        self.new = self.new - stamps.keys() | new & stamps.keys()
        for note in said:
            path, was = note["path"], note.get("was", ())
            if path not in later:
                # Odoo has its new name, or knew none of the former ones, which other notes may have from now on.
                if left[path]:
                    self.store.told(path, left[path])
                for name in (path, *was):
                    # Another note may have one of these names now, and names of its own that Odoo does not know yet.
                    if {*self.names.get(name, ())} <= {*was}:
                        self.names.pop(name, None)
            if path in self.new:
                # Read once more: if Odoo gave it another name meanwhile, that is known here by now.
                self.waiting[path] = (float("-inf"),) * 2
                continue
            if self.waiting.get(path) == due[path]:
                del self.waiting[path]
            if stamps[path]:
                self.store.used_again(path)
                self.seen[path] = stamps[path]
                known |= {path} if is_note(path) else set()
            else:
                self.seen.pop(path, None)
                known.discard(path)
        self.later |= later & stamps.keys()
        if known != self.known or names != len(self.names):
            self.known = known
            self._keep()

    async def _changed_at(self, path: str, stamp: tuple | None) -> int:
        """When a file changed: with its last commit, or on the disk when that is not committed yet."""
        folder = self.store.folder_of(path)
        if stamp and any(path in entry["paths"] for entry in self.store.pending.values()):
            return stamp[0] // 10**9
        committed = (await self._dates(folder)).get(str(PurePosixPath(path).relative_to(folder)))
        return committed or (stamp[0] // 10**9 if stamp else int(time.time()))

    async def _dates(self, folder: str) -> dict[str, int]:
        read, dates = self.dates.get(folder, (None, {}))
        try:
            head = (await self.store.git("rev-parse", "HEAD", at=folder)).strip()
            if head != read:
                said = await self.store.git("log", "-z", "--name-only", "--format=%x1e%at", head, *([f"^{read}"] if read else []), at=folder)
                for commit in said.split("\x1e")[1:]:
                    moment, _, names = commit.partition("\0")
                    for name in names.removeprefix("\n").split("\0"):
                        dates[name] = max(int(moment), dates.get(name, 0))
                self.dates[folder] = head, dates
        except RuntimeError:
            # Nothing is committed yet, or Git does not work: the date of the file does.
            return {}
        return dates
