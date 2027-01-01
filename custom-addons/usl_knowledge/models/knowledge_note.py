"""Notes: the copy of their text that Odoo searches, and the links between them.

The file is the truth. The live service sends its text here each time it changes, so
that Odoo can search it, show where a note is mentioned, and rename a note together
with the links that lead to it.
"""

import re
from collections import namedtuple
from datetime import UTC, datetime
from posixpath import dirname, normpath, relpath
from unicodedata import normalize
from urllib.parse import quote, unquote

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain

from . import live_service
from .knowledge_canvas import ENDS, split_address

CODE = re.compile(r"^(?P<fence>`{3,}+(?![^`\n]*`)|~{3,}).*?(?:^(?P=fence)[`~]*[ \t]*$|\Z)|(?<!`)(?P<ticks>`+)(?!`)(?:(?!\n[ \t\r]*\n).)+?(?<!`)(?P=ticks)(?!`)", re.M | re.S)
# [[Target#Heading|Text]] and [Text](Target.md#Heading "Title").
WIKI = re.compile(r"(?P<before>\[\[)(?P<target>[^\[\]|#^\\\n]++)(?P<after>[^\[\]\n]*\]\])")
MARKDOWN = re.compile(r"(?P<before>\]\()(?P<target><[^<>\n]+>|(?:[^()\s<>]|\([^()\s<>]*\))+)(?P<after>(?:[ \t]+\"[^\"\n]*\")?\))")
ADDRESS = re.compile(r"https?://[^\s<>()\[\]\"]+")
# What a card and a mention show of a note.
EXCERPT = 240
# The relevance of a name found in spite of a typing mistake: under all the exact ones.
MISTAKEN = 0.5

Link = namedtuple("Link", "markup target rename line")


def without_code(text):
    """The same text, at the same places, with nothing in its code that looks like a link."""
    return CODE.sub(lambda found: re.sub(r"[^\n]", " ", found[0]), text)


def replace_links(text, changes):
    """The same text with links written another way, except in its code. The live service does the same.

    All at once: one may become what another one was.
    """
    readable, new = without_code(text), {}
    for change in changes:
        new.setdefault(change["old"], change["new"])
    wanted = "|".join(map(re.escape, sorted(new, key=len, reverse=True)))
    return re.sub(wanted, lambda found: new[found[0]] if readable[found.start()] == found[0][0] else found[0], text)


def links(text):
    """The links of a note to other files. `rename` gives the same link to another target."""
    text = text or ""
    readable = without_code(text)

    def link(found, target, written):
        # As the text has it: the part shown may hold code.
        before, after = text[found.start():found.start("target")], text[found.end("target"):found.end()]
        return Link(text[found.start():found.end()], target, lambda new: before + written(new) + after, line_of(text, found.start()))

    for found in WIKI.finditer(readable):
        yield link(found, found["target"].strip(), str)
    for found in MARKDOWN.finditer(readable):
        address, hash_, heading = found["target"].strip("<>").partition("#")
        parts = split_address(address)
        if not address or not parts or parts.scheme or parts.netloc or address.startswith("/"):
            continue
        rest = hash_ + heading
        if found["target"].startswith("<"):
            yield link(found, unquote(address), lambda new, rest=rest: f"<{new}{rest}>")
        else:
            yield link(found, unquote(address), lambda new, rest=rest: in_address(new) + rest)


def in_address(target):
    """A path as Obsidian writes it in a Markdown link: letters with accents stay as they are."""
    return re.sub(r"[ %()<>#?]", lambda found: quote(found[0]), target)


def line_of(text, at):
    start = text.rfind("\n", 0, at) + 1
    end = text.find("\n", at)
    return text[start:end if end >= 0 else None].strip()


def link_key(target):
    """The name of a file as links find it: without its folder, capitals or accents written in two ways."""
    name = normalize("NFC", target).split("/")[-1].strip().lower()
    return name if name.endswith(tuple(ENDS.values())) else f"{name}.md"


def plain(text):
    """The words of a note, for a card: without its properties, its title and the marks of Markdown."""
    text = re.sub(r"\A---\n.*?\n---\n", "", text or "", flags=re.S)
    text = re.sub(r"^#{1,6}[ \t]+.*\n?", "", text.lstrip(), count=1) if text.lstrip().startswith("# ") else text
    # Each part has an end: a long text with signs that nothing closes takes no longer than another one.
    text = re.sub(r"!\[\[[^\[\]\n]*\]\]|!\[[^\[\]\n]*\]\([^)\n]{0,999}\)|^(?:`{3,}|~{3,})[^\n]*$|<!--(?:(?!<!--|-->).)*-->|%%.*?%%", "", text, flags=re.M | re.S)
    text = re.sub(r"\[\[(?:[^\[\]|\n]{0,999}\||[^\[\]|\n]{0,999}/)?([^\[\]\n]{0,999}?)(?:\.md)?\]\]", r"\1", text)
    text = re.sub(r"\[([^\[\]\n]*)\]\([^)\n]{0,999}\)", r"\1", text)
    text = re.sub(r"^[ \t]*(?:#{1,6}|>|[-*+](?:[ \t]\[.\])?|\d+[.)])[ \t]+(?:\[![\w-]+\][+-]?)?|^[ \t|:-]+$|[*_`~=]{2,}|(?<!\w)[*_`](?=\S)|(?<=\S)[*_`](?!\w)", "", text, flags=re.M)
    lines = (re.sub(r"[ \t|]+", " ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


class KnowledgeNote(models.Model):
    _inherit = "usl.knowledge.canvas"

    place = fields.Char(
        "Folder", compute="_compute_place", store=True, precompute=True, readonly=False,
        help="The folder of the file, inside the one of its project.",
    )
    link_key = fields.Char(compute="_compute_place", store=True, precompute=True, index=True)
    text = fields.Text(readonly=True, copy=False, index="trigram", help="What the file says, for searches. The file is the truth.")
    changed_at = fields.Datetime("Last change", readonly=True, copy=False, index=True, default=fields.Datetime.now)
    excerpt = fields.Text(compute="_compute_excerpt")

    @api.depends("path")
    def _compute_place(self):
        for file in self:
            file.place = "/".join((file.path or "").split("/")[1:-1])
            file.link_key = link_key(file.path or "")

    @api.depends("text")
    def _compute_excerpt(self):
        for file in self:
            file.excerpt = plain((file.text or "")[:4000])[:EXCERPT]

    @api.model
    def _stem(self, path):
        return path.split("/")[-1].removesuffix(ENDS["note"])

    @api.model
    def _places(self, place):
        """The folders that somebody typed, as names any disk takes."""
        return [name for part in (place or "").split("/") if (name := self._file_name(part, ""))]

    # -- links ----------------------------------------------------------------

    @api.model
    def _nearest(self, files, target, source, moved=None):
        """The file a link leads to, as Obsidian chooses between several of the same name.

        `source` is the path of the note that has the link. A vault may keep the shared
        folder deeper: a link then also names the folders above it. `moved` gives the
        paths that some files will have.
        """
        paths = {file: normalize("NFC", (moved or {}).get(file, file.path)).lower() for file in files}
        wanted = normalize("NFC", target).strip().lower()
        wanted = wanted if wanted.endswith(tuple(ENDS.values())) else f"{wanted}.md"
        here = dirname(normalize("NFC", source).lower())
        beside = normpath(f"{here}/{wanted}")
        parts = [part for part in wanted.split("/") if part not in ("", ".", "..")]

        def leads(file):
            path = paths[file]
            own = path.split("/")
            shared = min(len(own), len(parts))
            return path == beside or (not wanted.startswith(".") and own[-shared:] == parts[-shared:])

        def distance(file):
            path = paths[file]
            return path != beside, dirname(path) != here, path.split("/")[0] != here.split("/")[0], path.count("/"), path

        return min(filter(leads, files), key=distance, default=files.browse())

    @api.model
    def _find(self, targets, source):
        """What each link leads to, among the files this person can open."""
        files = self.search([("link_key", "in", list({link_key(target) for target in targets}))]).grouped("link_key")
        return {target: self._nearest(files.get(link_key(target), self.browse()), target, source) for target in targets}

    def _naming(self, files):
        """The files that say the name of one of these, as a link does."""
        stems = {file.path.split("/")[-1].removesuffix(ENDS["note"]) for file in files}
        texts = {text for stem in stems for text in (stem, quote(stem), in_address(stem))}
        return self.search(Domain.OR([Domain("text", "ilike", text) for text in texts]), order="changed_at desc, id desc")

    def _linking(self):
        """The files with a link to this one, and these links."""
        self.ensure_one()
        twins = self.search([("link_key", "=", self.link_key)])
        for file in self._naming(self) - self:
            leading = [link for link in links(file.text) if link_key(link.target) == self.link_key and self._nearest(twins, link.target, file.path) == self]
            if leading:
                yield file, leading

    def resolve(self, targets):
        """Tell the editor where its links lead. One that leads nowhere and one that is hidden look the same."""
        self._enter()
        found = self._find(targets, self.path)
        return [self._link_card(found[target]) for target in targets]

    @api.model
    def _link_card(self, file):
        return bool(file) and {"id": file.id, "name": file.name, "kind": file.kind, "project": file.project_id.display_name, "is_plan": file.is_plan}

    def suggest(self, query):
        """The notes and canvases a person may mean after `[[`, with the link to write for each."""
        self._enter()
        asked = Domain("search_text", "ilike", query) if query.strip() else Domain.TRUE
        files = self.with_context(usl_knowledge_query=" ".join(query.split()))
        found = files.search(asked & Domain("id", "!=", self.id) & Domain("is_plan", "=", False), order="relevance desc, changed_at desc, id desc", limit=100)
        names = self._read_group([("link_key", "in", found.mapped("link_key"))], ["link_key"], ["__count"])
        alone = {key for key, count in names if count == 1}

        def rank(file):
            name, wanted = file.name.lower(), query.strip().lower()
            # First the names typed with no mistake.
            return file.relevance <= MISTAKEN, file.project_id != self.project_id, not name.startswith(wanted), wanted not in name

        return [
            {"name": file.name, "link": target.split("/")[-1] if file.link_key in alone else target}
            for file in found.sorted(rank)[:8]
            for target in [file.path.removesuffix(ENDS["note"])]
        ]

    def read_places(self):
        """The folders of this project that hold something."""
        self._enter()
        files = self.search([("project_id", "=", self.project_id.id)])
        # `a/b` is in `a`, which may hold nothing else.
        return sorted({"/".join(parts[:count]) for place in set(files.mapped("place")) if place for parts in [place.split("/")] for count in range(1, len(parts) + 1)}, key=str.lower)

    def rename(self, name=None, place=None):
        """Give a note another name or folder. Return the ones it has now: some signs cannot be in a file name."""
        self._enter()
        self.write({key: value for key, value in {"name": name, "place": place}.items() if value is not None})
        return {"name": self.name, "place": self.place}

    def new_note(self, target=""):
        """Make the note that a link leads to, next to this one, or an empty one."""
        self._enter()
        if {".", ".."} & {*target.split("/")}:
            target = normpath(f"{dirname(self.path)}/{target}")
        *place, name = self._places(target.removesuffix(ENDS["note"])) or [""]
        folder = self.path.split("/")[0].lower()
        if place and place[0].lower() == folder:
            place = place[1:]
        elif not place and self.place:
            place = [self.place]
        return self._link_card(self.create({"name": name, "kind": "note", "place": "/".join(place), "project_id": self.project_id.id}))

    def read_mentions(self):
        """The notes and canvases this person can open that have a link to this one, and where."""
        self._enter()
        return [
            {**self._link_card(file), "excerpt": "" if said == self.name else said[:EXCERPT]}
            for file, found in self._linking() for said in [plain(found[0].line)]
        ]

    # -- name and folder ------------------------------------------------------

    def _move(self, name, place):
        """Give a note another name or folder, and the same to the links that lead to it."""
        self.ensure_one()
        self.check_access("write")
        folder, old = self.path.split("/")[0], self.path
        path = "/".join([folder, *self._places(place), self._file_name(name, _("Untitled"))]) + ENDS["note"]
        if path == old:
            return
        self._check_length(path)
        others = {used for used in self._used_paths(folder) if used != old.lower()}
        if path.lower() in others:
            raise UserError(_("“%s” is the name of another note in this folder, or of one that was deleted. Choose another name.", self._stem(path)))
        # Also in a file this person cannot open: its link would lead nowhere.
        everywhere = self.sudo()
        canvases = everywhere.search([("kind", "=", "canvas"), ("project_id", "!=", False)])
        apart = {file.path.split("/")[0] for project, files in canvases.grouped("project_id").items() if not self._known_in(project) for file in files[0]}
        edits = everywhere._edits(path)
        everywhere.write({"path": path, "name": self._stem(path)})
        for file, changes in edits.items():
            file.text = replace_links(file.text, changes)
        self.env.flush_all()
        live_service.move(self.env, old, path, [
            {"path": path if file == self else file.path, **change} for file, changes in edits.items() for change in changes
        ], apart=sorted(apart), new=self.text is False)

    def _known_in(self, project):
        """Whoever opens a file of this project can open this note too, so they may read its name."""
        mine = self.sudo().project_id
        if mine == project:
            return True
        # Some employees only open the projects they are invited to.
        others = (project.sudo().message_partner_ids - mine.message_partner_ids).user_ids
        limited = any(user.has_group("usl_access_control.group_project_contributor") for user in others)
        return not limited and mine.privacy_visibility in ("employees", "portal") and mine.company_id in (project.company_id, self.env["res.company"])

    def _edits(self, path):
        """What to replace in each file for its links to follow this note to `path`."""
        edits = {}

        def rename(file, link, target):
            if target != link.target and {"old": link.markup, "new": link.rename(target)} not in edits.setdefault(file, []):
                edits[file].append({"old": link.markup, "new": link.rename(target)})

        # Nothing in a link says that a note its readers cannot open has the same name.
        twins = self.search([("link_key", "=", link_key(path))])
        namesakes = twins - self
        for file, found in self._linking():
            # Where its new name would tell something, the link keeps the former one.
            for link in found if self._known_in(file.project_id) else ():
                rename(file, link, self._target(link.target, file.path, path, namesakes.filtered(lambda note, project=file.project_id: note._known_in(project))))
        # What led to one of those still does, where this note would be nearer now.
        for file in self._naming(namesakes) - self:
            for link in links(file.text) if self._known_in(file.project_id) else ():
                note = self._nearest(twins, link.target, file.path) if link_key(link.target) == link_key(path) else self
                if note and note != self and note._known_in(file.project_id) and self._nearest(note | self, link.target, file.path, {self: path}) == self:
                    rename(file, link, note.path if link.target.lower().endswith(ENDS["note"]) else note.path.removesuffix(ENDS["note"]))
        # The links of the note itself lead where they did, also from its new folder.
        own = [*links(self.text)]
        files = self.search([("link_key", "in", [link_key(link.target) for link in own])]).filtered(lambda file: file._known_in(self.project_id)).grouped("link_key")
        for link in own:
            others = files.get(link_key(link.target), self.browse())
            there = self._nearest(others, link.target, self.path)
            end = "" if link.target.lower().endswith(tuple(ENDS.values())) else ENDS["note"]
            if there == self:
                rename(self, link, self._target(link.target, path, path, namesakes.filtered(lambda note: note._known_in(self.project_id))))
            elif not there:
                continue
            elif "/" in link.target and dirname(path) != dirname(self.path) and normpath(f"{dirname(self.path)}/{link.target}{end}").lower() == there.path.lower():
                rename(self, link, relpath(there.path, dirname(path)).removesuffix(end))
            elif self._nearest(others | self, link.target, path, {self: path}) != there:
                rename(self, link, there.path.removesuffix(end))
        return edits

    def _target(self, target, source, path, namesakes):
        """The new target of a link that had this one, written the same way."""
        has_end = target.lower().endswith(ENDS["note"])
        shown = path if has_end else path.removesuffix(ENDS["note"])
        old = self.path if has_end else self.path.removesuffix(ENDS["note"])
        if "/" not in target:
            here = {dirname(file.path) for file in namesakes}
            # Alone with this name, or the only one next to the note that has the link.
            alone = not namesakes or (dirname(path) == dirname(source) and dirname(source) not in here)
            return shown.split("/")[-1] if alone else shown
        if normpath(f"{dirname(source)}/{target}").lower() == old.lower():
            return relpath(shown, dirname(source))
        # With the folders above the shared one, if the link names them.
        return target[: -len(old)] + shown if target.lower().endswith(old.lower()) else shown

    # -- records --------------------------------------------------------------

    def _list_records(self):
        """Keep the list of records these notes link to: a page shows them as they are in Odoo."""
        Record = self.env["usl.knowledge.record"].sudo()
        for note in self.sudo().filtered(lambda file: file.kind == "note"):
            refs = [note._linked_record(url) for url in set(ADDRESS.findall(note.text or "")) if note._is_ours(url)]
            wanted = {(ref["model"], ref["id"]) for ref in refs if ref and ref["model"] in self.env}
            known = {(link.res_model, link.res_id): link for link in note.record_ids}
            Record.browse([link.id for key, link in known.items() if key not in wanted]).unlink()
            Record.create([{"canvas_id": note.id, "res_model": model, "res_id": res_id} for model, res_id in wanted if (model, res_id) not in known])

    # -- what the live service reports ----------------------------------------

    @api.model
    def _take_report(self, files):
        """Keep what files say. Return the paths to tell again: `later`, once their folder has a project,
        and those with a `new` name. Odoo may have changed that name while this report was on its way: only
        the live service knows, and says so the second time.

        A note renamed in Obsidian or in Git stays the same note here: the service says the
        names it had, or it is a file that is gone and a new one with the same text.
        """
        Files = self.sudo().with_context(active_test=False)
        said = {file["path"]: file for file in files if file["path"].endswith(tuple(ENDS.values())) and "/" in file["path"]}
        known = {file.path: file for file in Files.search([("path", "in", [*said, *(was for file in files for was in file.get("was", ()))])])}
        gone = [*Files._take_names(said, known)]
        # A canvas that is no longer in Git stays: see the live service.
        gone += [known[path] for path, file in said.items() if file["text"] is None and path in known and known[path].kind == "note" and known[path].project_id]
        # Made again later, even with the same text, it is a new one.
        Files.union(*(known[path] for path, file in said.items() if file["text"] is None and path in known and not known[path].project_id)).write({"changed_at": False})
        later, unknown, new, projects = [], [], [], {}
        for path, file in said.items():
            if file["text"] is None:
                continue
            at = datetime.fromtimestamp(file["at"], UTC).replace(tzinfo=None, microsecond=0)
            values = {"text": file["text"], "changed_at": at}
            here = known.get(path)
            if path.endswith(ENDS["note"]) and not (here and here.project_id):
                folder = path.split("/")[0]
                if renamed := next((note for note in gone if file["text"].strip() and note.text == file["text"] and note.path.split("/")[0] == folder), None):
                    if here:
                        here._leave_name()
                    here = renamed
                    gone = [note for note in gone if note != here]
                    here.write({"path": path, "name": self._stem(path)})
            if here and here.project_id:
                if here.text != file["text"]:
                    here.write(values)
                    here._list_records()
                elif here.kind == "canvas" and here.changed_at != at:
                    # Saved again with the same words: a card may be another one now. The search by meaning reads its cards again.
                    here.to_read = True
                continue
            if here and not here._is_made_again(file["text"], at, file.get("stays")):
                continue
            folder = path.split("/")[0]
            if folder not in projects:
                projects[folder] = Files._folder_project(folder)
            if not (project := projects[folder]):
                later.append(path)
            elif here:
                here.write({**values, "active": True, "project_id": project.id})
                here._list_records()
            elif not file.get("new"):
                unknown.append(path)
            else:
                new.append({"name": path.split("/")[-1].removesuffix(ENDS["canvas"]), "project_id": project.id, "path": path, **values})
        for note in gone:
            note.write({"active": False, "project_id": False, "changed_at": False})
        Files.create(new)._list_records()
        return {"later": later, "new": unknown}

    def _leave_name(self, but=()):
        """Take a free name. A page may still be open on a note that was deleted: another one now has its name."""
        used = {path.lower() for path in but}.union(*(self._used_paths(place) for place in {note.path.split("/")[0] for note in self}))
        for note in self:
            path = self._free(note.path.removesuffix(ENDS["note"]), ENDS["note"], used)
            used.add(path.lower())
            note.write({"path": path, "name": self._stem(path)})
        self.flush_recordset(["path"])

    @api.model
    def _take_names(self, said, known):
        """Give notes the names they have in Git, all at once: one may take the name that another one leaves.

        Return those that lost their name with their file.
        """
        names = {}
        for path, file in said.items():
            had = [known[was] for was in file.get("was", ()) if was in known and was.split("/")[0] == path.split("/")[0]]
            note = min((note for note in had if note not in names.values()), key=lambda note: not note.project_id, default=None)
            if note and file["text"] is not None:
                names[path] = note

        def refused(path):
            here, note = known.get(path), names[path]
            # Odoo may know this move already, and somebody made a note with the former name since: it has no file yet.
            return here and here not in names.values() and not (note.project_id and (not here.project_id or note.text is not False))

        while stay := [*filter(refused, names)]:
            for path in stay:
                del names[path]
        moving = self.union(*names.values())
        others = self.union(*(known[path] for path in names if path in known)) - moving
        for note in moving | others:
            known.pop(note.path, None)
        (moving | others)._leave_name(but=names)
        for path, note in names.items():
            note.write({"path": path, "name": self._stem(path)})
            known[path] = note
        return others.filtered(lambda note: note.project_id and note.text is not False)

    def _gone_since(self):
        return (self.deleted_at or self.write_date).replace(tzinfo=UTC).timestamp()

    def _is_made_again(self, text, at, stays=None):
        """Whether a file deleted here is a new one, or one that somebody went on writing in.

        `stays` is the deletion that it outlived in Git. Without a repository, or before it has the list of
        what was deleted, the file of a note stays on the disk too, as the one of a canvas: its time tells.
        What a canvas said was not kept before notes came.
        """
        if self.kind == "note" and (not self.changed_at or (stays or 0) >= self._gone_since()):
            return True
        after = at >= (self.deleted_at or self.write_date).replace(microsecond=0)
        return after and (self.kind == "note" or bool(self.text)) and (self.text or "") != text
