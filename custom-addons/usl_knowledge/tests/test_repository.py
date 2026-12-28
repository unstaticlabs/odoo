import re
import time
from unittest.mock import patch

import requests

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools import mute_logger

from odoo.addons.base.tests.test_ir_cron import CronMixinCase
from odoo.addons.usl_knowledge.models import live_service

LOG = "odoo.addons.usl_knowledge.models.knowledge_repository"


@tagged("post_install", "-at_install")
class TestRepository(TransactionCase, CronMixinCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = new_test_user(cls.env, "repository-admin", groups="base.group_system,project.group_project_user")
        cls.member = new_test_user(cls.env, "repository-member", groups="project.group_project_manager")
        cls.project, cls.other = cls.env["project.project"].create([{"name": "Studio"}, {"name": "Studio"}])
        cls.Repository = cls.env["usl.knowledge.repository"].with_user(cls.admin)

    def setUp(self):
        super().setUp()
        self.asked, self.said = [], {}
        self.startPatch(live_service, "repositories", self.answer)

    def startPatch(self, *arguments):
        patcher = patch.object(*arguments)
        patcher.start()
        self.addCleanup(patcher.stop)

    def answer(self, env, wanted):
        """What the live service says about each repository."""
        self.asked.append(wanted)
        same = {"key": "ssh-ed25519 AAAA usl-knowledge", "problem": None, "detail": "", "synced": time.time(), "canvases": []}
        return {each["folder"]: {**same, **self.said.get(each["folder"], {})} for each in wanted}

    def link(self, **values):
        return self.Repository.create({"project_id": self.project.id, "url": "git@github.com:demo/studio.git", **values})

    def test_the_address_of_the_browser_is_enough(self):
        shown = {
            "https://github.com/demo/studio": "git@github.com:demo/studio.git",
            " https://github.com/demo/studio.git ": "git@github.com:demo/studio.git",
            "https://gitlab.com/demo/group/studio/": "git@gitlab.com:demo/group/studio.git",
            "ssh://git@example.com/demo/studio.git": "git@example.com:demo/studio.git",
            "git@github.com:demo/studio.git": "git@github.com:demo/studio.git",
        }
        for given, kept in shown.items():
            self.assertEqual(self.Repository._address(given), kept)
        repository = self.link(url="https://github.com/demo/studio")
        self.assertEqual(repository.key_page, "https://github.com/demo/studio/settings/keys/new")
        self.assertEqual(repository.submodule, "git submodule add -b main git@github.com:demo/studio.git Studio")
        self.assertEqual(self.asked[-1], [{"folder": "Studio", "url": "git@github.com:demo/studio.git", "branch": "main", "again": True, "deleted": [], "since": {}}])
        self.Repository._sync()
        self.assertFalse(self.asked[-1][0]["again"], "only when somebody asks for it")
        repository.branch = "team"
        self.assertIn("-b team ", repository.submodule)

    def test_only_an_address_that_a_key_opens(self):
        for url in ("ext::sh -c id", "--upload-pack=id", "/data/files", "file:///data", "git@host", "git@github.com:a/b c", "https://user:secret@example.com/a/b"):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                self.link(url=url)
        for branch in ("--force", "a b", "a:b"):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                self.link(branch=branch)

    def test_each_problem_says_what_to_do(self):
        repository = self.link()
        self.assertFalse(repository.problem or repository.advice)
        self.assertTrue(repository.synced_at)
        for problem, _label in repository._fields["problem"].selection:
            self.said["Studio"] = {"problem": problem, "detail": "fatal: said Git" if problem == "other" else ""}
            repository.action_sync()
            self.assertTrue(repository.advice, problem)
        self.assertEqual(repository.advice, "fatal: said Git")
        self.said["Studio"] = {"problem": "canvas", "detail": "Vision.canvas"}
        repository.action_sync()
        self.assertIn("Vision.canvas", repository.advice)

    def test_the_service_being_away_stops_nobody(self):
        self.startPatch(live_service, "repositories", lambda env, wanted: (_ for _ in ()).throw(requests.ConnectionError("away")))
        with mute_logger(LOG):
            repository = self.link()
        self.assertEqual((repository.problem, repository.folder), ("service", "Studio"))

    def test_canvases_that_came_from_git_show_in_the_project(self):
        Canvas = self.env["usl.knowledge.canvas"]
        here, deleted = Canvas.create([{"name": name, "project_id": self.project.id} for name in ("Vision", "Old")])
        deleted.unlink()
        self.said["Studio"] = {"canvases": [here.path, "Studio/Plan.canvas", "Studio/2027/plan.canvas"]}
        self.link()
        self.env["usl.knowledge.repository"]._sync()
        self.assertEqual(self.asked[-1][0]["deleted"], [deleted.path])
        found = Canvas.search([("project_id", "=", self.project.id)])
        self.assertEqual(sorted(found.mapped("path")), ["Studio/2027/plan.canvas", "Studio/Plan.canvas", "Studio/Vision.canvas"])
        self.assertEqual(sorted(found.mapped("name")), ["Plan", "Vision", "plan"])
        # Made again in Obsidian, the deleted one is back.
        self.said["Studio"]["canvases"].append(deleted.path)
        self.env["usl.knowledge.repository"]._sync()
        self.assertEqual((deleted.active, deleted.project_id), (True, self.project))
        self.env["usl.knowledge.repository"]._sync()
        self.assertEqual(self.asked[-1][0]["deleted"], [])
        # Also when only a capital letter tells it from one that was deleted.
        here.unlink()
        self.said["Studio"]["canvases"] = ["Studio/vision.canvas"]
        self.env["usl.knowledge.repository"]._sync()
        self.assertIn("vision", Canvas.search([("project_id", "=", self.project.id)]).mapped("name"))

    def test_a_repository_holds_one_project(self):
        self.link()
        for url in ("git@github.com:demo/studio.git", "https://github.com/Demo/studio"):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                self.link(project_id=self.other.id, url=url)
        other = self.link(project_id=self.other.id, branch="other")
        with self.assertRaises(ValidationError), self.cr.savepoint():
            other.branch = "main"

    def test_a_folder_keeps_one_project(self):
        self.link()
        other = self.env["usl.knowledge.canvas"].create({"name": "Vision", "project_id": self.other.id})
        self.assertEqual(other.path, "Studio 2/Vision.canvas")
        # Also once the project has another name.
        self.project.name = "Atelier"
        mine = self.env["usl.knowledge.canvas"].create({"name": "Vision", "project_id": self.project.id})
        self.assertEqual(mine.path, "Studio/Vision.canvas")
        second = self.Repository.create({"project_id": self.other.id, "url": "git@github.com:demo/second.git"})
        self.assertEqual(second.folder, "Studio 2")
        with self.assertRaises(UserError):
            second.project_id = self.project

    def test_a_renamed_project_keeps_its_folder(self):
        Canvas = self.env["usl.knowledge.canvas"]
        Canvas.create({"name": "Vision", "project_id": self.project.id})
        self.project.name = "Atelier"
        self.assertEqual(Canvas.create({"name": "Plan", "project_id": self.project.id}).path, "Studio/Plan.canvas")
        self.assertEqual(self.link().folder, "Studio")

    def test_a_canvas_in_another_folder_is_not_forgotten(self):
        Canvas = self.env["usl.knowledge.canvas"]
        Canvas.create({"name": "Vision", "project_id": self.project.id})
        stray = Canvas.create({"name": "Plan", "project_id": self.project.id, "path": "Grand Studio/Plan.canvas"})
        with self.assertRaisesRegex(UserError, "Plan"):
            self.link()
        stray.unlink()
        self.assertEqual(self.link().folder, "Studio")

    def test_the_list_follows_what_is_removed(self):
        repository = self.link()
        repository.branch = "team"
        self.assertEqual(self.asked[-1][0]["branch"], "team")
        repository.unlink()
        self.assertEqual(self.asked[-1], [])

    def test_a_removed_repository_keeps_its_folder(self):
        removed = self.link()
        removed.unlink()
        other = self.link(project_id=self.other.id)
        self.assertEqual(other.folder, "Studio 2")
        # Also when the project went first.
        self.other.unlink()
        self.assertFalse(other.project_id)
        self.Repository._sync()
        self.assertEqual(self.asked[-1], [])
        third = self.env["project.project"].create({"name": "Studio"})
        canvases = self.env["usl.knowledge.canvas"].create([{"name": "V", "project_id": third.id}, {"name": "V"}])
        self.assertEqual(canvases.mapped("path"), ["Studio 3/V.canvas", "Canvas/V.canvas"])
        # Added again to a project that has canvases there, it is the same folder.
        first = self.link(project_id=third.id)
        first.unlink()
        again = self.link(project_id=third.id)
        self.assertEqual((again.folder, first.exists()), ("Studio 3", self.Repository))

    def test_one_repository_holds_all_projects(self):
        Canvas = self.env["usl.knowledge.canvas"]
        here, gone = Canvas.create([{"name": name, "project_id": self.project.id} for name in ("Vision", "Old")])
        gone.unlink()
        club, twin, _twin = self.env["project.project"].create([{"name": name} for name in ("Club", "Twin", "Twin")])
        self.said[""] = {"canvases": [
            here.path, "Studio/Plan.canvas", "Club/2027/First.canvas", "Twin/Whose.canvas", "Nobody/Idea.canvas", "Loose.canvas",
        ]}
        everything = self.link(project_id=False, url="git@github.com:demo/knowledge.git")
        self.assertEqual((everything.with_context(lang="en_US").display_name, everything.folder), ("All projects", False))
        self.assertEqual(everything.submodule, "git submodule add -b main git@github.com:demo/knowledge.git Knowledge")
        [sent] = self.asked[-1]
        self.assertEqual((sent["folder"], sent["url"], sent["again"]), ("", "git@github.com:demo/knowledge.git", True))
        self.assertIn(gone.path, sent["deleted"])
        self.assertEqual(sorted(Canvas.search([("project_id", "=", self.project.id)]).mapped("name")), ["Plan", "Vision"])
        self.assertEqual(Canvas.search([("project_id", "=", club.id)]).path, "Club/2027/First.canvas")
        self.assertFalse(Canvas.search([("path", "in", ["Twin/Whose.canvas", "Nobody/Idea.canvas", "Loose.canvas"])]), "nobody knows whose they are")
        # A project of this name takes them later.
        nobody = self.env["project.project"].create({"name": "Nobody"})
        twin.name = "Only one"
        self.Repository._sync()
        self.assertEqual(Canvas.search([("project_id", "=", nobody.id)]).path, "Nobody/Idea.canvas")
        self.assertEqual(Canvas.search([("path", "=", "Twin/Whose.canvas")]).project_id.name, "Twin")
        # The folder of a project that is gone is for nobody else.
        nobody.unlink()
        again = self.env["project.project"].create({"name": "Nobody"})
        self.said[""]["canvases"].append("Nobody/New.canvas")
        self.Repository._sync()
        self.assertFalse(Canvas.search([("project_id", "=", again.id)]))
        self.assertLess({gone.path, "Nobody/Idea.canvas"}, {*self.asked[-1][0]["deleted"], ""})
        everything.unlink()
        self.assertFalse(everything.exists())
        self.assertEqual(self.asked[-1], [])

    def test_a_canvas_made_again_in_git_goes_back_to_its_project(self):
        Canvas = self.env["usl.knowledge.canvas"]
        _here, deleted = Canvas.create([{"name": name, "project_id": self.project.id} for name in ("Vision", "Old")])
        deleted.unlink()
        self.said[""] = {"canvases": [deleted.path]}
        self.link(project_id=False)
        self.assertEqual((deleted.active, deleted.project_id), (True, self.project))

    def test_a_folder_without_canvas_stays_the_one_of_its_project(self):
        Canvas = self.env["usl.knowledge.canvas"]
        last = Canvas.create({"name": "Vision", "project_id": self.project.id})
        self.said[""] = {"canvases": [last.path]}
        everything = self.link(project_id=False)
        last.unlink()
        self.said[""]["canvases"] = ["Studio/New.canvas"]
        self.Repository._sync()
        self.assertEqual(Canvas.search([("path", "=", "Studio/New.canvas")]).project_id, self.project)
        Canvas.search([("project_id", "=", self.project.id)]).unlink()
        # Changed in Git since then, or made again.
        self.said[""]["canvases"] = [last.path]
        self.Repository._sync()
        self.assertEqual((last.active, last.project_id), (True, self.project))
        last.unlink()
        # Also here, and once the project has another name.
        self.project.name = "Atelier"
        self.assertEqual(Canvas.create({"name": "Plan", "project_id": self.project.id}).path, "Studio/Plan.canvas")
        # The repository of a project without canvas, too.
        everything.unlink()
        self.link(project_id=self.other.id).unlink()
        self.said[""]["canvases"] = ["Studio 2/Idea.canvas"]
        self.link(project_id=False)
        self.assertEqual(Canvas.search([("path", "=", "Studio 2/Idea.canvas")]).project_id, self.other)

    def test_nobody_chooses_the_folder_of_another_project(self):
        Canvas = self.env["usl.knowledge.canvas"].with_user(self.member)
        mine = Canvas.create({"name": "Vision", "project_id": self.project.id, "deleted_from_id": self.other.id})
        mine |= Canvas.with_context(default_deleted_from_id=self.other.id).create({"name": "Plan", "project_id": self.project.id})
        self.assertFalse(mine.deleted_from_id)
        with self.assertRaises(AccessError):
            mine.deleted_from_id = self.other
        self.assertEqual(Canvas.create({"name": "Vision", "project_id": self.other.id}).path, "Studio 2/Vision.canvas")
        # Deleting twice forgets nothing.
        mine.unlink()
        mine.sudo().write({"project_id": False})
        self.assertEqual(mine.sudo().deleted_from_id, self.project)

    def test_a_folder_goes_to_the_project_that_people_see_under_its_name(self):
        """Whoever starts the synchronisation, and whatever language they read."""
        Canvas = self.env["usl.knowledge.canvas"]
        self.env["res.lang"]._activate_lang("fr_FR")
        people = self.env["res.users"].search([("share", "=", False)])
        Project = self.env["project.project"].with_context(lang="fr_FR")
        renamed, ops, first, second = Project.create([{"name": name} for name in ("Direction", "Kinkajou / Ops", "Double", "Seul")])
        renamed.with_context(lang="en_US").name = "Management"
        self.said[""] = {"canvases": [f"{folder}/V.canvas" for folder in ("Management", "Direction", "Kinkajou Ops", "Double")]}
        everything = self.link(project_id=False)

        def found(language):
            people.lang = language
            Canvas.search([("path", "=like", "%/V.canvas")]).unlink()
            self.env.cr.execute("DELETE FROM usl_knowledge_canvas WHERE path LIKE '%/V.canvas'")
            self.env.invalidate_all()
            self.Repository.with_context(lang=None)._sync()
            return {canvas.path.split("/")[0]: canvas.project_id for canvas in Canvas.search([("path", "=like", "%/V.canvas")])}

        self.assertEqual(found("fr_FR"), {"Direction": renamed, "Kinkajou Ops": ops, "Double": first})
        # People who read English see another name.
        self.assertEqual(found("en_US"), {"Management": renamed, "Kinkajou Ops": ops, "Double": first})
        # Two projects could have it: nobody knows.
        people.lang = "fr_FR"
        second.name = "Double"
        self.assertEqual(found("fr_FR"), {"Direction": renamed, "Kinkajou Ops": ops})
        self.assertTrue(everything.exists())

    def test_a_project_has_its_own_repository_beside_the_one_of_all(self):
        Canvas = self.env["usl.knowledge.canvas"]
        mine, other = Canvas.create([{"name": "Old", "project_id": project.id} for project in (self.project, self.other)])
        paths = mine.path, other.path
        (mine | other).unlink()
        everything = self.link(project_id=False, url="git@github.com:demo/knowledge.git")
        self.assertLessEqual({*paths}, {*self.asked[-1][0]["deleted"]})
        self.said["Studio"] = {"canvases": ["Studio/Plan.canvas"]}
        own = self.link()
        sent = {each["folder"]: each for each in self.asked[-1]}
        self.assertEqual({folder: each["url"] for folder, each in sent.items()}, {"": everything.url, "Studio": own.url})
        # Each one hears of its own files only.
        self.assertEqual(sent["Studio"]["deleted"], [paths[0]])
        self.assertIn(paths[1], sent[""]["deleted"])
        self.assertNotIn(paths[0], sent[""]["deleted"])
        self.assertEqual(Canvas.search([("path", "=", "Studio/Plan.canvas")]).project_id, self.project)
        own.unlink()
        self.assertEqual([each["folder"] for each in self.asked[-1]], [""])

    def test_one_repository_is_for_all_projects_and_no_one_shares_an_address(self):
        self.link(project_id=False, url="git@github.com:demo/knowledge.git")
        with self.assertRaisesRegex(ValidationError, "demo/knowledge"), self.cr.savepoint():
            self.link(project_id=False, url="git@github.com:demo/second.git")
        with self.assertRaisesRegex(ValidationError, "demo/knowledge"), self.cr.savepoint():
            self.Repository.create({"url": "git@github.com:demo/second.git"})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.link(url="git@github.com:demo/knowledge.git")
        mine = self.link()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            mine.url = "https://github.com/demo/knowledge"

    def test_a_canvas_deleted_in_odoo_leaves_soon(self):
        canvas = self.env["usl.knowledge.canvas"].create({"name": "Vision", "project_id": self.project.id})
        self.link(project_id=False)
        with self.capture_triggers("usl_knowledge.cron_repositories") as asked:
            canvas.unlink()
        self.assertEqual(len(asked.records), 1)

    def test_only_an_administrator_sees_them(self):
        repository = self.link()
        with self.assertRaises(AccessError):
            repository.with_user(self.member).read(["url"])
        with self.assertRaises(AccessError):
            repository.with_user(self.member).action_sync()

    def test_the_list_is_signed(self):
        self.doCleanups()
        sent = {}

        def post(url, data, timeout):
            sent.update(url=url, claims=live_service.read_pass(self.env, data))
            answer = requests.Response()
            answer.status_code, answer._content = 200, b"{}"
            return answer

        with patch.dict("os.environ", {"USL_KNOWLEDGE_LIVE_URL": "http://live/"}), patch.object(requests, "post", post):
            self.assertEqual(live_service.repositories(self.env, []), {})
        self.assertEqual(sent["url"], "http://live/repositories")
        self.assertEqual(sent["claims"]["aud"], "repositories")
        self.assertTrue(re.fullmatch(r"\d+", str(sent["claims"]["exp"])))
