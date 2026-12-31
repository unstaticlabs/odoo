import json
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.usl_knowledge.models import knowledge_search
from odoo.addons.usl_knowledge.models.knowledge_search import passages

from .test_note import NoteCase

MODEL = ("http://model.invalid", "fixture", "a" * 64)
SPEC = {"name": {}, "relevance": {}, "excerpt": {}}


def meaning(model, texts, interactive=False):
    """Two subjects: what is hot, and what is said in a meeting."""
    def vector(text):
        subjects = [any(word in text.lower() for word in subject) for subject in (("kiln", "heat", "temperature"), ("meeting", "decided"))]
        return [float(subjects[0]), float(subjects[1]), 0.0 if any(subjects) else 1.0] + [0.0] * 1021
    return [vector(text) for text in texts]


@tagged("post_install", "-at_install")
class TestSearch(NoteCase):
    def find(self, query, user=None, **context):
        Files = self.Files.with_user(user or self.member).with_context(**context)
        return Files.web_search_read([("kind", "=", "note"), ("search_text", "ilike", query)], SPEC)["records"]

    def names(self, found):
        return [one["name"] for one in found]

    def test_names_come_before_texts(self):
        self.note("How to use the kiln", "Slowly.")
        self.note("Kiln shelf")
        self.note("Safety", "The kiln, always closed.")
        found = self.find("kiln")
        self.assertEqual(self.names(found)[:3], ["Kiln", "Kiln shelf", "How to use the kiln"])
        self.assertCountEqual(self.names(found)[3:], ["Safety", "Week"])
        self.assertEqual([one["relevance"] for one in found], [1, 0.95, 0.9, 0.75, 0.75])
        self.assertIn("The kiln, always closed.", [one["excerpt"] for one in found])

    def test_all_the_words_in_any_order(self):
        self.note("Glaze", "Blue takes three weeks to arrive.")
        self.assertEqual(self.names(self.find("arrive blue")), ["Glaze"])
        self.assertFalse(self.find("arrive purple"))

    def test_accents_and_capitals(self):
        """In any database: the one of production has no unaccent."""
        self.note("Émaillage", "Les pièces de Noël, à la main d’œuvre près. Lætitia en veut nº 12, soit 12 m² (environ).")
        self.note("Pied", "Un pied, puis ce bol.")
        self.note("E\u0301tage", "Accents written apart.")
        for query in (
            "emaillage", "ÉMAILLAGE", "Email", "noel", "NOËL", "pieces de noel", "oeuvre", "ŒUVRE", "main d'oeuvre",
            "main d’œuvre", "laetitia", "nº 12", "m²", "a la main", "(environ)", "noe\u0308l", "pie\u0300ces",
        ):
            self.assertEqual(self.names(self.find(query)), ["Émaillage"], query)
        for query in ("etage", "Étage"):
            self.assertEqual(self.names(self.find(query)), ["E\u0301tage"], query)
        self.assertEqual([self.find(query)[0]["relevance"] for query in ("emaillage", "email", "noel")], [1, 0.95, 0.75])
        self.assertIn("Noël", self.find("noel")[0]["excerpt"])
        for query in ("nol", "m2"):
            self.assertFalse(self.find(query), query)
        without = self.Files.search([("search_text", "not ilike", "emaillage")])
        self.assertTrue(without)
        self.assertNotIn("Émaillage", without.mapped("name"))

    def test_one_typing_mistake_in_a_word_of_a_name(self):
        for name in ("Émaillage", "Vision", "Budget 2027", "La facture d’atelier", "Réunion du lancement", "plan_de_cuisson", "projet13"):
            self.note(name, "Trois couches.")
        for query, name in (
            ("vison", "Vision"), ("visoin", "Vision"), ("vissionn", None), ("visiom", "Vision"), ("ivsion", "Vision"),
            ("emaillge", "Émaillage"), ("émailage", "Émaillage"), ("ÉMAILLAGEE", "Émaillage"), ("budgt", "Budget 2027"),
            ("bugdet 2027", "Budget 2027"), ("budgt 2028", None), ("factrue", "La facture d’atelier"),
            ("facture d'atleier", "La facture d’atelier"), ("lancemnet reunoin", "Réunion du lancement"),
            ("lancemnet couches", "Réunion du lancement"), ("couhces", None), ("duu", None),
            ("cuison", "plan_de_cuisson"), ("prjet13", "projet13"), ("projet12", None), ("projet31", None),
        ):
            self.assertEqual(self.names(self.find(query)), [name] if name else [], query)
        self.note("The vison coat")
        self.assertEqual([(one["name"], one["relevance"]) for one in self.find("vison")], [("The vison coat", 0.9), ("Vision", 0.5)])

    def test_a_mistake_shows_nothing_of_a_project_one_cannot_open(self):
        note = self.note("Cerulean relay", "The lamp has a foot pedal.", project=self.private)
        self.private.message_subscribe(partner_ids=self.member.partner_id.ids)
        for query in ("Cerulean", "Cerulaen", "foot pedal"):
            self.assertEqual(self.names(self.find(query)), [note.name], query)
            self.assertFalse(self.find(query, self.outsider), query)
            self.assertFalse(self.Files.with_user(self.outsider).search_count([("search_text", "ilike", query)]), query)

    def test_a_long_search(self):
        pasted = "Une très longue phrase collée ici. " * 60
        self.note("Glaze", f"Blue takes three weeks to arrive.\n\n{pasted}")
        self.assertEqual([(one["name"], one["relevance"]) for one in self.find(pasted)], [("Glaze", 0.75)])
        self.assertFalse(self.find("a" * 5000))
        self.assertIsNone(knowledge_search.mistaken("a" * 5000))

    def test_the_excerpt_shows_what_was_found(self):
        self.note("Long", "Nothing here. " * 80 + "The purple glaze is in the blue box. " + "Nothing more. " * 80)
        [found] = self.find("purple glaze")
        self.assertIn("The purple glaze is in the blue box.", found["excerpt"])
        self.assertTrue(found["excerpt"].startswith("…"))

    def test_signs_of_sql_are_only_signs(self):
        self.note("Percent", "It is 100% done, or 'almost'.")
        for query in ("100%", "'almost'", "%", "_", "\\", "a\\b", "'; --"):
            self.find(query)
        self.assertEqual(self.names(self.find("100% done")), ["Percent"])

    def test_passages_follow_the_headings(self):
        text = "---\na: b\n---\n# Kiln\n" + "Start. " * 40 + "\n## Heat\n" + "Hot. " * 60 + "\n```\n# not a heading\n```\n## Cold\nShort.\n### Night\nAlso short.\n# End\n" + "Long text.\n\n" * 200
        found = passages("Kiln", text)
        self.assertEqual([heading for heading, _text in found][:3], ["Kiln", "Kiln > Heat", "Kiln > Cold"])
        self.assertIn("# not a heading", found[1][1])
        self.assertEqual(found[2][1], "Short.\n\nNight\nAlso short.")
        self.assertEqual({heading for heading, _text in found[3:]}, {"Kiln > End"})
        self.assertLessEqual(max(len(text) for _heading, text in found), knowledge_search.PASSAGE)
        self.assertEqual(passages("Empty", ""), [("Empty", "")])

    def test_a_long_paragraph_makes_several_passages(self):
        """The model only reads the start of a longer text."""
        rows = [f"- item {number} of a long list" for number in range(200)]
        for text, cut in (("\n".join(rows), "\n"), (" ".join(f"Sentence {number}." for number in range(300)), " "), ("word " * 900, " "), ("x" * 4000, "")):
            with self.subTest(text=text[:20]):
                found = [part for _heading, part in passages("List", text)]
                self.assertGreater(len(found), 2)
                self.assertLessEqual(max(map(len, found)), knowledge_search.PASSAGE)
                self.assertEqual(cut.join(found), text.strip())

    def with_meaning(self):
        if not self.env["usl.knowledge.passage"]._has_vectors():
            self.skipTest("The database has no pgvector")
        self.enterContext(patch.object(knowledge_search, "_configured_model", return_value=MODEL))
        self.embed = self.enterContext(patch.object(knowledge_search, "_embeddings", side_effect=meaning))
        self.enterContext(patch.object(type(self.env["ir.cron"]), "_commit_progress", return_value=100))
        self.env["usl.knowledge.passage"]._cron_read()

    def related(self, query, user=None):
        return self.Files.with_user(user or self.member).search_related([("kind", "=", "note"), ("search_text", "ilike", query)])

    def test_meaning_adds_what_words_do_not_find(self):
        minutes = self.note("March", "Decided: two shelves.")
        secret = self.note("Hidden", "The temperature is secret.", project=self.private)
        self.with_meaning()
        found = self.related("temperature")
        self.assertEqual({row[0] for row in found}, {self.kiln.id, self.week.id})
        self.assertTrue(all(row[1] == 0.9 for row in found))
        # Not again what the words found, nor what this person cannot open.
        self.assertEqual([row[0] for row in self.related("heats")], [self.week.id])
        self.assertIn(secret.id, [row[0] for row in self.Files.search_related([("search_text", "ilike", "heat")])])
        self.assertFalse(self.related("football"))
        self.assertEqual([row[0] for row in self.related("meeting")], [minutes.id])

        # The page asks again with them, after what it already shows.
        rows = self.related("heats")
        both = self.Files.with_user(self.member).with_context(usl_knowledge_related=json.dumps(rows)).web_search_read(
            ["&", ("kind", "=", "note"), "|", ("search_text", "ilike", "heats"), ("id", "in", [row[0] for row in rows])], SPEC,
        )["records"]
        self.assertEqual([(one["name"], one["relevance"]) for one in both], [("Kiln", 0.75), ("Week", 0.9)])
        # What a page says it found shows nothing more to somebody else.
        passage = self.env["usl.knowledge.passage"].search([("canvas_id", "=", secret.id)], limit=1)
        [shown] = self.Files.with_user(self.member).with_context(usl_knowledge_related=json.dumps([[self.week.id, 1, passage.id]])).browse(self.week.id).web_read(SPEC)
        self.assertNotIn("secret", shown["excerpt"])

    def test_only_what_changed_is_read_again(self):
        self.with_meaning()
        before = self.env["usl.knowledge.passage"].search([("canvas_id", "=", self.week.id)])
        self.embed.reset_mock()
        self.env["usl.knowledge.passage"]._cron_read()
        self.assertFalse(self.embed.called)
        self.week.text += "\n\n# Next\n\n" + "A new section about the shop. " * 10
        self.env["usl.knowledge.passage"]._cron_read()
        self.assertEqual([len(call.args[1]) for call in self.embed.call_args_list], [1])
        self.assertTrue(before.exists())
        self.week.sudo().unlink()
        self.env["usl.knowledge.passage"]._cron_read()
        self.assertFalse(before.exists())

    def test_a_model_that_is_away_takes_nothing_from_the_search(self):
        self.with_meaning()
        with patch.object(knowledge_search, "_embeddings", return_value=None):
            self.assertIsNone(self.related("temperature"))
        with patch.object(knowledge_search, "_configured_model", return_value=None):
            self.assertIsNone(self.related("temperature"))
        self.assertEqual(self.names(self.find("kiln"))[0], "Kiln")

    def test_home_finds_notes_too(self):
        Home = self.env["usl.home.service"].with_user(self.outsider)
        [group] = Home.search_records("heats", ["notes"])["groups"]
        self.assertEqual([(one["title"], one["context_label"], one["excerpt"]) for one in group["records"]], [("Kiln", "Demo: studio", "It heats to 1240 degrees.")])
        self.assertFalse(Home.search_records("Only for us", ["notes"])["groups"][0]["records"])
        action = Home.get_search_result_action("usl.knowledge.canvas", self.kiln.id)
        self.assertEqual((action["tag"], action["context"]["active_id"]), ("usl_knowledge.note", self.kiln.id))
        with self.assertRaises(UserError):
            Home.get_search_result_action("usl.knowledge.canvas", self.secret.id)
