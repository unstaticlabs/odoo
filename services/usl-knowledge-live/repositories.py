"""Git repositories that hold the folders of some projects.

Odoo says which folder goes with which repository. Each one is a clone of its own
inside the shared folder, kept up to date both ways: what people write on a canvas
is pushed, and what comes from Git is merged into the canvas, live.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shlex
import shutil
import time
from pathlib import Path, PurePosixPath

import canvas_doc
from rooms import SERVICE, GitError, Store, state_name, write_atomic

_logger = logging.getLogger("usl.knowledge.live")

EVERY = 60.0
PATIENCE = 120.0
# How long Odoo waits for the outcome before it shows what is known so far.
ANSWER = 12.0
THEIRS = "refs/usl/theirs"
# The address that the history of a folder comes from.
ORIGIN = "usl.origin"
SUBMODULE = "160000"
PROBLEMS = {
    "host": ("remote host identification has changed",),
    "key": ("permission denied",),
    "address": ("repository not found", "does not appear to be a git repository", "does not exist"),
    "write": ("read only", "read-only", "not allowed to push", "protected branch", "deny updating"),
    "network": ("could not resolve", "timed out", "connection refused", "network is unreachable", "connection closed"),
}


class Refused(RuntimeError):
    """Something a person has to settle; the message is one of the codes above."""


def problem_of(error: BaseException) -> str:
    if isinstance(error, Refused):
        return str(error)
    if isinstance(error, TimeoutError):
        return "network"
    said = str(error).lower()
    return next((code for code, signs in PROBLEMS.items() if any(sign in said for sign in signs)), "other")


def said_by(error: BaseException) -> str:
    """The line of an answer that says what is wrong."""
    lines = [line for line in str(error).strip().splitlines() if line.strip()] or [type(error).__name__]
    return next((line for line in lines if line.startswith(("remote: error", "fatal:", "error:"))), lines[-1])[:300]


def same_place(link: dict | None, other: dict | None) -> bool:
    return bool(link and other) and all(link[key] == other[key] for key in ("url", "branch"))


class Repositories:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.home = store.state_root / "repositories"
        self.links: dict[str, dict] = {}
        self.outcome: dict[str, dict] = {}
        self.next: dict[str, float] = {}
        self.running: dict[str, asyncio.Task] = {}
        # Canvases whose last version from Git could not be read, by folder.
        self.left: dict[str, set[str]] = {}
        store.committed = self.soon

    def load(self) -> None:
        try:
            self.links = json.loads((self.home / "links.json").read_text("utf-8"))
        except FileNotFoundError:
            return

    async def run(self) -> None:
        while True:
            now = time.monotonic()
            for folder in [folder for folder in self.links if now >= self.next.get(folder, 0)]:
                self.start(folder)
            await asyncio.sleep(1)

    def soon(self, folder: str) -> None:
        self.next[folder] = 0

    def start(self, folder: str) -> asyncio.Task:
        task = self.running.get(folder)
        if task and not task.done():
            # Something changed since it began: once more after it.
            self.soon(folder)
            return task
        self.next[folder] = time.monotonic() + EVERY
        task = self.running[folder] = asyncio.create_task(self.sync(folder))
        return task

    # -- asked by Odoo ------------------------------------------------------

    async def follow(self, wanted: list[dict]) -> dict:
        """Take the list Odoo holds, bring each repository up to date, and report."""
        links = {}
        for link in wanted:
            if self.store.resolve(f"{link['folder']}/a.canvas").parent.parent != self.store.root:
                raise ValueError("Unexpected folder")
            deleted = link.get("deleted", [])
            done = [path for path in self.links.get(link["folder"], {}).get("done", []) if path in deleted]
            links[link["folder"]] = {"url": link["url"], "branch": link["branch"], "deleted": deleted, "done": done}
        for folder in [folder for folder, link in self.links.items() if not same_place(link, links.get(folder))]:
            self.outcome.pop(folder, None)
            if folder not in links:
                # Added again, it accepts a Git server that has a new identity.
                self.hosts_file(folder).unlink(missing_ok=True)
                # Its canvases are committed here from now on, and only once it is complete.
                async with self.store.git_lock:
                    await self._finish(folder)
        self.links = links
        self._keep_links()
        if links:
            await asyncio.wait([self.start(folder) for folder in links], timeout=ANSWER)
        return {folder: await self.report(folder) for folder in links}

    def _keep_links(self) -> None:
        write_atomic(self.home / "links.json", json.dumps(self.links, ensure_ascii=False).encode())

    def _to_delete(self, folder: str) -> set[str]:
        """The canvases deleted in Odoo that are still here, once each: one made again in Git stays."""
        link = self.links.get(folder, {})
        return set(link.get("deleted", [])) - set(link.get("done", []))

    async def report(self, folder: str) -> dict:
        waiting = self._to_delete(folder)
        found = (str(file.relative_to(self.store.root)) for file in (self.store.root / folder).rglob("*.canvas"))
        return {
            "key": await self.public_key(folder),
            **self.outcome.get(folder, {"problem": "running", "detail": ""}),
            "canvases": sorted(path for path in found if path not in waiting and self.store.shared(PurePosixPath(path))),
        }

    # -- one repository -----------------------------------------------------

    def key_file(self, folder: str) -> Path:
        return self.home / f"{state_name(folder)}.key"

    def hosts_file(self, folder: str) -> Path:
        return self.home / f"{state_name(folder)}.hosts"

    async def public_key(self, folder: str) -> str:
        """The key to accept on the Git server. The other half never leaves this service."""
        file = self.key_file(folder)
        public = file.with_name(f"{file.name}.pub")
        if not public.exists():
            file.parent.mkdir(parents=True, exist_ok=True)
            file.unlink(missing_ok=True)
            command = ("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "usl-knowledge", "-f", str(file))
            made = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.DEVNULL)
            if await made.wait():
                raise RuntimeError("No key could be made")
        return public.read_text("utf-8").strip()

    async def remote(self, folder: str, *arguments: str) -> str:
        """Run a Git command that talks to the Git server."""
        options = {
            "BatchMode": "yes", "ConnectTimeout": "15", "IdentitiesOnly": "yes",
            "StrictHostKeyChecking": "accept-new", "UserKnownHostsFile": str(self.hosts_file(folder)),
        }
        ssh = ["ssh", "-F", "/dev/null", "-i", str(self.key_file(folder))]
        for name, value in options.items():
            ssh += ["-o", f"{name}={value}"]
        env = {"GIT_SSH_COMMAND": shlex.join(ssh), "GIT_ALLOW_PROTOCOL": os.environ.get("GIT_ALLOW_PROTOCOL", "ssh")}
        async with asyncio.timeout(PATIENCE):
            return await self.store.git(*arguments, at=folder, env=env)

    async def sync(self, folder: str) -> None:
        link = self.links.get(folder)
        if not link:
            return
        try:
            await self._sync(folder, link)
            left = ", ".join(sorted(self.left[folder]))
            said = {"problem": "canvas" if left else None, "detail": left[:300], "synced": time.time()}
        except Exception as error:
            known, problem = self.outcome.get(folder, {}), problem_of(error)
            if problem != known.get("problem"):
                _logger.warning("The repository of %s is not up to date (%s): %s", folder, problem, error, exc_info=problem == "other")
            said = {**known, "problem": problem, "detail": said_by(error) if problem == "other" else ""}
        if same_place(link, self.links.get(folder)):
            self.outcome[folder] = said

    async def _sync(self, folder: str, link: dict) -> None:
        await self.public_key(folder)
        await self._prepare(folder)
        for attempt in (1, 2, 3):
            theirs = await self._fetch(folder, link)
            async with self.store.git_lock:
                await self.store.commit_folder(folder)
                ours = await self._merge(folder, link, theirs)
            if not ours or ours == theirs:
                return
            try:
                await self.remote(folder, "push", "--quiet", "--", link["url"], f"{ours}:refs/heads/{link['branch']}")
                await self._came_from(folder, link["url"])
                return
            except GitError as error:
                # Somebody else pushed in between.
                if attempt == 3 or not any(sign in str(error) for sign in ("fetch first", "non-fast-forward")):
                    raise

    async def _prepare(self, folder: str) -> None:
        store = self.store
        (store.root / folder).mkdir(parents=True, exist_ok=True)
        async with store.git_lock:
            if not (store.root / folder / ".git").exists():
                # Its history went on in the shared folder until now.
                await store.git("rm", "-r", "--cached", "--quiet", "--ignore-unmatch", "--", folder)
                if await store.git("diff", "--cached", "--name-only"):
                    author = f"{SERVICE['name']} <{SERVICE['login']}>"
                    await store.git("commit", "--quiet", "--author", author, "-m", f"docs: {folder} has its own repository")
                await store.git("init", "--quiet", "--initial-branch=main", at=folder)
            if folder not in self.left:
                self.left[folder] = await asyncio.to_thread(self._unreadable, folder)
            await self._finish(folder)

    def _unreadable(self, folder: str) -> set[str]:
        files = [file for file in (self.store.root / folder).rglob("*.canvas") if file.is_file()]
        names = {str(file.relative_to(self.store.root / folder)): file for file in files}
        return {name for name, file in names.items() if self.store.shared(PurePosixPath(folder, name)) and not readable(file)}

    async def _ask(self, folder: str, *arguments: str) -> str | None:
        """Run a Git command that says no with the code 1."""
        try:
            return (await self.store.git(*arguments, at=folder)).strip()
        except GitError as error:
            if error.code != 1:
                raise
            return None

    async def _came_from(self, folder: str, url: str) -> None:
        if await self._ask(folder, "config", "--get", ORIGIN) != url:
            await self.store.git("config", ORIGIN, url, at=folder)

    async def _fetch(self, folder: str, link: dict) -> str | None:
        """Return the version of the Git server, or None when it is still empty."""
        said = await self.remote(folder, "ls-remote", "--heads", "--", link["url"])
        heads = {name: version for version, name in (line.split("\t") for line in said.splitlines())}
        if not heads:
            return None
        theirs = heads.get(f"refs/heads/{link['branch']}")
        if not theirs:
            raise Refused("branch")
        if theirs != await self._ask(folder, "rev-parse", "--verify", "--quiet", THEIRS):
            await self.remote(folder, "fetch", "--quiet", "--no-tags", "--", link["url"], f"+refs/heads/{link['branch']}:{THEIRS}")
        return await self._ask(folder, "rev-parse", "--verify", "--quiet", THEIRS)

    async def _files(self, folder: str, version: str | None) -> dict[str, tuple[str, str]]:
        """Every file of a version, as {name: (mode, content id)}."""
        if not version:
            return {}
        said = await self.store.git("ls-tree", "-r", "-z", version, at=folder)
        rows = (row.split("\t", 1) for row in said.split("\0") if row)
        return {name: (about.split()[0], about.split()[2]) for about, name in rows}

    async def _text(self, folder: str, file: tuple[str, str] | None) -> str:
        """A canvas as it was in some version, or nothing."""
        return await self.store.git("cat-file", "blob", file[1], at=folder) if file else ""

    async def _merge(self, folder: str, link: dict, theirs: str | None) -> str | None:
        """Put together what the Git server has and what people did here, and return that version.

        Canvases merge card by card, never line by line, and an image added on one
        side stays. Everything else is what Git says. After a stop before the new
        version is written, the next one does it all again; after it, `_finish` does
        the rest.
        """
        store = self.store

        def shared(name):
            return store.shared(PurePosixPath(folder, name))

        async def git(*arguments, lines=None):
            stdin = None if lines is None else "".join(f"{line}\0" for line in lines).encode(errors="surrogateescape")
            return (await store.git(*arguments, at=folder, stdin=stdin)).strip() if lines != [] else ""

        ours = await self._ask(folder, "rev-parse", "--verify", "--quiet", "HEAD")
        base = await self._ask(folder, "merge-base", ours, theirs) if ours and theirs else None
        origin = await self._ask(folder, "config", "--get", ORIGIN)
        # Another repository: people's work goes there, and nothing else of the previous one.
        anew = ours and not base and origin not in (None, link["url"])
        here, there, then = [await self._files(folder, version) for version in (ours, theirs, base)]
        mine = {name: file for name, file in here.items() if shared(name)}
        notes, their_notes = [{name: file for name, file in side.items() if not shared(name)} for side in (here, there)]
        deleted = {path.removeprefix(f"{folder}/") for path in self._to_delete(folder)}
        # Changed in Git since then, it stays, as a card that somebody else changes does.
        stay = {name for name in deleted if there.get(name) not in (None, then.get(name), here.get(name))}
        gone = {name for name in deleted - stay if not self._is_open(folder, name)}
        if not anew and not gone & (mine.keys() | there.keys()) and (theirs in (None, ours) or (base == theirs and notes == their_notes)):
            self._deleted(folder, stay | gone)
            return ours

        brought = []
        for name, file in there.items():
            changed = file not in (then.get(name), here.get(name))
            if changed and name not in gone and name.endswith(".canvas") and shared(name) and self._is_here(folder, name):
                room = store.room(f"{folder}/{name}")
                old = then.get(name)
                if room.brought and room.brought != theirs and await self._ask(folder, "rev-parse", "--verify", "--quiet", f"{room.brought}^{{commit}}"):
                    if await self._ask(folder, "merge-base", "--is-ancestor", room.brought, ours) is None:
                        # A stop came after this canvas had that version, and before the end of the merge.
                        old = (await self._files(folder, room.brought)).get(name)
                if room.brought == theirs:
                    continue
                try:
                    await room.bring(await self._text(folder, old), await self._text(folder, file), theirs)
                    self.left[folder].discard(name)
                except ValueError as error:
                    _logger.warning("A version of %s/%s from Git is left out: %s", folder, name, error)
                    self.left[folder].add(name)
                brought.append(name)

        # The version to keep: all of theirs, then what people changed here or still have.
        await git("read-tree", *(["--reset", theirs] if theirs else ["--empty"]))
        ours_only = {name: file for name, file in mine.items() if name not in there or file not in (there[name], then.get(name))}
        rows = [f"{mode} {content}\t{name}" for name, (mode, content) in ours_only.items()]
        await git("update-index", "-z", "--replace", "--index-info", lines=rows + [f"0 {'0' * 40}\t{name}" for name in gone])
        there_now = [name for name in brought if (store.root / folder / name).exists()]
        await git("add", "--force", "--pathspec-from-file=-", "--pathspec-file-nul", lines=there_now)
        content = await git("write-tree")
        parents = [ours] if ours and not anew else []
        parents += [theirs] if theirs and base != theirs else []
        for version, holds_all in ((theirs, base == ours or anew or not ours), (ours, base == theirs)):
            if version and holds_all and content == await git("rev-parse", f"{version}^{{tree}}"):
                break
        else:
            author = {"GIT_AUTHOR_NAME": SERVICE["name"], "GIT_AUTHOR_EMAIL": SERVICE["login"]}
            named = [part for parent in parents for part in ("-p", parent)]
            version = (await store.git("commit-tree", content, *named, "-m", "docs: merge what came from Git", at=folder, env=author)).strip()
        if anew:
            # Nothing is thrown away: the previous history stays on this server.
            await git("update-ref", f"refs/usl/before/{ours}", ours)
        # What Git changed and nobody here did, or what is missing here.
        submodules = {name for name, file in there.items() if file[0] == SUBMODULE}
        differ = {*(await store.git("ls-files", "-z", "--modified", at=folder)).split("\0")} - {"", *submodules}
        lives = {name for name in differ if name in ours_only or (name.endswith(".canvas") and shared(name))}
        names = {name for name in differ if name not in lives or not self._is_here(folder, name)}
        names |= {name for name, file in notes.items() if name not in their_notes and file[0] != SUBMODULE}
        write_atomic(store.placing(folder), "\0".join([version, *sorted(names)]).encode(errors="surrogateescape"))
        await git("update-ref", "HEAD", version)
        await self._finish(folder)
        await self._came_from(folder, link["url"])
        # Somebody may have opened one meanwhile: it goes next time.
        gone = {name for name in gone if not self._is_open(folder, name)}
        for name in gone:
            store.rooms.pop(f"{folder}/{name}", None)
            self._remove(folder, name)
            self.left[folder].discard(name)
        self._deleted(folder, stay | gone)
        return version

    async def _finish(self, folder: str) -> None:
        """Put on the disk what the last merge took from Git, also after a stop."""
        placing = self.store.placing(folder)
        if not placing.exists():
            return
        version, *names = placing.read_bytes().decode(errors="surrogateescape").split("\0")
        if version == await self._ask(folder, "rev-parse", "--verify", "--quiet", "HEAD"):
            files = await self._files(folder, version)
            for name in names:
                if name not in files:
                    self._remove(folder, name)
            await self._place(folder, [name for name in names if name in files], version)
        placing.unlink()

    def _is_here(self, folder: str, name: str) -> bool:
        return f"{folder}/{name}" in self.store.rooms or (self.store.root / folder / name).exists()

    def _is_open(self, folder: str, name: str) -> bool:
        room = self.store.rooms.get(f"{folder}/{name}")
        return bool(room and room.clients)

    def _deleted(self, folder: str, names: set[str]) -> None:
        """Remember that these need no deletion any more."""
        link = self.links.get(folder)
        if link and names:
            link["done"] = sorted({*link["done"], *(f"{folder}/{name}" for name in names)} & {*link["deleted"]})
            self._keep_links()

    async def _place(self, folder: str, names: list[str], version: str) -> None:
        """Put files from Git on the disk, each one whole or not at all."""
        if not names:
            return
        root = self.store.root / folder
        ready = root / ".git" / "usl-incoming"

        def check():
            for name in names:
                with (ready / name).open("rb") as file:
                    os.fsync(file.fileno())
            canvases = [name for name in names if name.endswith(".canvas") and self.store.shared(PurePosixPath(folder, name))]
            return {name for name in canvases if not readable(ready / name)}, set(canvases)

        shutil.rmtree(ready, ignore_errors=True)
        listed = "".join(f"{name}\0" for name in names).encode(errors="surrogateescape")
        await self.store.git("checkout-index", "-z", "--stdin", f"--prefix={ready.relative_to(root)}/", at=folder, stdin=listed)
        unreadable, canvases = await asyncio.to_thread(check)
        self.left[folder] = self.left.get(folder, set()) - canvases | unreadable
        for name in names:
            if name in canvases and self._is_here(folder, name):
                # Somebody made one with this name a moment ago: both stay.
                if name not in unreadable:
                    await self.store.room(f"{folder}/{name}").bring("", (ready / name).read_text("utf-8"), version)
                continue
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            os.replace(ready / name, root / name)
        shutil.rmtree(ready, ignore_errors=True)

    def _remove(self, folder: str, name: str) -> None:
        """Take a file that Git keeps, and the folders it leaves empty, off the disk."""
        file = self.store.root / folder / name
        file.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            os.removedirs(file.parent)


def readable(file: Path) -> bool:
    try:
        canvas_doc.read(file.read_bytes().decode())
    except ValueError:
        return False
    return True
