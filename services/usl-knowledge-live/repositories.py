"""Git repositories that hold the canvases and the notes.

Odoo says which folder goes with which repository. An empty name is the shared
folder itself, with the folders of all projects; any other one is a clone of its
own inside it, and the shared one then leaves that folder alone. Both ways: what people write on a canvas or in a note is pushed, and
what comes from Git is merged into it, live.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import shlex
import shutil
import tempfile
import time
from pathlib import Path, PurePosixPath

from rooms import IMAGE_TYPES, KINDS, SERVICE, Conflict, GitError, Store, git_id, identity, is_note, json_message, kind_of, write_atomic

_logger = logging.getLogger("usl.knowledge.live")

EVERY = 60.0
# How long the Git server has to answer, then to receive or send everything. One that
# stops answering in the middle is noticed long before.
PATIENCE = 60.0
TRANSFER = 1800.0
# How long Odoo waits for the outcome before it shows what is known so far.
ANSWER = 12.0
THEIRS = "refs/usl/theirs"
# How much of its text a note keeps when it only has another name. That name may be the
# one that another note leaves at the same time.
RENAMED = ("--break-rewrites", "--find-renames=80%")
# The last version that the Git server and this folder both had.
BOTH = "refs/usl/both"
# The address that the history of a folder comes from.
ORIGIN = "usl.origin"
SUBMODULE = "160000"
PROBLEMS = {
    "host": ("remote host identification has changed",),
    "key": ("permission denied",),
    "address": ("repository not found", "could not be found", "does not appear to be a git repository", "does not exist"),
    "write": (
        "read only", "read-only", "not allowed to push", "protected branch", "deny updating",
        "does not have write access", "denied to deploy key",
    ),
    "network": ("could not resolve", "timed out", "not responding", "connection refused", "network is unreachable", "connection closed"),
}


def path_of(folder: str, name: str) -> str:
    """The file `name` of a repository, from the shared folder."""
    return str(PurePosixPath(folder, name))


def name_of(folder: str, path: str) -> str:
    return str(PurePosixPath(path).relative_to(folder))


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
    return next((line for line in lines if line.lower().startswith(("remote: error", "fatal:", "error:"))), lines[-1])[:300]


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
        # Until when a repository that is too large is left alone: it would send the same again, in vain.
        self.later: dict[str, float] = {}
        # Files that are of no use here as Git has them, by folder.
        self.left: dict[str, set[str]] = {}
        # The folders whose synchronisation is talking to the Git server.
        self.talking: set[str] = set()
        self.making_key = asyncio.Lock()
        store.committed = self.soon
        store.leaves = lambda folder: folder in self.links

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
        asked = {link["folder"] for link in wanted}
        if any(folder and self.store.resolve(f"{folder}/a.canvas").parent.parent != self.store.root for folder in asked):
            raise ValueError("Unexpected folder")
        async with self.store.git_lock:
            for folder in asked - {""}:
                await self._split(folder)
                if "" in asked:
                    self._stays_apart(folder).touch()
        # From here to the new list nothing waits: a merge writes in the former one.
        links = {}
        for link in wanted:
            if link.get("again"):
                self.later.pop(link["folder"], None)
            deleted, since = link.get("deleted", []), link.get("since", {})
            before = self.links.get(link["folder"], {})
            # A note that came back may be deleted again before this list was asked for in between.
            same = {path for path in deleted if since.get(path) == before.get("since", {}).get(path)}
            done, taken = [[path for path in before.get(state, []) if path in same] for state in ("done", "taken")]
            links[link["folder"]] = {
                "url": link["url"], "branch": link["branch"], "deleted": deleted, "since": since, "done": done, "taken": taken,
            }
        if "" in links and "" not in self.links:
            # It takes the folders of the repositories that were removed before.
            self.left.pop("", None)
        elif "" in self.left:
            self.left[""] = {name for name in self.left[""] if top(name) not in links}
        changed = [folder for folder, link in self.links.items() if not same_place(link, links.get(folder))]
        self.links = links
        self._keep_links()
        # Nothing more goes to the previous address.
        for folder in self.talking & {*changed}:
            self.running[folder].cancel()
        if ending := [task for folder in changed if (task := self.running.get(folder)) and not task.done()]:
            await asyncio.wait(ending, timeout=ANSWER)
        for folder in changed:
            self.later.pop(folder, None)
            self.outcome.pop(folder, None)
            self.store.sent.pop(folder, None)
            if folder not in links:
                # Added again, it accepts a Git server that has a new identity.
                self.hosts_file(folder).unlink(missing_ok=True)
        await self._complete_removed()
        if links:
            await asyncio.wait([self.start(folder) for folder in links], timeout=ANSWER)
        return {folder: await self.report(folder) for folder in links}

    async def _complete_removed(self) -> None:
        """Canvases of a removed repository are committed here again, once it is complete."""
        for folder in self.store.folders():
            if folder not in self.links and self.store.placing(folder).exists():
                try:
                    async with self.store.git_lock:
                        await self._finish(folder)
                except (RuntimeError, OSError):
                    _logger.warning("%s is not complete yet, it is tried again with the next list", folder, exc_info=True)

    def _keep_links(self) -> None:
        write_atomic(self.home / "links.json", json.dumps(self.links, ensure_ascii=False).encode())

    def _to_delete(self, folder: str) -> set[str]:
        """The canvases deleted in Odoo that are still here, once each: one made again in Git stays."""
        link = self.links.get(folder, {})
        waiting = set(link.get("deleted", [])) - set(link.get("done", []))
        apart = self._apart(folder) if waiting else set()
        return {path for path in waiting if top(path) not in apart}

    def leaving(self, path: str) -> bool:
        """Whether Odoo deleted this file, which is still here."""
        return any(path in self._to_delete(folder) for folder in self.links)

    def stays(self, path: str) -> float | None:
        """When Odoo deleted this file, if that is settled: when it is here, somebody made it again or went on in it."""
        return next((link.get("since", {}).get(path) for link in self.links.values() if path in link.get("done", [])), None)

    async def report(self, folder: str) -> dict:
        waiting = self._to_delete(folder)
        apart = self._apart(folder)
        found = (str(file.relative_to(self.store.root)) for file in (self.store.root / folder).rglob("*.canvas") if file.is_file())
        found = (path for path in found if top(path) not in apart)
        return {
            "key": await self.public_key(folder),
            **self.outcome.get(folder, {"problem": "running", "detail": ""}),
            "canvases": sorted(path for path in found if path not in waiting and self.store.shared(PurePosixPath(path))),
        }

    # -- one repository -----------------------------------------------------

    def _own_file(self, folder: str, end: str) -> Path:
        # `ssh` gives a meaning to spaces and % in a file name.
        return self.home / f"{hashlib.sha256(folder.encode()).hexdigest()[:32]}.{end}"

    def key_file(self, folder: str) -> Path:
        return self._own_file(folder, "key")

    def hosts_file(self, folder: str) -> Path:
        return self._own_file(folder, "hosts")

    async def public_key(self, folder: str) -> str:
        """The key to accept on the Git server. The other half never leaves this service."""
        file = self.key_file(folder)
        public = file.with_name(f"{file.name}.pub")
        async with self.making_key:
            if not public.exists():
                file.parent.mkdir(parents=True, exist_ok=True)
                # Apart: a synchronisation that is stopped here leaves nothing in the way of the next one.
                with tempfile.TemporaryDirectory(dir=file.parent) as place:
                    new = Path(place, "key")
                    command = ("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "usl-knowledge", "-f", str(new))
                    made = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.DEVNULL)
                    if await made.wait():
                        raise RuntimeError("No key could be made")
                    os.replace(new, file)
                    os.replace(f"{new}.pub", public)
        return public.read_text("utf-8").strip()

    def ssh(self, folder: str) -> list[str]:
        options = {
            "BatchMode": "yes", "ConnectTimeout": "15", "ServerAliveInterval": "15", "IdentitiesOnly": "yes",
            "StrictHostKeyChecking": "accept-new", "UserKnownHostsFile": f'"{self.hosts_file(folder)}"',
        }
        return ["ssh", "-F", "/dev/null", "-i", str(self.key_file(folder)), *(part for name, value in options.items() for part in ("-o", f"{name}={value}"))]

    async def remote(self, folder: str, *arguments: str) -> str:
        """Run a Git command that talks to the Git server."""
        env = {"GIT_SSH_COMMAND": shlex.join(self.ssh(folder)), "GIT_ALLOW_PROTOCOL": os.environ.get("GIT_ALLOW_PROTOCOL", "ssh")}
        asks = arguments[0] == "ls-remote"
        self.talking.add(folder)
        try:
            async with asyncio.timeout(PATIENCE if asks else TRANSFER):
                return await self.store.git(*arguments, at=folder, env=env)
        except BaseException as error:
            self.store.clear_transfers(folder)
            if isinstance(error, TimeoutError):
                raise Refused("network" if asks else "large") from None
            raise
        finally:
            self.talking.discard(folder)

    async def sync(self, folder: str) -> None:
        link = self.links.get(folder)
        if not link or time.monotonic() < self.later.get(folder, 0):
            return
        try:
            await self._sync(folder, link)
            left = ", ".join(sorted(self.left.get(folder, ())))
            said = {"problem": "canvas" if left else None, "detail": left[:300], "synced": time.time()}
        except Exception as error:
            known, problem = self.outcome.get(folder, {}), problem_of(error)
            if problem != known.get("problem"):
                _logger.warning("The repository of %s is not up to date (%s): %s", folder or "all projects", problem, error, exc_info=problem == "other")
            said = {**known, "problem": problem, "detail": said_by(error) if problem == "other" else ""}
            if problem == "large":
                self.later[folder] = time.monotonic() + 2 * TRANSFER
        if same_place(link, self.links.get(folder)):
            self.outcome[folder] = said

    async def _sync(self, folder: str, link: dict) -> None:
        await self.public_key(folder)
        await self._prepare(folder)
        for attempt in (1, 2, 3):
            theirs = await self._fetch(folder, link)
            async with self.store.git_lock:
                if not same_place(link, self.links.get(folder)):
                    return
                await self.store.commit_folder(folder)
                names, alone = await self._follow_names(folder, theirs)
                ours = await self._merge(folder, link, theirs, names)
                self.store.renamed({path_of(folder, old): path_of(folder, new) for old, new in alone.items() if self._is_here(folder, new) and not self._is_here(folder, old)})
            if not same_place(link, self.links.get(folder)):
                return
            try:
                if ours and ours != theirs:
                    await self.remote(folder, "push", "--quiet", "--", link["url"], f"{ours}:refs/heads/{link['branch']}")
                    await self._came_from(folder, link["url"])
                if ours:
                    await self.store.git("update-ref", BOTH, ours, at=folder)
                there = await self._files(folder, ours)
                if same_place(link, self.links.get(folder)):
                    self.store.sent[folder] = {name: version for name, (_mode, version) in there.items()}
                away = {name_of(folder, path) for path in self._to_delete(folder)} - there.keys()
                # A page may still show a note that is gone.
                self._deleted(folder, {name for name in away if not (self.store.root / folder / name).exists() and (is_note(name) or not self._is_here(folder, name))})
                return
            except GitError as error:
                # Somebody else pushed in between.
                if attempt == 3 or not any(sign in str(error) for sign in ("fetch first", "non-fast-forward")):
                    raise

    async def _prepare(self, folder: str) -> None:
        store = self.store
        (store.root / folder).mkdir(parents=True, exist_ok=True)
        async with store.git_lock:
            if folder not in self.left:
                if folder:
                    await self._split(folder)
                else:
                    await self._take_back()
                await store.start_git(folder)
                head = await self._ask(folder, "rev-parse", "--verify", "--quiet", "HEAD")
                apart = self._apart(folder)
                refused = {name for name in await self._files(folder, head) if top(name) not in apart and not self._fits(folder, name)}
                self.left[folder] = refused | await asyncio.to_thread(self._unreadable, folder)
            await self._finish(folder)

    async def _split(self, folder: str) -> None:
        """Give a folder its own history. From here nothing of it goes in the shared one; the caller holds the lock."""
        store = self.store
        if (store.root / folder / ".git").exists():
            return
        (store.root / folder).mkdir(parents=True, exist_ok=True)
        await self._finish("")
        await store.git("rm", "-r", "--cached", "--quiet", "--ignore-unmatch", "--", folder)
        if await store.git("diff", "--cached", "--name-only", "--", folder):
            await store.git("commit", "--quiet", "--author", identity(SERVICE), "-m", f"docs: {folder} has its own repository")
        await store.start_git(folder)

    def _stays_apart(self, folder: str) -> Path:
        """The mark of a folder that had its own repository beside the shared one: its readers alone may read it."""
        return self.store.root / folder / ".git" / "usl-apart"

    async def _take_back(self) -> None:
        """Put the folders whose own repository was removed in Odoo in the shared one, except those that stay apart."""
        for folder in self._apart("") - self.links.keys():
            if self._stays_apart(folder).exists():
                continue
            await self._finish(folder)
            # Nothing is thrown away: its history stays on this server.
            aside = self.home / "removed" / f"{folder} {time.time_ns()}"
            aside.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(self.store.root / folder / ".git", aside)
            self.left.pop(folder, None)

    def _apart(self, folder: str) -> set[str]:
        """The folders in this one that have a repository of their own: none of their files is for this one."""
        return set() if folder else {*self.store.folders()[1:]}

    def _fits(self, folder: str, name: str) -> bool:
        """Whether a disk takes this name: another system may accept longer ones."""
        path = self.store.root / folder / ".git" / "usl-incoming" / name
        return len(os.fsencode(path)) < 4096 and all(len(os.fsencode(part)) < 256 for part in path.parts)

    def _unreadable(self, folder: str) -> set[str]:
        apart = self._apart(folder)
        files = [file for file in (self.store.root / folder).rglob("*.canvas") if file.is_file()]
        names = {str(file.relative_to(self.store.root / folder)): file for file in files}
        names = {name: file for name, file in names.items() if top(name) not in apart}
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

    async def _written(self, folder: str) -> set[str]:
        """The files that people wrote here, now or before, among all those of the history."""
        me = (await self.store.git("var", "GIT_COMMITTER_IDENT", at=folder)).partition("<")[2].partition(">")[0]
        said = await self.store.git("log", "-z", "--no-merges", "--fixed-strings", f"--committer=<{me}>", "--format=", "--name-only", at=folder)
        return {*said.split("\0")}

    async def _text(self, folder: str, file: tuple[str, str] | None) -> str:
        """A canvas or a note as it was in some version, or nothing."""
        return await self.store.git("cat-file", "blob", file[1], at=folder) if file else ""

    async def _follow_names(self, folder: str, theirs: str | None) -> tuple[dict[str, str], dict[str, str]]:
        """Give notes the name that they have in Git now: {former name: new name}.

        One that somebody has open or changed here moves with its history, so that they go on
        in it. The merge gives all the others, returned apart, their new place. A note keeps its name while
        there is a file with it, unless that one is another note from here: Git cannot tell a
        note renamed before a new one took its name from one that was copied, then rewritten.
        """
        names: dict[str, str] = {}
        alone: dict[str, str] = {}
        both = await self._ask(folder, "rev-parse", "--verify", "--quiet", BOTH)
        if not theirs or not both or both == theirs:
            return names, alone
        # Git says that a note was copied when its former name has something else now.
        said = await self.store.git("diff-tree", "-r", "-z", *RENAMED, "--diff-filter=RC", "--name-status", both, theirs, at=folder)
        _states, olds, news = (said.split("\0")[start::3] for start in range(3))
        here, there = await self._files(folder, "HEAD"), await self._files(folder, theirs)
        # Never from a project to another one: other people read it.
        pairs = {old: new for old, new in zip(olds, news, strict=False) if is_note(old) and is_note(new) and len({path_of(folder, name).split("/")[0] for name in (old, new)}) == 1}
        apart = self._apart(folder)
        pairs = {old: new for old, new in pairs.items() if top(new) not in apart}
        taken = {*pairs.values()}
        pairs = {old: new for old, new in pairs.items() if old not in there or old in taken}
        order: list[str] = []
        for old in pairs:
            chain = []
            while old in pairs and old not in order and old not in chain:
                chain.append(old)
                old = pairs[old]
            # The one that leaves a name goes before the one that takes it.
            order += reversed(chain)
        for old in order:
            new = pairs[old]
            source, target = path_of(folder, old), path_of(folder, new)
            # The merge alone would give a note the text of another one that has its name now.
            tied = old in there or new in pairs
            if old in here and new not in here and (tied or source in self.store.rooms or here[old] != there[new]):
                try:
                    await self.store.take_name(source, target)
                except (Conflict, ValueError, OSError):
                    _logger.warning("%s does not follow its new name in Git, %s", source, target, exc_info=True)
                    continue
                here[new] = here.pop(old)
                names[old] = new
            elif new in here and (self.store.moved_to(source) == target or tied and self.store.came_from(target) == source):
                # Before a stop.
                names[old] = new
            elif old in here and new not in here:
                alone[old] = new
        return names, alone

    async def _merge(self, folder: str, link: dict, theirs: str | None, names: dict[str, str]) -> str | None:
        """Put together what the Git server has and what people did here, and return that version.

        Canvases merge card by card, never line by line, notes word by word, and an image
        added on one side stays. A note that nobody changed here follows Git, also when
        Git deletes it. Everything else is what Git says. After a stop before the new
        version is written, the next one does it all again; after it, `_finish` does
        the rest.

        What a person wrote and deleted before the Git server had it never goes there:
        that history then goes on with one version of what is here now. So it does
        when somebody changed the history there, where the versions they removed stay
        out, but not what a canvas here still says, nor a note that somebody changed here.
        """
        store = self.store

        def named(files):
            """With the names that notes just took from Git."""
            return {names.get(name, name): file for name, file in files.items()}

        def shared(name):
            return store.shared(PurePosixPath(folder, name))

        async def git(*arguments, lines=None):
            stdin = None if lines is None else "".join(f"{line}\0" for line in lines).encode(errors="surrogateescape")
            return (await store.git(*arguments, at=folder, stdin=stdin)).strip() if lines != [] else ""

        async def after(version, other):
            return await self._ask(folder, "merge-base", "--is-ancestor", version, other) is not None

        ours, both = [await self._ask(folder, "rev-parse", "--verify", "--quiet", version) for version in ("HEAD", BOTH)]
        base = await self._ask(folder, "merge-base", ours, theirs) if ours and theirs else None
        here, there, then = [await self._files(folder, version) for version in (ours, theirs, base)]
        apart = self._apart(folder)
        # Those that were here before their folder had its own repository leave. What somebody puts there
        # in Git later stays as it is, and nothing here changes with it.
        left = {name for name, file in there.items() if top(name) in apart and name not in here and file == then.get(name)}
        here, there, then = [{name: file for name, file in side.items() if top(name) not in apart} for side in (here, there, then)]
        then = named(then)
        same_address = ours and await self._ask(folder, "config", "--get", ORIGIN) == link["url"]
        goes_on = not both or bool(theirs and await after(both, theirs))
        # The first time, or for another repository, or one whose history was changed.
        anew = ours and not (same_address and goes_on)
        # The notes as Git gave them: one that still says the same was not changed here,
        # and follows Git, also when Git no longer has it.
        if not anew:
            known = named(await self._files(folder, both)) if both else then
        elif same_address and not theirs:
            # Somebody emptied the Git server: that deletes no note.
            known = {}
        else:
            written = await self._written(folder)
            known = then | {name: file for name, file in here.items() if name not in written}
        mine = {name: file for name, file in here.items() if shared(name) and file[0] != SUBMODULE}
        # Files that Git had, and that have another name here: they are not put back. One that
        # has its name from Git is not among them: its former name is now for another file.
        had = then | (await self._files(folder, both) if both and same_address else {})
        moved = {name: to for name in had.keys() & there.keys() - here.keys() - names.keys() if shared(name) and (to := store.moved_to(path_of(folder, name)))}
        rest, their_rest = [{name: file for name, file in side.items() if not shared(name)} for side in (here, there)]
        # Odoo also names those of a project that stays apart after its repository was removed.
        deleted = {name_of(folder, path) for path in link["deleted"]}
        deleted = {name for name in deleted if top(name) not in apart}
        # Once it is gone, only somebody who made it again in Git brings it back, never a page left open.
        deleted -= {name_of(folder, path) for path in link["done"]} & there.keys()
        # Changed in Git since then, it stays, as a card that somebody else changes does.
        stay = {name for name in deleted if there.get(name) not in (None, then.get(name), here.get(name))}
        # So does a note in which somebody wrote after that, in the page they had open on it.
        stay |= {name for name in deleted & mine.keys() if self._written_since(path_of(folder, name), link)}
        gone = {name for name in deleted - stay if is_note(name) or name not in there or not self._is_open(folder, name)}
        # An image leaves with a file that shows it.
        new_images = {name for name in mine.keys() - there.keys() if PurePosixPath(name).suffix not in KINDS}
        unused = new_images - await asyncio.to_thread(store.shown, folder, new_images, gone) if new_images else set()
        writers = []
        if ours and not anew and ours != base:
            unsent = [ours, *([f"^{theirs}"] if theirs else [])]
            files = [name for name in (await store.git("log", "-z", "--format=", "--name-only", *unsent, at=folder)).split("\0") if name]
            # Twice the same file: the first version may say what the last one no longer does.
            if anew := not (gone | unused).isdisjoint(files) or len({*files}) < len(files):
                people = await git("log", "--reverse", "--format=%an <%ae>%n%(trailers:key=Co-authored-by,valueonly)", *unsent)
                writers = [person for person in dict.fromkeys(people.split("\n")) if person not in ("", identity(SERVICE))]
        if not anew and not gone & (mine.keys() | there.keys()) and (theirs in (None, ours) or (base == theirs and rest == their_rest)):
            self._deleted(folder, stay)
            return ours

        brought, refused = [], []
        for name, to in moved.items():
            if there[name] not in (had[name], then.get(name)) and (store.root / to).exists():
                # Somebody changed it in Git, under its former name.
                try:
                    await store.room(to).bring(await self._text(folder, had[name]), await self._text(folder, there[name]), theirs)
                except ValueError as error:
                    _logger.warning("A version of %s from Git cannot be read: %s", path_of(folder, name), error)
                    continue
                if store.folder_of(to) == folder:
                    brought.append(name_of(folder, to))
        for name, file in there.items():
            old = (known if is_note(name) else then).get(name)
            changed = name not in moved and file not in (old, here.get(name)) and file[0] != SUBMODULE
            if changed and name not in gone and PurePosixPath(name).suffix in KINDS and shared(name) and self._is_here(folder, name):
                if is_note(name) and here.get(name) == old and (path_of(folder, name) not in store.rooms or not await self._readable(folder, file)):
                    # Nobody changed it here: `_place` puts the one of Git.
                    continue
                room = store.room(path_of(folder, name))
                # It stays in memory until the change is in.
                room.changed_at = time.monotonic()
                if room.brought and room.brought != theirs and await self._ask(folder, "rev-parse", "--verify", "--quiet", f"{room.brought}^{{commit}}"):
                    if await after(room.brought, theirs) and not (ours and await after(room.brought, ours)):
                        # A stop came after this canvas had that version, and before the end of the merge.
                        old = (await self._files(folder, room.brought)).get(name)
                if room.brought == theirs:
                    continue
                try:
                    await room.bring(await self._text(folder, old), await self._text(folder, file), theirs)
                except ValueError as error:
                    _logger.warning("A version of %s from Git cannot be read: %s", path_of(folder, name), error)
                    if room.problem:
                        # Nor can the one from here.
                        write_atomic(room.file, (await self._text(folder, file)).encode(errors="surrogateescape"))
                        if not is_note(name):
                            self.left[folder].add(name)
                        continue
                    refused.append(name)
                self.left[folder].discard(name)
                brought.append(name)

        # The version to keep: all of theirs, then what people changed here or still have.
        await git("read-tree", *(["--reset", theirs] if theirs else ["--empty"]))
        ours_only = {
            name: file for name, file in mine.items()
            if (file not in (there.get(name), known.get(name)) if is_note(name) else name not in there or file not in (there[name], then.get(name)))
        }
        kept = ours_only.keys() - gone - unused
        if clash := (kept & folders(there)) | (folders(kept) & there.keys()):
            raise RuntimeError(f"{min(clash)} is a file on one side and a folder on the other. Rename it in Git.")
        rows = [f"{mode} {content}\t{name}" for name, (mode, content) in ours_only.items()]
        await git("update-index", "-z", "--replace", "--index-info", lines=rows + [f"0 {'0' * 40}\t{name}" for name in gone | unused | moved.keys() | left])
        there_now = [name for name in brought if (store.root / folder / name).exists()]
        await git("add", "--force", "--pathspec-from-file=-", "--pathspec-file-nul", lines=there_now)
        content = await git("write-tree")
        parents = [ours] if ours and not anew else []
        parents += [theirs] if theirs and (anew or base != theirs) else []
        # It was made before, and the Git server did not take it yet.
        waiting = ours and (await git("rev-parse", f"{ours}^@")).split() == parents
        for version, holds_all in ((theirs, base == ours or anew or not ours), (ours, waiting or (base == theirs and not anew))):
            if version and holds_all and content == await git("rev-parse", f"{version}^{{tree}}"):
                break
        else:
            writer, *others = writers or [identity(SERVICE)]
            name, _, login = writer.removesuffix(">").partition(" <")
            author = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": login}
            named = [part for parent in parents for part in ("-p", parent)]
            said = ["docs: update notes and canvases" if writers else "docs: put the notes and canvases of Odoo here" if anew else "docs: merge what came from Git"]
            said += [f"{name} could not be read. The version of Odoo replaces it." for name in refused]
            said += ["\n".join(f"Co-authored-by: {other}" for other in others)] if others else []
            named += [part for paragraph in said for part in ("-m", paragraph)]
            version = (await store.git("commit-tree", content, *named, at=folder, env=author)).strip()
        if anew and version != ours:
            # Nothing is thrown away: the previous history stays on this server.
            await git("update-ref", f"refs/usl/before/{ours}", ours)
        # What Git changed and nobody here did, or what is missing here.
        submodules = {name for name, file in there.items() if file[0] == SUBMODULE}
        differ = {*(await store.git("ls-files", "-z", "--modified", at=folder)).split("\0")} - {"", *submodules}
        differ = {name for name in differ if top(name) not in apart}
        lives = {name for name in differ if name in ours_only or name in brought or (name.endswith(".canvas") and shared(name))}
        # Changed on the disk a moment ago.
        lives |= {name for name in differ if name in mine and is_note(name) and mine[name] == there.get(name)}
        names = {name for name in differ if name not in lives or not self._is_here(folder, name)}
        names |= {name for name, file in rest.items() if name not in their_rest and file[0] != SUBMODULE}
        names |= {name for name in mine if is_note(name) and name not in there and name not in ours_only}
        said = [f"{version} {ours or ''}", link["url"], *sorted(names)]
        write_atomic(store.placing(folder), "\0".join(said).encode(errors="surrogateescape"))
        # In this order: a stop in between only makes the next one send one version again.
        await git("update-ref", "HEAD", version)
        await git("update-ref", *([BOTH, theirs] if theirs else ["-d", BOTH]))
        await self._finish(folder)
        # Somebody may have opened one that Git has meanwhile: it goes next time.
        for name in gone - {name for name in there if self._is_open(folder, name) and not is_note(name)}:
            if is_note(name):
                # Unless somebody wrote in it since this merge began: it comes back with the next one.
                if not self._changed_since(folder, name, here.get(name)):
                    self._remove(folder, name)
                    self._keep_state(folder, "taken", {name})
                continue
            if room := store.rooms.pop(path_of(folder, name), None):
                for client in list(room.clients):
                    room.post(client, b"")
            self._remove(folder, name)
        self._deleted(folder, stay)
        return version

    async def _finish(self, folder: str) -> None:
        """Put on the disk what the last merge took from Git, also after a stop."""
        placing = self.store.placing(folder)
        if not placing.exists():
            return
        versions, url, *names = placing.read_bytes().decode(errors="surrogateescape").split("\0")
        version, _, before = versions.partition(" ")
        if version == await self._ask(folder, "rev-parse", "--verify", "--quiet", "HEAD"):
            # First: another repository must never take this history for its own.
            await self._came_from(folder, url)
            files, old_files = [await self._files(folder, one) for one in (version, before)]
            for name in names:
                if name not in files and not self._changed_since(folder, name, old_files.get(name)):
                    self._remove(folder, name)
            taken = [name for name in names if name in files and self._fits(folder, name)]
            self.left[folder] = self.left.get(folder, set()) | {name for name in names if name in files} - {*taken}
            await self._place(folder, taken, version, old_files)
        placing.unlink()

    def _is_here(self, folder: str, name: str) -> bool:
        return path_of(folder, name) in self.store.rooms or (self.store.root / folder / name).exists()

    def _changed_since(self, folder: str, name: str, file: tuple[str, str] | None) -> bool:
        """Whether somebody changed a note after the version of it that went into a merge."""
        path = path_of(folder, name)
        if not is_note(name) or not self.store.shared(PurePosixPath(path)):
            return False
        room = self.store.rooms.get(path)
        if room and room.dirty_since is not None:
            room.save()
            if room.dirty_since is not None:
                return True
        try:
            content = (self.store.root / path).read_bytes()
        except FileNotFoundError:
            return False
        return not file or git_id(content, file[1]) != file[1]

    def _written_since(self, path: str, link: dict) -> bool:
        """Whether somebody wrote in a note after its deletion in Odoo."""
        if not is_note(path):
            return False
        if path in link.get("taken", []):
            return True
        room, deleted_at = self.store.rooms.get(path), link.get("since", {}).get(path)
        if room and room.changed_at:
            written_at = time.time() - (time.monotonic() - room.changed_at)
        else:
            written_at = (self.store.root / path).stat().st_mtime if (self.store.root / path).exists() else 0
        return bool(deleted_at) and written_at > deleted_at

    async def _readable(self, folder: str, file: tuple[str, str]) -> bool:
        try:
            (await self._text(folder, file)).encode()
        except ValueError:
            return False
        return True

    def _is_open(self, folder: str, name: str) -> bool:
        room = self.store.rooms.get(path_of(folder, name))
        return bool(room and room.clients)

    def _deleted(self, folder: str, names: set[str]) -> None:
        """Remember that these need no deletion any more, and tell Odoo of those that stay."""
        self._keep_state(folder, "done", names)
        for name in names:
            if (self.store.root / folder / name).exists():
                self.store.wrote(path_of(folder, name))

    def _keep_state(self, folder: str, state: str, names: set[str]) -> None:
        """What became of files deleted in Odoo: `taken` off the disk, then `done` when Git has none either."""
        link = self.links.get(folder)
        if link and names:
            link[state] = sorted({*link.get(state, []), *(path_of(folder, name) for name in names)} & {*link["deleted"]})
            self._keep_links()

    async def _place(self, folder: str, names: list[str], version: str, before: dict[str, tuple[str, str]]) -> None:
        """Put files from Git on the disk, each one whole or not at all."""
        if not names:
            return
        root = self.store.root / folder
        ready = root / ".git" / "usl-incoming"

        def check():
            for name in names:
                with (ready / name).open("rb") as file:
                    os.fsync(file.fileno())
            live = {name for name in names if PurePosixPath(name).suffix in KINDS and self.store.shared(PurePosixPath(folder, name))}
            return {name for name in live if not readable(ready / name)}, live

        shutil.rmtree(ready, ignore_errors=True)
        listed = "".join(f"{name}\0" for name in names).encode(errors="surrogateescape")
        await self.store.git("checkout-index", "-z", "--stdin", f"--prefix={ready.relative_to(root)}/", at=folder, stdin=listed)
        unreadable, live = await asyncio.to_thread(check)
        self.left[folder] = self.left.get(folder, set()) - live | {name for name in unreadable if not is_note(name)}
        for name in names:
            if name in live and self._is_here(folder, name):
                old = before.get(name) if is_note(name) else None
                changed = not is_note(name) or self._changed_since(folder, name, old)
                if name not in unreadable and (changed or path_of(folder, name) in self.store.rooms):
                    # Somebody works on it, or made one with this name a moment ago: both stay.
                    await self.store.room(path_of(folder, name)).bring(await self._text(folder, old), (ready / name).read_bytes().decode(), version)
                    continue
                if changed:
                    continue
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            os.replace(ready / name, root / name)
            if name in live:
                self.store.wrote(path_of(folder, name))
            if PurePosixPath(name).suffix.lower() in IMAGE_TYPES:
                self._show_image(folder, name)
        shutil.rmtree(ready, ignore_errors=True)

    def _show_image(self, folder: str, name: str) -> None:
        """Tell the open pages of its project, which may have asked for it too early."""
        image = path_of(folder, name)
        for path, room in self.store.rooms.items():
            if PurePosixPath(path).parts[0] == PurePosixPath(image).parts[0]:
                room.broadcast(json_message({"type": "image", "path": image}))

    def _remove(self, folder: str, name: str) -> None:
        """Take a file that Git keeps, and the folders it leaves empty, off the disk."""
        self.left.get(folder, set()).discard(name)
        if not self._fits(folder, name):
            return
        file = self.store.root / folder / name
        if is_note(name) and self.store.shared(PurePosixPath(folder, name)):
            self.store.remove(path_of(folder, name))
        else:
            file.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            os.removedirs(file.parent)


def top(name: str) -> str:
    """The first folder of a file."""
    return name.partition("/")[0]


def folders(names) -> set[str]:
    return {str(folder) for name in names for folder in PurePosixPath(name).parents}


def readable(file: Path) -> bool:
    try:
        kind_of(file.name).read(file.read_bytes().decode())
    except ValueError:
        return False
    return True
