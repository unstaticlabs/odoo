import json
import random
import string
import time
import unittest

from pycrdt import Doc, Text

import canvas_doc as c
import texts

SAMPLE = """{
\t"nodes":[
\t\t{"id":"z1","type":"group","x":0,"y":0,"width":600,"height":600,"label":"Ideas","x-odoo-zone":{"model":"project.task","field":"stage_id","value":1}},
\t\t{"id":"z2","type":"group","x":700,"y":0,"width":600,"height":600,"label":"Doing","x-odoo-zone":{"model":"project.task","field":"stage_id","value":2}},
\t\t{"id":"n1","x":20,"y":20,"width":250,"height":100,"type":"text","text":"[Task](https://odoo.example/odoo/project.task/7)","x-odoo":{"model":"project.task","id":7}},
\t\t{"id":"n2","type":"text","text":"Été 👋 plan","x":-400,"y":0,"width":250,"height":60,"color":"#ffcc00","future":{"a":[1,2.5,null]}},
\t\t{"id":"n3","type":"file","file":"images/a.png","subpath":"#x","x":-400,"y":200,"width":300,"height":200}
\t],
\t"edges":[
\t\t{"id":"e1","fromNode":"n2","fromSide":"right","toNode":"n1","toSide":"left","label":"why"}
\t],
\t"metadata":{"version":"1.0-1.0","frontmatter":{}}
}"""


def load(raw=SAMPLE):
    doc = Doc()
    data = c.parse(raw)
    c.fill(doc, data)
    return doc, data


def replica(doc):
    other = Doc()
    other.apply_update(doc.get_update())
    return other


class FileTest(unittest.TestCase):
    def test_untouched_file_is_byte_identical(self):
        doc, data = load()
        self.assertEqual(c.serialize(c.export(doc, data)), SAMPLE)

    def test_one_move_changes_one_line(self):
        doc, data = load()
        c.roots(doc)[0]["n2"]["pos"] = [-380, 10]
        before, after = SAMPLE.splitlines(), c.serialize(c.export(doc, data)).splitlines()
        self.assertEqual(len(before), len(after))
        self.assertEqual([i for i, (a, b) in enumerate(zip(before, after)) if a != b], [5])

    def test_edge_without_its_node_is_left_out(self):
        doc, _ = load()
        del c.roots(doc)[0]["n2"]
        self.assertEqual(c.export(doc)["edges"], [])

    def test_what_is_not_a_number_does_not_stop_the_file(self):
        doc, data = load()
        nodes, _, _ = c.roots(doc)
        nodes["n2"]["size"] = [float("nan"), "wide"]
        nodes["n1"]["x-look"] = {"size": float("inf")}
        written = {node["id"]: node for node in c.parse(c.serialize(c.export(doc, data)))["nodes"]}
        self.assertEqual((written["n2"]["width"], written["n2"]["height"]), (250, 60))
        self.assertEqual(written["n1"]["x-look"], {"size": None})

    def test_duplicate_ids_are_refused(self):
        with self.assertRaises(ValueError):
            c.parse('{"nodes":[{"id":"a"},{"id":"a"}]}')


class MergeTest(unittest.TestCase):
    def test_a_file_that_is_no_canvas_is_refused(self):
        self.assertEqual(c.read('{"nodes": null, "edges": null}'), {"nodes": [], "edges": []})
        for raw in ('{"nodes": {"a": 1}}', '{"nodes": [{"id": "a", "x": []}]}', '{"nodes": [{"id": "a", "text": "\\ud800"}]}', "[]", "<<<<<<< HEAD"):
            with self.assertRaises(ValueError, msg=raw):
                c.read(raw)

    def test_a_long_text_changes_only_where_it_was_changed(self):
        lines = [f"Ligne {number} : les idées de la réunion 👋\n" for number in range(4000)]
        old = "".join(lines)
        new = "".join([*lines[:1000], "Une ligne de plus\n", *lines[1000:3000], lines[3000].replace("idées", "décisions"), *lines[3001:3990]])
        doc = Doc()
        doc["text"] = text = Text(old)
        start = time.perf_counter()
        texts.edit_text(text, new)
        self.assertLess(time.perf_counter() - start, 5)
        self.assertEqual(str(text), new)
        changes = texts.differences(old, new)
        self.assertLess(sum(end - first + len(wanted) for first, end, wanted in changes), 600)

    def test_two_texts_without_a_common_version_both_stay(self):
        card = {"id": "a", "type": "text", "x": 0, "y": 0, "width": 200, "height": 100}
        mine, theirs = ({"nodes": [{**card, "text": text}], "edges": []} for text in ("Affiche du studio en bleu", "Affiche du port en bleu"))
        [merged] = c.merge_versions(c.parse(""), mine, theirs)["nodes"]
        self.assertEqual(sorted(merged["text"].split()), sorted("Affiche du studio port en bleu".split()))

    def test_two_changes_of_a_text_keep_the_words_of_both_once(self):
        cases = [
            ("The plan", "The plan for spring", "The plan for spring and summer", {"The plan for spring and summer"}),
            ("The plan", "The plan for spring", "The plan for springtime", {"The plan for spring for springtime", "The plan for springtime for spring"}),
            ("one", "live one two", "one two", {"live one two"}),
            ("one", "one two", "one three", {"one two three", "one three two"}),
            ("Meeting at noon", "Launch on Monday", "", {"Launch on Monday"}),
            ("Meeting at noon", "Launch on Monday", "Dinner at eight", {"Launch on Monday Dinner at eight", "Dinner at eight Launch on Monday"}),
            ("Budget: 1200 euros", "Budget: 1500 euros", "Budget: 1800 euros", {"Budget: 1500 1800 euros", "Budget: 1800 1500 euros"}),
            ("", "Hello", "Bye", {"Hello Bye", "Bye Hello"}),
            ("", "plan", " spring plan", {" spring plan"}),
            ("", "Call the bank on Monday", "Send the invoice on Friday", {"Call the bank on Monday Send the invoice on Friday", "Send the invoice on Friday Call the bank on Monday"}),
            ("Next:", "Next: call the bank", "Next: write to the bank", {"Next: call the bank write to the bank", "Next: write to the bank call the bank"}),
            ("", "Next\ncall the bank", "Next\nsend the invoice", {"Next\ncall the bank send the invoice", "Next\nsend the invoice call the bank"}),
        ]
        for old, one, other, wanted in cases:
            for mine, theirs in ((one, other), (other, one)):
                versions = [{"nodes": [{"id": "a", "type": "text", "text": text, "x": 0, "y": 0, "width": 9, "height": 9}], "edges": []} for text in (old, mine, theirs)]
                [merged] = c.merge_versions(*versions)["nodes"]
                self.assertIn(merged["text"], wanted)

    def test_a_value_no_canvas_can_show_never_enters_the_document(self):
        for odd in ({"ord": "first"}, {"x": "left"}, {"width": None}):
            doc, base = load()
            before = c.export(doc)
            new = json.loads(SAMPLE)
            new["nodes"][0].update(odd)
            with self.assertRaises((TypeError, ValueError)):
                c.merge_file(doc, doc.get_update(), base, new)
            self.assertEqual(c.export(doc), before)

    def merged(self, live, offline):
        doc, base = load()
        state = doc.get_update()
        live(doc)
        new = json.loads(SAMPLE)
        offline(new)
        c.merge_file(doc, state, base, new)
        return {n["id"]: n for n in c.export(doc)["nodes"]}

    def test_same_text_edited_on_both_sides_keeps_both(self):
        def live(doc):
            text = c.roots(doc)[0]["n2"]["text"]
            text.insert(len(text), " (live)")

        def offline(new):
            new["nodes"][3]["text"] = "Bel été 👋 plan"

        text = self.merged(live, offline)["n2"]["text"]
        self.assertIn("(live)", text)
        self.assertTrue(text.startswith("Bel été 👋 plan"), text)

    def test_move_offline_and_recolour_live(self):
        def live(doc):
            c.roots(doc)[0]["n2"]["color"] = "4"

        def offline(new):
            new["nodes"][3]["x"] = 999

        node = self.merged(live, offline)["n2"]
        self.assertEqual((node["x"], node["color"]), (999, "4"))

    def test_offline_addition_and_deletion(self):
        def offline(new):
            del new["nodes"][4]
            new["nodes"].append({"id": "n9", "type": "text", "text": "new", "x": 1, "y": 2, "width": 3, "height": 4})

        nodes = self.merged(lambda doc: None, offline)
        self.assertNotIn("n3", nodes)
        self.assertEqual(nodes["n9"]["text"], "new")

    def test_random_edits_reach_the_file_text(self):
        rng = random.Random(20261222)
        alphabet = string.ascii_letters + " éà👋\n"
        for _ in range(200):
            old = "".join(rng.choice(alphabet) for _ in range(rng.randrange(40)))
            new = "".join(rng.choice(alphabet) for _ in range(rng.randrange(40)))
            base = {"nodes": [{"id": "a", "type": "text", "text": old}], "edges": []}
            doc = Doc()
            c.fill(doc, base)
            c.merge_file(doc, doc.get_update(), base, {"nodes": [{"id": "a", "type": "text", "text": new}], "edges": []})
            self.assertEqual(c.export(doc)["nodes"][0]["text"], new)

    def test_replicas_converge(self):
        doc, _ = load()
        other = replica(doc)
        c.roots(doc)[0]["n1"]["pos"] = [1, 1]
        c.roots(other)[0]["n1"]["pos"] = [2, 2]
        first, second = doc.get_update(), other.get_update()
        doc.apply_update(second)
        other.apply_update(first)
        self.assertEqual(c.export(doc), c.export(other))
        node = next(n for n in c.export(doc)["nodes"] if n["id"] == "n1")
        self.assertIn((node["x"], node["y"]), [(1, 1), (2, 2)])


class ZoneTest(unittest.TestCase):
    def position(self, doc, identifier="n1"):
        node = next(n for n in c.export(doc)["nodes"] if n["id"] == identifier)
        return node["x"], node["y"]

    def test_card_follows_its_stage(self):
        doc, _ = load()
        self.assertEqual(c.follow_record(doc, "project.task", 7, "stage_id", 2), ["n1"])
        self.assertEqual(self.position(doc), (720, 20))
        self.assertEqual(c.follow_record(doc, "project.task", 7, "stage_id", 2), [])

    def test_free_card_never_moves(self):
        doc, _ = load()
        c.roots(doc)[0]["n1"]["pos"] = [-2000, 0]
        self.assertEqual(c.follow_record(doc, "project.task", 7, "stage_id", 2), [])

    def test_stage_without_zone_leaves_the_card(self):
        doc, _ = load()
        self.assertEqual(c.follow_record(doc, "project.task", 7, "stage_id", 3), [])
        self.assertEqual(self.position(doc), (20, 20))

    def test_a_card_that_changes_stage_keeps_its_milestone(self):
        doc, _ = load()
        nodes = c.roots(doc)[0]
        for index, (milestone, top) in enumerate(((8, 0), (9, 300))):
            row = {"id": f"m{milestone}", "type": "group", "x": 0, "y": top, "width": 1300, "height": 280, "x-odoo-zone": {"model": "project.task", "field": "milestone_id", "value": milestone}}
            c._add(nodes, row, 20 + index, node=True)
        nodes["n1"]["pos"] = [20, 320]
        self.assertEqual(c.follow_record(doc, "project.task", 7, "stage_id", 2), ["n1"])
        self.assertEqual(self.position(doc), (720, 320))
        self.assertEqual(c.follow_record(doc, "project.task", 7, "milestone_id", 8), ["n1"])
        self.assertEqual(self.position(doc), (720, 20))
        # Without its milestone, it stays where it is: no zone says so here.
        self.assertEqual(c.follow_record(doc, "project.task", 7, "milestone_id", False), [])

    def test_cards_do_not_cover_each_other(self):
        doc, data = load()
        for i in range(12):
            c._add(c.roots(doc)[0], {**data["nodes"][2], "id": f"c{i}", "x-odoo": {"model": "project.task", "id": 100 + i}}, 10 + i, node=True)
        for i in range(12):
            c.follow_record(doc, "project.task", 100 + i, "stage_id", 2)
        places = [self.position(doc, f"c{i}") for i in range(8)]
        self.assertEqual(len(set(places)), 8, places)
        for i in range(12):
            x, y = self.position(doc, f"c{i}")
            self.assertTrue(700 <= x + 125 <= 1300 and 0 <= y + 50 <= 600)


if __name__ == "__main__":
    unittest.main()
