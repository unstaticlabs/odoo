import json
from datetime import UTC
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tools import SQL, file_open

from .test_canvas_read import LIVE, ReadCase, card
from odoo.addons.usl_knowledge.models import knowledge_search, live_service

MODEL = ("http://model.invalid", "fixture", "b" * 64)
KEY = "rpc:usl.knowledge.canvas.mcp_search_cards"
# Words of the same subject point the same way: heat, then meetings, then money.
LEXICON = {
    "hot": (0, 1), "oven": (0, 1), "kiln": (0, 1), "degrees": (0, 1), "heat": (0, 1),
    "meeting": (1, 0.3), "decided": (1, 1),
    "budget": (2, 1), "party": (2, 1),
}
QUESTION = "How hot does the oven get?"


def meaning(model, texts, interactive=False):
    def vector(text):
        found = [0.0] * 1024
        for word, (subject, weight) in LEXICON.items():
            if word in text.lower():
                found[subject] += weight
        found[-1] = 0.0 if any(found) else 1.0
        return found
    return [vector(text) for text in texts]


def zone(identifier, label, x, y, width, height):
    return {"id": identifier, "type": "group", "label": label, "x": x, "y": y, "width": width, "height": height}


def record(identifier, task, x=0, y=0, text="[A task](https://odoo.test/odoo/project.task/1)"):
    return card(identifier, x, y, text=text, **{"x-odoo": {"model": "project.task", "id": task.id}})


def answering(boards, env):
    """The live service: each canvas as `boards` holds it under its file."""
    def post(url, data, timeout):
        said = boards.get(live_service.read_pass(env, data)["path"], {"nodes": [], "edges": []})
        return Mock(status_code=200, ok=True, **{"json.return_value": json.loads(json.dumps(said))})
    return post


def saved_words(nodes):
    """What the live service reports of a canvas: the words of its cards and the names of its zones."""
    return "\n\n".join(node.get("text") or node.get("label") or "" for node in nodes)


class SearchCase(ReadCase):
    """Several canvases, each with what its file says, and a model of meaning when a test asks for it."""

    def setUp(self):
        super().setUp()
        self.boards = {}
        self.post.side_effect = answering(self.boards, self.env)
        self.Passage = self.env["usl.knowledge.passage"]

    def board(self, canvas, *nodes):
        self.boards[canvas.path] = {"nodes": list(nodes), "edges": []}
        canvas.sudo().text = saved_words(nodes)

    def with_meaning(self):
        if not self.Passage._has_vectors():
            self.skipTest("The database has no pgvector")
        self.enterContext(patch.object(knowledge_search, "_configured_model", return_value=MODEL))
        self.embed = self.enterContext(patch.object(knowledge_search, "_embeddings", side_effect=meaning))
        self.enterContext(patch.object(type(self.env["ir.cron"]), "_commit_progress", return_value=100))

    def without_meaning(self):
        self.enterContext(patch.object(knowledge_search, "_configured_model", return_value=None))

    def index(self):
        self.Passage._cron_read()

    def parts(self, canvas):
        return sorted((part.card_key, part.heading, part.text) for part in self.Passage.search([("canvas_id", "=", canvas.id)]))

    def search(self, user, query, **asked):
        return self.env["usl.knowledge.canvas"].with_user(user).mcp_search_cards(query, **asked)

    def found(self, said):
        return [one["id"] for one in said["cards"]]

    def read_paths(self):
        return [live_service.read_pass(self.env, call.kwargs["data"])["path"] for call in self.post.call_args_list]


@tagged("post_install", "-at_install")
class TestCanvasIndex(SearchCase):
    def test_each_text_card_is_one_passage(self):
        self.with_meaning()
        self.board(
            self.canvas,
            zone("z-all", "Workshop", 0, 0, 2000, 2000),
            card("c-kiln", text="The kiln reaches 1240 degrees."),
            card("c-shelf", 300, text="Kiln shelf ordered after the meeting."),
            card("c-party", 600, text="Budget for the summer party."),
            record("c-task", self.task, 900, text="[Plan the week](https://odoo.test/odoo/project.task/1)"),
            {"id": "c-file", "type": "file", "file": "Demo studio/Kiln.md", "x": 0, "y": 300, "width": 400, "height": 400},
            {"id": "c-link", "type": "link", "url": "https://example.com/kiln", "x": 0, "y": 800, "width": 400, "height": 400},
            card("c-empty", 1200, text="  \n"),
        )
        note = self.env["usl.knowledge.canvas"].create({"name": "Firing", "kind": "note", "project_id": self.project.id})
        note.text = "# Firing\n\nSlowly.\n\n## Night\n\n" + "The kiln cools down. " * 20
        self.index()
        self.assertEqual(self.parts(self.canvas), [
            ("c-kiln", "Vision", "The kiln reaches 1240 degrees."),
            ("c-party", "Vision", "Budget for the summer party."),
            ("c-shelf", "Vision", "Kiln shelf ordered after the meeting."),
        ])
        # A note keeps its passages by heading, without a card.
        self.assertEqual([(key, heading) for key, heading, _text in self.parts(note)], [(False, "Firing"), (False, "Firing > Night")])
        self.assertFalse(self.env.execute_query(SQL(
            "SELECT id FROM usl_knowledge_passage WHERE embedding_model IS DISTINCT FROM %s", MODEL[2],
        )))

        # Only the card whose text changed goes to the model again.
        kept = self.Passage.search([("canvas_id", "=", self.canvas.id), ("card_key", "in", ["c-kiln", "c-party"])])
        self.embed.reset_mock()
        nodes = self.boards[self.canvas.path]["nodes"]
        nodes[2] = card("c-shelf", 300, text="Kiln shelf ordered after the long meeting.")
        self.board(self.canvas, *nodes)
        self.index()
        self.assertEqual([text for call in self.embed.call_args_list for text in call.args[1]], ["Vision\n\nKiln shelf ordered after the long meeting."])
        self.assertEqual(len(kept.exists()), 2)

    def test_the_plan_gives_only_its_own_text_cards(self):
        self.with_meaning()
        plan = self.env["usl.knowledge.canvas"].sudo().create({"name": "Plan", "project_id": self.project.id, "is_plan": True})
        self.board(
            plan,
            zone("board-12", "Vision", 0, 0, 900, 900),
            card("own", 2000, 0, text="Our own idea about the kiln."),
            record("task-3", self.task, 2000, 300, text="A task about the kiln"),
        )
        self.index()
        self.assertEqual(self.parts(plan), [("own", "Plan", "Our own idea about the kiln.")])

    def test_a_canvas_indexed_before_its_cards_is_read_again_once(self):
        """No migration: the job finds the canvases whose passages have no card, and reads each once."""
        self.with_meaning()
        roadmap = self.env["usl.knowledge.canvas"].create({"name": "Roadmap", "project_id": self.project.id})
        self.board(self.canvas, card("c-kiln", text="The kiln reaches 1240 degrees."))
        self.board(roadmap, card("c-road", text="Decided: glaze in spring."))
        note = self.env["usl.knowledge.canvas"].create({"name": "Firing", "kind": "note", "project_id": self.project.id})
        note.text = "The kiln cools down."
        # As the index was before: the saved words of each canvas, cut as a note.
        old = self.Passage.create([{"canvas_id": one.id, "heading": one.name, "text": one.text} for one in (self.canvas, roadmap)])
        (self.canvas | roadmap | self.private_canvas).to_read = False

        self.post.side_effect = requests.ConnectionError("down")
        self.index()
        # One try, then the job stops until its next run: it keeps what it has.
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(len(old.exists()), 2)
        # The notes do not wait for the canvases.
        self.assertEqual(self.parts(note), [(False, "Firing", "The kiln cools down.")])

        self.post.side_effect = answering(self.boards, self.env)
        self.index()
        self.assertFalse(old.exists())
        self.assertEqual(self.parts(self.canvas), [("c-kiln", "Vision", "The kiln reaches 1240 degrees.")])
        self.assertEqual(self.parts(roadmap), [("c-road", "Roadmap", "Decided: glaze in spring.")])
        self.assertCountEqual(self.read_paths()[1:], [self.canvas.path, roadmap.path])
        # Once.
        self.post.reset_mock()
        self.index()
        self.post.assert_not_called()

    def test_a_card_replaced_by_one_with_the_same_words_is_read_again(self):
        """The saved words do not change, but the card does: the canvas is read again."""
        self.with_meaning()
        self.board(self.canvas, card("c-kiln", text="The kiln reaches 1240 degrees."))
        self.index()
        Files = self.env["usl.knowledge.canvas"]
        saved = int(self.canvas.changed_at.replace(tzinfo=UTC).timestamp())
        # The same report again, as after a restart of the live service: nothing to read.
        Files._take_report([{"path": self.canvas.path, "text": self.canvas.text, "at": saved}])
        self.assertFalse(self.canvas.to_read)
        # Somebody replaces the card with another one of the same words, and saves.
        self.boards[self.canvas.path]["nodes"] = [card("c-copy", text="The kiln reaches 1240 degrees.")]
        Files._take_report([{"path": self.canvas.path, "text": self.canvas.text, "at": saved + 60}])
        self.index()
        self.assertEqual(self.parts(self.canvas), [("c-copy", "Vision", "The kiln reaches 1240 degrees.")])
        self.assertEqual(self.found(self.search(self.member, QUESTION)), ["c-copy"])

    def test_a_card_with_a_nul_character_is_kept_without_it(self):
        """A database does not hold NUL: the card loses it, and the other files of the run are read."""
        self.with_meaning()
        roadmap = self.env["usl.knowledge.canvas"].create({"name": "Roadmap", "project_id": self.project.id})
        self.board(self.canvas, card("c-kiln", text="The kiln reaches 1240 degrees."))
        self.board(roadmap, card("c-road", text="Decided: glaze in spring."))
        # Its saved words have none: the live service takes it out of its report.
        self.boards[self.canvas.path]["nodes"][0]["text"] = "The kiln\x00 reaches 1240 degrees."
        self.index()
        self.assertEqual(self.parts(self.canvas), [("c-kiln", "Vision", "The kiln reaches 1240 degrees.")])
        self.assertEqual(self.parts(roadmap), [("c-road", "Roadmap", "Decided: glaze in spring.")])

    def with_a_note_and_a_roadmap(self):
        """A note and a second canvas, read in the same run as `self.canvas`."""
        roadmap = self.env["usl.knowledge.canvas"].create({"name": "Roadmap", "project_id": self.project.id})
        note = self.env["usl.knowledge.canvas"].create({"name": "Firing", "kind": "note", "project_id": self.project.id})
        note.text = "The kiln cools down."
        self.board(roadmap, card("c-road", text="Decided: glaze in spring."))
        return note, roadmap

    def assert_all_read(self, note, roadmap):
        self.assertEqual(self.parts(note), [(False, "Firing", "The kiln cools down.")])
        self.assertEqual(self.parts(roadmap), [("c-road", "Roadmap", "Decided: glaze in spring.")])
        self.assertFalse((self.canvas | note | roadmap).filtered("to_read"))

    def test_an_identifier_with_a_nul_character_never_stops_the_run(self):
        """The database cannot hold it, and cleaned it would be another card's: that card gets no passage."""
        self.with_meaning()
        note, roadmap = self.with_a_note_and_a_roadmap()
        self.board(self.canvas, card("c-kiln", text="The kiln reaches 1240 degrees."), card("c-shelf", 300, text="Kiln shelf ordered after the meeting."))
        # As the live service gives it for a file that holds one.
        self.boards[self.canvas.path]["nodes"][0]["id"] = "c-\x00kiln"
        self.index()
        self.assertEqual(self.parts(self.canvas), [("c-shelf", "Vision", "Kiln shelf ordered after the meeting.")])
        self.assert_all_read(note, roadmap)

    def test_half_of_a_two_part_sign_never_stops_the_run(self):
        """A text loses what the database cannot hold, as the live service does for the saved words."""
        self.with_meaning()
        note, roadmap = self.with_a_note_and_a_roadmap()
        self.board(self.canvas, card("c-kiln", text="The kiln reaches 1240 degrees."))
        self.boards[self.canvas.path]["nodes"][0]["text"] = "The kiln \ud83d reaches 1240 degrees."
        self.index()
        self.assertEqual(self.parts(self.canvas), [("c-kiln", "Vision", "The kiln ? reaches 1240 degrees.")])
        self.assert_all_read(note, roadmap)

    def refusing(self, refusals):
        """The live service, which answers for the files of `refusals` with what they give."""
        answer = answering(self.boards, self.env)

        def post(url, data, timeout):
            return refusals.get(live_service.read_pass(self.env, data)["path"]) or answer(url, data, timeout)
        self.post.side_effect = post

    def test_a_canvas_the_service_cannot_give_does_not_hold_back_the_others(self):
        self.with_meaning()
        note, roadmap = self.with_a_note_and_a_roadmap()
        bowls = self.env["usl.knowledge.canvas"].create({"name": "Bowls", "project_id": self.project.id})
        self.board(self.canvas, card("c-kiln", text="The kiln reaches 1240 degrees."))
        self.board(bowls, card("c-bowl", text="Budget for the bowls party."))
        old = self.Passage.create({"canvas_id": self.canvas.id, "heading": "Vision", "text": "The kiln reaches 1200 degrees."})
        # The service answers, but cannot give these two: an error, and a body that is no canvas.
        self.refusing({
            self.canvas.path: Mock(status_code=503, ok=False),
            bowls.path: Mock(status_code=200, ok=True, **{"json.return_value": {"nodes": "The kiln", "edges": []}}),
        })
        with self.assertLogs(knowledge_search.__name__, "WARNING") as logged:
            for _run in range(3):
                self.index()
        self.assertEqual(self.parts(roadmap), [("c-road", "Roadmap", "Decided: glaze in spring.")])
        self.assertEqual(self.parts(note), [(False, "Firing", "The kiln cools down.")])
        self.assertFalse((note | roadmap).filtered("to_read"))
        # They keep what they had, and wait: each run asks for them once.
        self.assertEqual(self.parts(self.canvas), [(False, "Vision", "The kiln reaches 1200 degrees.")])
        self.assertTrue(old.exists() and self.canvas.to_read and bowls.to_read)
        paths = self.read_paths()
        self.assertEqual([paths.count(one.path) for one in (self.canvas, bowls, roadmap)], [3, 3, 1])
        # Their number only: neither what they say nor where the service is.
        self.assertCountEqual(
            [line.split(":", 2)[2] for line in logged.output],
            [f"The live service cannot give canvas {one.id} to be read by meaning: it waits for the next run." for one in (self.canvas, bowls) for _run in range(3)],
        )
        # Whoever reads the canvas gets the same error as before.
        with self.assertRaises(UserError) as caught:
            self.env["usl.knowledge.canvas"].with_user(self.member).mcp_read(self.canvas.id)
        self.assertIs(type(caught.exception), UserError)
        self.assertEqual(str(caught.exception), "The canvas service could not read this canvas. Try again in a moment.")

    def test_a_service_that_refuses_every_canvas_is_not_asked_for_each(self):
        self.with_meaning()
        self.env["usl.knowledge.canvas"].with_context(active_test=False).search([]).to_read = False
        canvases = self.env["usl.knowledge.canvas"].create([{"name": f"Board {number}", "project_id": self.project.id} for number in range(5)])
        note = self.env["usl.knowledge.canvas"].create({"name": "Firing", "kind": "note", "project_id": self.project.id})
        note.text = "The kiln cools down."
        self.refusing({one.path: Mock(status_code=409, ok=False) for one in canvases})
        with self.assertLogs(knowledge_search.__name__, "INFO") as logged:
            self.index()
        # Three in a row, then the others wait.
        self.assertEqual(self.post.call_count, 3)
        self.assertEqual(logged.output[-1].split(":", 2)[2], "The live service refused 3 canvases in a row: the others wait for the next run.")
        self.assertEqual(self.parts(note), [(False, "Firing", "The kiln cools down.")])
        self.assertEqual(canvases.filtered("to_read"), canvases)

    def index_at(self, minute):
        """One run of the job at this minute, which sets the file it starts at: no result depends on the clock."""
        self.post.reset_mock()
        with patch.object(knowledge_search, "time", SimpleNamespace(time=lambda: 60.0 * minute + 1)):
            self.index()

    def only_these_to_read(self, names, refused):
        """Canvases with these names, the only files to read, and the live service refusing those of `refused`."""
        Files = self.env["usl.knowledge.canvas"]
        Files.with_context(active_test=False).search([]).to_read = False
        canvases = Files.create([{"name": name, "project_id": self.project.id} for name in names])
        for one in canvases:
            self.board(one, card("c-kiln", text="The kiln reaches 1240 degrees."))
        self.refusing({one.path: Mock(status_code=409, ok=False) for one in canvases if one.name in refused})
        # The order of the files, and so of a run that starts at the first.
        self.assertEqual(Files.search([("to_read", "=", True)]).mapped("name"), names)
        return canvases

    def test_canvases_refused_in_front_of_another_do_not_hold_it_back_for_ever(self):
        """Each minute, a run starts at another file."""
        self.with_meaning()
        *stuck, good = self.only_these_to_read(["Stuck 0", "Stuck 1", "Stuck 2", "Zed good"], refused={"Stuck 0", "Stuck 1", "Stuck 2"})
        # The run that starts at the first refused canvas stops before the readable one.
        self.index_at(minute=0)
        self.assertEqual(self.read_paths(), [one.path for one in stuck])
        self.assertEqual((self.parts(good), good.to_read), ([], True))
        # A run that starts later reads it.
        self.index_at(minute=1)
        self.assertEqual(self.read_paths(), [one.path for one in (*stuck[1:], good, stuck[0])])
        self.assertEqual((self.parts(good), good.to_read), ([("c-kiln", "Zed good", "The kiln reaches 1240 degrees.")], False))

    def test_refusals_that_are_not_in_a_row_do_not_stop_the_run(self):
        """A canvas read starts the count again."""
        self.with_meaning()
        names = [f"Board {number}" for number in range(8)]
        canvases = self.only_these_to_read(names, refused=set(names[0::2]))
        refused, readable = canvases[0::2], canvases[1::2]
        self.index_at(minute=0)
        # Four refusals in one run, with a readable canvas after each: all eight asked, the four read.
        self.assertEqual(self.read_paths(), canvases.mapped("path"))
        self.assertEqual([self.parts(one) for one in readable], [[("c-kiln", one.name, "The kiln reaches 1240 degrees.")] for one in readable])
        self.assertEqual((readable.filtered("to_read"), refused.filtered("to_read")), (readable.browse(), refused))

    def test_a_card_whose_identifier_is_empty_keeps_its_vector(self):
        """"" is the identifier of a card too: read again with nothing changed, it goes to the model no more."""
        self.with_meaning()
        self.board(self.canvas, card("", text="The kiln reaches 1240 degrees."), card("c-party", 300, text="Budget for the summer party."))
        self.index()
        kept = self.Passage.search([("canvas_id", "=", self.canvas.id)])
        self.assertEqual(self.parts(self.canvas), [("", "Vision", "The kiln reaches 1240 degrees."), ("c-party", "Vision", "Budget for the summer party.")])
        self.embed.reset_mock()
        self.canvas.to_read = True
        self.index()
        self.embed.assert_not_called()
        self.assertEqual(self.Passage.search([("canvas_id", "=", self.canvas.id)]), kept)
        self.assertEqual(self.found(self.search(self.member, QUESTION)), [""])

    def test_people_find_a_canvas_by_the_meaning_of_a_card(self):
        self.with_meaning()
        self.board(self.canvas, card("c-kiln", text="The kiln reaches 1240 degrees."), card("c-party", 300, text="Budget for the summer party."))
        self.index()
        Files = self.env["usl.knowledge.canvas"].with_user(self.member)
        [[found, relevance, passage]] = Files.search_related([("kind", "=", "canvas"), ("search_text", "ilike", "oven")])
        self.assertEqual((found, relevance, self.Passage.browse(passage).card_key), (self.canvas.id, 0.9, "c-kiln"))
        [shown] = Files.with_context(usl_knowledge_related=json.dumps([[found, relevance, passage]])).browse(found).web_read({"excerpt": {}})
        self.assertEqual(shown["excerpt"], "The kiln reaches 1240 degrees.")


@tagged("post_install", "-at_install")
class TestCanvasSearch(SearchCase):
    def test_a_question_in_other_words_finds_the_card(self):
        self.with_meaning()
        self.board(
            self.canvas,
            zone("z-workshop", "Workshop", 0, 0, 2000, 2000),
            zone("z-firing", "Firing", 0, 0, 500, 500),
            card("c-kiln", 20, 20, text="The kiln reaches 1240 degrees."),
            card("c-shelf", 600, 20, text="Kiln shelf ordered after the meeting."),
            card("c-party", 3000, 0, text="Budget for the summer party."),
        )
        self.index()
        self.post.reset_mock()
        said = self.search(self.member, QUESTION)
        self.assertEqual((said["by"], said["meaning"]), ("meaning", "ready"))
        self.assertEqual(said["cards"], [
            {
                "id": "c-kiln",
                "text": "The kiln reaches 1240 degrees.",
                "canvas": {"id": self.canvas.id, "name": "Vision", "project": {"id": self.project.id, "name": "Demo: studio"}},
                "zones": [{"id": "z-firing", "name": "Firing"}, {"id": "z-workshop", "name": "Workshop"}],
                "relevance": 1.0,
            },
            {
                "id": "c-shelf",
                "text": "Kiln shelf ordered after the meeting.",
                "canvas": {"id": self.canvas.id, "name": "Vision", "project": {"id": self.project.id, "name": "Demo: studio"}},
                "zones": [{"id": "z-workshop", "name": "Workshop"}],
                "relevance": 0.96,
            },
        ])
        # One reading of the canvas, for both of its cards.
        self.assertEqual(self.read_paths(), [self.canvas.path])

    def test_a_card_of_a_canvas_one_cannot_open_never_takes_a_place(self):
        self.with_meaning()
        # More nearer cards than a search takes rows for, each one: a filter after the ranking would keep none.
        self.board(self.private_canvas, card("c-secret", text="The kiln reaches 1240 degrees."), card("c-secret-2", 300, text="The oven is hot."))
        self.board(self.canvas, card("c-shelf", text="Kiln shelf ordered after the meeting."))
        self.index()
        self.post.reset_mock()
        said = self.search(self.member, QUESTION, limit=1)
        self.assertEqual(self.found(said), ["c-shelf"])
        # Nothing tells that there were nearer ones: no count, and no reading of their canvas.
        self.assertEqual(set(said), {"cards", "by", "meaning"})
        self.assertEqual(self.read_paths(), [self.canvas.path])
        self.assertFalse(self.found(self.search(self.member, QUESTION, project_id=self.private.id)))
        # Whoever may open it finds them first.
        self.private.message_subscribe(partner_ids=self.member.partner_id.ids)
        self.assertEqual(self.found(self.search(self.member, QUESTION, limit=2)), ["c-secret", "c-secret-2"])

    def test_a_far_nearer_card_one_cannot_open_sets_no_threshold(self):
        """A card of a closed canvas, more than BEHIND_BEST nearer, does not push the open one out."""
        self.with_meaning()
        self.board(self.private_canvas, card("c-secret", text="The kiln reaches 1240 degrees."), card("c-secret-2", 300, text="The oven is hot."))
        self.board(self.canvas, card("c-new", text="Decided: a new kiln."))
        self.index()
        for limit in (1, 10):
            with self.subTest(limit=limit):
                said = self.search(self.member, QUESTION, limit=limit)
                self.assertEqual([(one["id"], one["relevance"]) for one in said["cards"]], [("c-new", 0.71)])
                self.assertGreater(1 - 0.71, knowledge_search.BEHIND_BEST)

    def test_who_may_not_read_canvases_costs_the_model_nothing(self):
        stranger = new_test_user(self.env, "canvas-search-stranger", groups="base.group_user")
        self.assertTrue(self.project.with_user(stranger).has_access("read"))
        self.enterContext(patch.object(knowledge_search, "_configured_model", return_value=MODEL))
        self.enterContext(patch.object(type(self.Passage), "_has_vectors", return_value=True))
        embed = self.enterContext(patch.object(knowledge_search, "_embeddings", side_effect=meaning))
        with self.assertRaises(AccessError):
            self.search(stranger, QUESTION)
        embed.assert_not_called()
        self.post.assert_not_called()

    def test_the_answer_gives_the_text_of_now(self):
        self.with_meaning()
        self.board(self.canvas, card("c-kiln", text="The kiln reaches 1240 degrees."))
        self.index()
        # Somebody writes on the card, and nothing has read the canvas again yet.
        self.boards[self.canvas.path]["nodes"][0]["text"] = "The kiln reaches 1300 degrees since the repair."
        said = self.search(self.member, QUESTION)
        self.assertEqual([(one["id"], one["text"]) for one in said["cards"]], [("c-kiln", "The kiln reaches 1300 degrees since the repair.")])

    def test_a_card_gone_from_the_canvas_is_left_out(self):
        self.with_meaning()
        self.board(self.canvas, card("c-kiln", text="The kiln reaches 1240 degrees."), card("c-old", 300, text="The old kiln, hot as ever."))
        self.index()
        # Somebody deletes it, and nothing has saved the canvas yet.
        self.boards[self.canvas.path]["nodes"].pop()
        self.assertEqual(self.found(self.search(self.member, QUESTION)), ["c-kiln"])

    def test_a_card_gone_from_the_canvas_does_not_hide_the_others(self):
        """The nearest card that is still there sets how far behind the others may be."""
        self.with_meaning()
        self.board(self.canvas, card("c-old", text="The old kiln, hot as ever."), card("c-new", 300, text="Decided: a new kiln."))
        self.index()
        self.boards[self.canvas.path]["nodes"].pop(0)
        said = self.search(self.member, QUESTION)
        self.assertEqual([(one["id"], one["relevance"]) for one in said["cards"]], [("c-new", 0.71)])

    def test_without_meaning_the_words_find_the_cards(self):
        shop = self.env["project.project"].create({"name": "Demo: shop", "privacy_visibility": "employees"})
        bowls = self.env["usl.knowledge.canvas"].create({"name": "Bowls", "project_id": shop.id})
        self.board(self.canvas, card("c-glaze", text="Émaillage : trois couches."), card("c-kiln", 300, text="The kiln reaches 1240 degrees."))
        self.board(bowls, card("c-bowl", text="Couches d’émaillage du bol"))
        # No model, no vectors in the database, or a model that does not answer.
        for reason, model, vectors in (("disabled", None, True), ("disabled", MODEL, False), ("unavailable", MODEL, True)):
            with (
                self.subTest(model=bool(model), vectors=vectors),
                patch.object(knowledge_search, "_configured_model", return_value=model),
                patch.object(type(self.Passage), "_has_vectors", return_value=vectors),
                patch.object(knowledge_search, "_embeddings", return_value=None),
            ):
                said = self.search(self.member, "emaillage")
                self.assertEqual((said["by"], said["meaning"]), ("words", reason))
                self.assertCountEqual(self.found(said), ["c-glaze", "c-bowl"])
        self.without_meaning()
        said = self.search(self.member, "trois couches")
        self.assertEqual([(one["id"], one["relevance"], one["canvas"]["name"]) for one in said["cards"]], [("c-glaze", 1, "Vision")])
        said = self.search(self.member, "couches émaillage")
        self.assertEqual({one["id"]: one["relevance"] for one in said["cards"]}, {"c-glaze": 0.8, "c-bowl": 0.8})
        self.assertEqual(self.found(self.search(self.member, "couches émaillage", project_id=shop.id)), ["c-bowl"])
        # The same words in both: the canvas that the search of words puts first, the newer one.
        self.assertEqual(self.found(self.search(self.member, "emaillage", limit=1)), ["c-bowl"])

    def test_a_question_loses_what_the_database_cannot_hold(self):
        """By words, the question goes to the database: no NUL, and `?` for half of a two-part sign."""
        self.board(self.canvas, card("c-kiln", text="The kiln reaches 1240 degrees."), card("c-party", 300, text="Budget for the summer party."))
        # No model of meaning, or a model that does not answer.
        for reason, model in (("disabled", None), ("unavailable", MODEL)):
            with (
                patch.object(knowledge_search, "_configured_model", return_value=model),
                patch.object(type(self.Passage), "_has_vectors", return_value=True),
                patch.object(knowledge_search, "_embeddings", return_value=None),
            ):
                for question, relevance in (("kiln\x00 reaches", 1), ("kiln \ud83d reaches", 0.8)):
                    with self.subTest(meaning=reason, question=repr(question)):
                        said = self.search(self.member, question)
                        self.assertEqual((said["by"], said["meaning"]), ("words", reason))
                        self.assertEqual([(one["id"], one["relevance"]) for one in said["cards"]], [("c-kiln", relevance)])
                # Nothing left to ask.
                with self.subTest(meaning=reason, question="NUL only"), self.assertRaises(ValidationError):
                    self.search(self.member, "\x00 \x00")

    def test_a_card_of_a_record_never_gives_its_text(self):
        self.without_meaning()
        self.board(self.canvas, record("c-task", self.task, text="[Secret launch](https://odoo.test/odoo/project.task/1)"), card("c-idea", 300, text="A launch party for the glaze."))
        plan = self.env["usl.knowledge.canvas"].sudo().create({"name": "Plan", "project_id": self.project.id, "is_plan": True})
        self.board(
            plan,
            zone("board-12", "Launch board", 0, 0, 900, 900),
            card("own", 2000, 0, text="Plan the launch together."),
            record("task-3", self.task, 2000, 300, text="Secret launch of the plan"),
        )
        said = self.search(self.member, "launch")
        self.assertCountEqual([(one["canvas"]["id"], one["id"]) for one in said["cards"]], [(self.canvas.id, "c-idea"), (plan.id, "own")])
        self.assertNotIn("Secret", json.dumps(said))

    def test_a_card_gone_from_the_canvas_is_left_out_of_the_words_too(self):
        self.without_meaning()
        self.board(self.canvas, card("c-kiln", text="The kiln reaches 1240 degrees."), card("c-old", 300, text="The old kiln is gone."))
        self.boards[self.canvas.path]["nodes"].pop()
        self.assertEqual(self.found(self.search(self.member, "kiln")), ["c-kiln"])

    def test_when_the_live_service_does_not_answer(self):
        """The same error as for a reading of the canvas, without the address of the service."""
        self.without_meaning()
        self.board(self.canvas, card("c-kiln", text="The kiln reaches 1240 degrees."))
        self.post.side_effect = requests.ConnectionError("HTTPConnectionPool(host='live.test', port=8765): Max retries exceeded")
        with self.assertRaises(UserError) as caught:
            self.search(self.member, "kiln")
        self.assertEqual(str(caught.exception), "The canvas service does not answer. Try again in a moment.")
        # Without a card to read, nothing asks the service.
        self.post.reset_mock()
        self.assertEqual(self.search(self.member, "football")["cards"], [])
        self.post.assert_not_called()

    def test_limits(self):
        self.without_meaning()
        self.board(self.canvas, card("c-kiln", text="The kiln reaches 1240 degrees."))
        for query, asked in (
            ("kiln", {"limit": 0}), ("kiln", {"limit": 26}), ("kiln", {"limit": "ten"}), ("kiln", {"limit": True}), ("kiln", {"limit": 2.0}),
            ("", {}), ("  \n ", {}), ("k" * 2049, {}), (None, {}), (["kiln"], {}),
            ("kiln", {"project_id": "1"}), ("kiln", {"project_id": True}), ("kiln", {"project_id": 0}), ("kiln", {"project_id": 2**31}),
        ):
            with self.subTest(query=str(query)[:20], asked=asked), self.assertRaises(ValidationError):
                self.search(self.member, query, **asked)
        self.post.assert_not_called()
        for query, asked in (("kiln", {"limit": 1}), ("kiln", {"limit": 25}), ("kiln " + "k" * 2043, {}), ("kiln", {"project_id": None}), ("kiln", {"project_id": False})):
            with self.subTest(query=query[:20], asked=asked):
                self.search(self.member, query, **asked)

    def test_the_search_is_read_only_in_the_inventory(self):
        with file_open("usl_access_control/policy/action_policy.json") as policy:
            entries = [one for one in json.load(policy)["actions"] if KEY in one["action_keys"]]
        self.assertEqual([one["classification"] for one in entries], ["read_only"])
        with file_open("usl_access_control/policy/agent_readonly_runtime_policy.json") as policy:
            self.assertIn(KEY, json.load(policy)["read_only_actions"])


@tagged("post_install", "-at_install")
class TestCanvasSearchByAnAgent(HttpCase):
    """At the boundary that an Agent uses: its own key, with the rights its owner gave it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if "usl.agent" not in cls.env:
            cls.skipTest(cls, "Agents are not installed")
        from odoo.addons.usl_access_control.models.agent_credential import (
            UslAgentKeyWizard,  # noqa: PLC0415
        )

        projects = cls.env.ref("project.group_project_user")
        cls.owner = new_test_user(cls.env, login="canvas-search-owner", groups="project.group_project_user", usl_identity_classification="active")
        cls.project = cls.env["project.project"].create({"name": "Demo: board", "privacy_visibility": "followers"})
        cls.project.message_subscribe(partner_ids=cls.owner.partner_id.ids)
        cls.closed = cls.env["project.project"].create({"name": "Closed room", "privacy_visibility": "followers"})
        cls.canvas, cls.closed_canvas = cls.env["usl.knowledge.canvas"].create(
            [{"name": "Ideas", "project_id": cls.project.id}, {"name": "Closed ideas", "project_id": cls.closed.id}],
        )
        cls.reader = cls.env["usl.agent"].with_user(cls.owner).create({
            "name": "Reader", "purpose": "Synthetic canvas search", "access_mode": "read_only",
            "delegated_group_ids": [Command.set(projects.ids)],
        })
        cls.project.message_subscribe(partner_ids=cls.reader.user_id.partner_id.ids)
        wizard = cls.env["usl.agent.key.wizard"].with_user(cls.owner).create({"agent_id": cls.reader.id, "name": "Synthetic HTTP"})
        cls.key = UslAgentKeyWizard.action_generate.__wrapped__(wizard)["context"]["default_key"]

    def setUp(self):
        super().setUp()
        self.boards = {}
        self.enterContext(patch.dict("os.environ", LIVE))
        self.post = self.enterContext(patch.object(live_service.requests, "post", side_effect=answering(self.boards, self.env)))

    def board(self, canvas, *nodes):
        self.boards[canvas.path] = {"nodes": list(nodes), "edges": []}
        canvas.sudo().text = saved_words(nodes)

    def call(self, **asked):
        return self.url_open("/json/2/usl.knowledge.canvas/mcp_search_cards", data=json.dumps(asked), headers={
            "Authorization": f"Bearer {self.key}", "Content-Type": "application/json", "X-Odoo-Database": self.env.cr.dbname,
        })

    def read_paths(self):
        return [live_service.read_pass(self.env, call.kwargs["data"])["path"] for call in self.post.call_args_list]

    def test_a_read_only_agent_finds_the_cards_of_its_projects_by_meaning(self):
        if not self.env["usl.knowledge.passage"]._has_vectors():
            self.skipTest("The database has no pgvector")
        self.assertFalse(self.reader._allows_model_operation("usl.knowledge.canvas", "write"))
        self.enterContext(patch.object(knowledge_search, "_configured_model", return_value=MODEL))
        self.enterContext(patch.object(knowledge_search, "_embeddings", side_effect=meaning))
        self.enterContext(patch.object(type(self.env["ir.cron"]), "_commit_progress", return_value=100))
        # The two nearest cards are in a project that this Agent cannot read.
        self.board(self.closed_canvas, card("c-secret", text="The kiln reaches 1240 degrees."), card("c-secret-2", 300, text="The oven is hot."))
        self.board(self.canvas, card("c-shelf", text="Kiln shelf ordered after the meeting."))
        self.env["usl.knowledge.passage"]._cron_read()
        self.post.reset_mock()
        found = self.call(query=QUESTION, limit=1)
        self.assertEqual(found.status_code, 200, found.text)
        self.assertEqual(([one["id"] for one in found.json()["cards"]], found.json()["by"]), (["c-shelf"], "meaning"))
        self.assertEqual(self.read_paths(), [self.canvas.path])
        closed = self.call(query=QUESTION, project_id=self.closed.id)
        self.assertEqual((closed.status_code, closed.json()), (200, {"cards": [], "by": "meaning", "meaning": "ready"}))
        for said in (found, closed):
            for secret in ("1240", "is hot", "Closed"):
                self.assertNotIn(secret, said.text)

    def test_a_read_only_agent_finds_the_cards_of_its_projects_by_words(self):
        self.enterContext(patch.object(knowledge_search, "_configured_model", return_value=None))
        self.board(self.closed_canvas, card("c-secret", text="The oven door sticks."))
        self.board(self.canvas, card("c-door", text="The door of the oven."))
        found = self.call(query="oven door", limit=1)
        self.assertEqual(found.status_code, 200, found.text)
        self.assertEqual(found.json(), {
            "cards": [{
                "id": "c-door", "text": "The door of the oven.", "zones": [], "relevance": 0.8,
                "canvas": {"id": self.canvas.id, "name": "Ideas", "project": {"id": self.project.id, "name": "Demo: board"}},
            }],
            "by": "words",
            "meaning": "disabled",
        })
        self.assertEqual(self.read_paths(), [self.canvas.path])
        self.assertNotIn("sticks", found.text)
