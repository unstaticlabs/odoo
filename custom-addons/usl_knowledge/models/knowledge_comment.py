from odoo import api, fields, models
from odoo.tools import html2plaintext

from . import live_service


class KnowledgeComment(models.Model):
    """A discussion pinned on a canvas. Its messages are Odoo's own."""

    _name = "usl.knowledge.comment"
    _description = "Comment on a Canvas"
    _inherit = ["mail.thread"]
    _mail_post_access = "read"

    name = fields.Char("About", required=True)
    canvas_id = fields.Many2one("usl.knowledge.canvas", required=True, index=True, ondelete="cascade")
    card = fields.Char(help="The card this discussion follows. Its place is then counted from the corner of the card.")
    x = fields.Float()
    y = fields.Float()
    done = fields.Boolean("Resolved")

    def _announce(self, *left):
        """Every open page of the canvas reads its comments again, and those of the files that they `left`."""
        env = self.env
        events = [
            {"model": self._name, "id": comment.id, "field": None, "value": None, "at": 0, "paths": [*{comment.canvas_id.path, *left}], "still": []}
            for comment in self.sudo()
        ]
        env.cr.postcommit.add(lambda: live_service.announce(env, events))

    def write(self, vals):
        left = self.sudo().canvas_id.mapped("path") if "canvas_id" in vals else []
        result = super().write(vals)
        if not {"done", "x", "y", "card", "canvas_id"}.isdisjoint(vals):
            self._announce(*left)
        return result

    def _message_post_after_hook(self, message, msg_vals):
        self._announce()
        return super()._message_post_after_hook(message, msg_vals)

    def _notify_get_recipients(self, message, msg_vals=False, **kwargs):
        """Leave out who followed the discussion and may no longer read the canvas.

        Whoever writes may still name anybody in a message, as on any record.
        """
        found = super()._notify_get_recipients(message, msg_vals, **kwargs)
        named = (msg_vals or {}).get("partner_ids") or message.sudo().partner_ids.ids

        def reads(user):
            return self.with_user(user).with_context(allowed_company_ids=user.company_ids.ids).has_access("read")

        users = self.env["res.users"].sudo()
        return [one for one in found if one["id"] in named or (one["uid"] and reads(users.browse(one["uid"])))]

    def _last_messages(self):
        """Map each discussion that has messages to their number and the last one."""
        messages = self.env["mail.message"].sudo()
        about = [("model", "=", self._name), ("res_id", "in", self.ids), ("message_type", "=", "comment")]
        found = messages._read_group(about, ["res_id"], ["__count", "id:max"])
        # Together, so that Odoo also reads them together.
        last_ones = messages.browse([last for _res_id, _count, last in found])
        return {res_id: (count, last) for (res_id, count, _last), last in zip(found, last_ones, strict=True)}

    def _on_canvas(self):
        """What the pins and the list of the canvas show."""
        said = self._last_messages()
        nothing = (0, self.env["mail.message"])
        shown = []
        for comment in self:
            count, message = said.get(comment.id, nothing)
            # Nobody else sees a discussion before its first message.
            if count or comment.create_uid == self.env.user:
                shown.append({
                    **{name: comment[name] for name in ("id", "name", "card", "x", "y", "done")},
                    "canvas": comment.canvas_id.id,
                    "count": count,
                    "author": message.author_id.name or "",
                    "text": html2plaintext(message.body or "", include_references=False).strip()[:200],
                })
        return shown

    def discard(self):
        """Forget a discussion this person opened without writing anything."""
        self.check_access("read")
        said = self._last_messages()
        self.filtered(lambda comment: comment.id not in said and comment.create_uid == self.env.user).sudo().unlink()

    # -- where a notification leads ----------------------------------------------

    def get_formview_action(self, access_uid=None):
        self.ensure_one()
        action = self.canvas_id.action_open()
        return {**action, "context": {**action["context"], "usl_comment_id": self.id}}

    def _get_access_action(self, access_uid=None, force_website=False):
        self.ensure_one()
        canvas = self.canvas_id
        page = f"project/{canvas.project_id.id}/tasks?view_type=canvas&" if canvas.is_plan else f"{canvas.id}/canvas?"
        return {"type": "ir.actions.act_url", "url": f"/odoo/{page}comment={self.id}", "target": "self"}


class KnowledgeCanvas(models.Model):
    _inherit = "usl.knowledge.canvas"

    comment_ids = fields.One2many("usl.knowledge.comment", "canvas_id")

    def read_comments(self):
        """The comments of this canvas, or of those among several that this person can still open."""
        self._check_person()
        canvases = self._filtered_access("read")
        (canvases or self).check_access("read")
        return canvases.comment_ids.sorted("id")._on_canvas()

    def add_comment(self, name, card, x, y):
        self._enter()
        comment = self.env["usl.knowledge.comment"].with_context(mail_create_nolog=True)
        return comment.create({"canvas_id": self.id, "name": (name or self.name)[:80], "card": card, "x": x, "y": y})._on_canvas()[0]
