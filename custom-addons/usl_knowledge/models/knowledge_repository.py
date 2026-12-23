import logging
import re
import shlex
from datetime import UTC, datetime

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from . import live_service

_logger = logging.getLogger(__name__)

# git@host:owner/name.git, the form a deploy key works with.
ADDRESS = re.compile(r"git@(?P<host>[\w.-]+):(?P<name>[\w.-]+(?:/[\w.-]+)+)")
WEB = re.compile(r"(?:https://|ssh://git@)(?P<host>[\w.-]+)/(?P<name>[\w.-]+(?:/[\w.-]+)+)/?")


class KnowledgeRepository(models.Model):
    """The Git repository that holds the canvases and the notes of a project."""

    _name = "usl.knowledge.repository"
    _description = "Knowledge Git repository"
    _rec_name = "project_id"
    _order = "folder"

    # Empty once the repository or its project is deleted: nobody else gets the folder, with what it holds.
    project_id = fields.Many2one("project.project", index=True, ondelete="set null")
    url = fields.Char("Address", required=True, help="Copied from the page of the repository, for example git@github.com:company/knowledge.git.")
    branch = fields.Char(required=True, default="main")
    folder = fields.Char(readonly=True, help="Where Knowledge keeps this repository. Give the submodule the same name in an Obsidian vault.")
    public_key = fields.Char("Key", readonly=True)
    problem = fields.Selection(
        [
            ("running", "In progress"),
            ("key", "Key to add"),
            ("address", "Address not found"),
            ("write", "Read only"),
            ("branch", "Branch not found"),
            ("network", "Git does not answer"),
            ("large", "Too large"),
            ("service", "Service away"),
            ("host", "Git server changed"),
            ("canvas", "File left out"),
            ("other", "Refused"),
        ],
        readonly=True,
    )
    detail = fields.Char(readonly=True)
    synced_at = fields.Datetime("Last synchronisation", readonly=True)
    advice = fields.Char(compute="_compute_advice")
    key_page = fields.Char(compute="_compute_links")
    submodule = fields.Char("Command", compute="_compute_links")

    _project_unique = models.Constraint("UNIQUE(project_id)", "This project already has a repository.")
    _folder_unique = models.Constraint("UNIQUE(folder)", "This folder already has a repository.")

    @api.depends("problem", "detail")
    def _compute_advice(self):
        said = {
            "running": _("The first synchronisation goes on. Look again in a moment."),
            "key": _("Add the key below on the Git server, with the right to write. Then synchronise."),
            "address": _("There is no repository at this address, or the key below may not open it."),
            "write": _("The key may only read. Give it the right to write on the Git server."),
            "branch": _("This repository has no branch of this name."),
            "network": _("The Git server does not answer. People can go on: their work is sent later."),
            "large": _("The repository takes too long to copy. Take its large files out, for example videos. Then synchronise."),
            "host": _("The Git server no longer shows the same identity. Check why with whoever runs it, then remove this repository here and add it again."),
            "service": _("The canvas service does not answer. People can go on: their work is sent later."),
        }
        for repository in self:
            if repository.problem == "canvas":
                repository.advice = _("Left out: %s. Repair the file or give it a shorter name, then push it again. The rest is up to date.", repository.detail)
            else:
                repository.advice = said.get(repository.problem) or repository.detail

    @api.depends("url", "branch", "folder")
    def _compute_links(self):
        for repository in self:
            found = ADDRESS.fullmatch(repository.url or "")
            page = found and f"https://{found['host']}/{found['name'].removesuffix('.git')}"
            github = found and found["host"] == "github.com"
            repository.key_page = page and page + ("/settings/keys/new" if github else "/-/settings/repository")
            repository.submodule = found and f"git submodule add -b {repository.branch} {repository.url} {shlex.quote(repository.folder or '')}"

    @api.model
    def _address(self, url):
        """Accept what the browser shows, and return what Git needs."""
        url = (url or "").strip()
        if found := WEB.fullmatch(url):
            url = f"git@{found['host']}:{found['name'].removesuffix('.git')}.git"
        return url

    @api.model
    def _same_address(self, one, other):
        return one.removesuffix(".git").lower() == other.removesuffix(".git").lower()

    @api.constrains("url", "branch")
    def _check_address(self):
        for repository in self:
            if not ADDRESS.fullmatch(repository.url):
                raise ValidationError(_("“%s” is not the address of a Git repository. It looks like git@github.com:company/knowledge.git.", repository.url))
            if not re.fullmatch(r"\w[\w./-]*", repository.branch):
                raise ValidationError(_("“%s” is not the name of a branch.", repository.branch))
            others = self.search([("project_id", "!=", False), ("branch", "=", repository.branch), ("id", "!=", repository.id)])
            if taken := others.filtered(lambda other, url=repository.url: self._same_address(other.url, url)):
                raise ValidationError(_("The project “%s” already has this repository. A repository holds one project.", taken[0].project_id.display_name))

    @api.model_create_multi
    def create(self, vals_list):
        Canvas = self.env["usl.knowledge.canvas"]
        given = {}
        for vals in vals_list:
            project = self.env["project.project"].browse(vals.get("project_id"))
            if not project:
                raise ValidationError(_("Choose the project whose canvases and notes the repository holds."))
            vals["url"] = self._address(vals.get("url"))
            vals["folder"] = Canvas._project_folder(project, given)
            given[f"{vals['folder'].lower()}/"] = project
            # Until a project kept its folder, a canvas made after a new name went to another one.
            elsewhere = Canvas.sudo().search([("project_id", "=", project.id), ("path", "not =like", f"{vals['folder']}/%")])
            if elsewhere:
                raise UserError(_(
                    "These canvases are from another name of the project, in a folder that the repository would not have: %s. "
                    "Copy what they hold to a new canvas and delete them, then add the repository.",
                    ", ".join(elsewhere.mapped("name")),
                ))
        # The project has canvases in this folder: it takes the repository that was removed there again.
        removed = self.search([("folder", "in", [vals["folder"] for vals in vals_list]), ("project_id", "=", False)])
        super(KnowledgeRepository, removed).unlink()
        repositories = super().create(vals_list)
        repositories.flush_recordset()
        repositories._sync(again=True)
        return repositories

    def write(self, vals):
        if "url" in vals:
            vals["url"] = self._address(vals["url"])
        if vals.get("project_id") and any(repository.project_id.id != vals["project_id"] for repository in self):
            raise UserError(_("The folder of a repository belongs to one project. Remove this one and add another."))
        result = super().write(vals)
        if vals.keys() & {"url", "branch"}:
            self.flush_recordset()
            self._sync()
        return result

    def unlink(self):
        """Stop the synchronisation. The canvases and the repository stay as they are.

        The record stays too, without a project, as the one of a deleted canvas does.
        """
        self.check_access("unlink")
        self.sudo().write({"project_id": False})
        self._sync()
        return True

    def action_sync(self):
        self.check_access("write")
        self._sync(again=True)

    @api.model
    def _sync(self, again=False):
        """Give the live service the list, and note how each repository does.

        `again`: somebody asks for it, also after the repository was too large.
        """
        repositories = self.sudo().search([("project_id", "!=", False)])
        Canvas = self.env["usl.knowledge.canvas"].sudo()
        wanted = [
            {
                "folder": each.folder, "url": each.url, "branch": each.branch, "again": again,
                "deleted": Canvas._deleted_in(each.folder).mapped("path"),
            }
            for each in repositories
        ]
        try:
            found = live_service.repositories(self.env, wanted)
        except (requests.RequestException, UserError) as error:
            _logger.warning("The live service did not take the list of repositories: %s", error)
            repositories.write({"problem": "service"})
            return
        for repository in repositories:
            said = found[repository.folder]
            synced = said.get("synced")
            repository.write({
                "public_key": said["key"],
                "problem": said["problem"],
                "detail": said["detail"],
                "synced_at": datetime.fromtimestamp(synced, UTC).replace(tzinfo=None) if synced else False,
            })
            repository._add_canvases(said["canvases"])

    def _add_canvases(self, paths):
        """Show in Odoo the canvases that came from Git."""
        self.ensure_one()
        Canvas = self.env["usl.knowledge.canvas"].sudo()
        # Somebody made or changed these in Git after they were deleted here.
        Canvas._deleted_in(self.folder).filtered(lambda canvas: canvas.path in paths).write({"active": True, "project_id": self.project_id.id})
        known = Canvas.with_context(active_test=False).search([("path", "in", paths)]).mapped("path")
        Canvas.create([
            {"name": path.split("/")[-1].removesuffix(".canvas"), "project_id": self.project_id.id, "path": path}
            for path in paths if path not in known
        ])

    @api.model
    def _cron_sync(self):
        # Also without any repository: the last one may have gone with its project.
        if live_service.is_set_up():
            self._sync()
