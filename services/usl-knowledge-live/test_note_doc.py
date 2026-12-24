"""A note keeps every byte that nobody changed, and every word that somebody wrote."""

import random
import time
import unittest

import note_doc as n
from pycrdt import Doc
from texts import merge_texts

NOTE = """---
tags: [demo, "with # sign"]
aliases:
  - Second name
---
# Harbour plan

A [[Lighthouse#Keeper|link]], ![[map.png|300]] and ![[Tides^block-1]]. ==marked== #tag/sub ^block-2

> [!warning]- Folded callout
> with `code` and a line that ends with two spaces@@
> and more

| Boat | Length |
|:-----|-------:|
| Ada  | 12 m   |

<!-- a comment
on two lines -->
%% hidden in Obsidian %%
<% tp.date.now("YYYY-MM-DD") %>
<%* await tp.system.prompt("never run") %>

```dataview
TABLE file.mtime FROM "Boats"
```
~~~unknown-block {"a": 1}
\ttabs\tand   spaces
~~~
$$ e^{i\\pi} $$

- [ ] open
    - [x] done
\\
""".replace("@@", "  ")
CORPUS = {
    "everything": NOTE,
    "windows": NOTE.replace("\n", "\r\n"),
    "old mac": NOTE.replace("\n", "\r"),
    "mixed": "one\r\ntwo\nthree\rfour\r\n\r\n\nfive",
    "no last line break": "one\ntwo",
    "only line breaks": "\r\n\n\r",
    "mark": "\ufeff# Title\r\ntext\r\n",
    "only a mark": "\ufeff",
    "accents in one letter": "caf\u00e9 d\u00e9j\u00e0\n",
    "accents in two letters": "cafe\u0301 de\u0301ja\u0300\n",
    "emoji": "👩‍🚀 e\u0301 🇫🇷\n\u2028 other separators \x0b \x0c \x85 \u2029\n",
    "zero": "a\x00b\n",
    "empty": "",
}


def note(raw):
    doc = Doc()
    n.fill(doc, n.parse(raw))
    return doc


class NoteDocTest(unittest.TestCase):
    def test_a_note_comes_back_byte_for_byte(self):
        for name, raw in CORPUS.items():
            with self.subTest(name):
                doc, data = note(raw), n.parse(raw)
                self.assertNotIn("\r", str(n.root(doc)))
                self.assertEqual(n.serialize(n.export(doc, data)).encode(), raw.encode())
                again = Doc()
                again.apply_update(doc.get_update())
                self.assertEqual(n.serialize(n.export(again, data)), raw)

    def test_a_line_nobody_changed_keeps_its_bytes(self):
        for name, raw in CORPUS.items():
            with self.subTest(name):
                doc = note(raw)
                n.root(doc).insert(0, "new\n")
                usual = {"windows": "\r\n", "old mac": "\r", "mixed": "\r\n", "mark": "\r\n"}.get(name)
                mark = "\ufeff" if raw.startswith("\ufeff") else ""
                saved = n.export(doc, n.parse(raw))["raw"]
                self.assertTrue(saved.startswith(f"{mark}new{usual or saved[len(mark) + 3]}"))
                self.assertEqual(saved.removeprefix(f"{mark}new").lstrip("\r\n"), raw.removeprefix(mark).lstrip("\r\n"))
        raw = "a\r\nb\nc\rd\r\ne\n"
        doc = note(raw)
        text = n.root(doc)
        text.insert(len("a\nb"), " more\nnew")
        self.assertEqual(n.export(doc, n.parse(raw))["raw"], "a\r\nb more\r\nnew\r\nc\rd\r\ne\n")

    def test_an_edit_in_a_random_place_changes_only_its_lines(self):
        chance = random.Random(4)
        for _ in range(300):
            lines = [(chance.choice(["", "a", "b", f"line {i}"]), chance.choice(["\n", "\r\n", "\r"])) for i in range(chance.randint(2, 12))]
            place = chance.randrange(len(lines))
            before, after = "".join(map("".join, lines[:place])), "".join(map("".join, lines[place + 1 :]))
            if before.endswith("\r") and lines[place] == ("", "\n") or lines[place][1] == "\r" and after.startswith("\n"):
                continue
            raw = before + "".join(lines[place]) + after
            doc = note(raw)
            start = len(n.plain(before))
            if n.plain(before) + n.plain("".join(lines[place])) + n.plain(after) != n.plain(raw):
                continue
            n.root(doc).insert(start, "typed ")
            saved = n.export(doc, n.parse(raw))["raw"]
            self.assertTrue(saved.startswith(before + "typed " + lines[place][0]), (raw, saved))
            self.assertTrue(saved.endswith(after), (raw, saved))

    def test_what_is_not_text_is_refused(self):
        for raw in (b"caf\xe9".decode(errors="surrogateescape"), "\ud83d"):
            with self.assertRaises(ValueError):
                n.read(raw)

    def test_a_file_changed_elsewhere_while_people_write(self):
        raw = "first paragraph\r\n\r\nsecond paragraph\r\n"
        doc, base = note(raw), n.parse(raw)
        state = doc.get_update()
        n.root(doc).insert(0, "The ")
        new = n.parse("first paragraph\r\n\r\nsecond paragraph, longer\r\n\r\nthird\r\n")
        n.merge_file(doc, state, base, new)
        self.assertEqual(n.export(doc, new)["raw"], "The first paragraph\r\n\r\nsecond paragraph, longer\r\n\r\nthird\r\n")

    def test_a_paragraph_deleted_on_one_side_and_changed_on_the_other_stays(self):
        old = "intro\n\nthe tide is high today\n\nend\n"
        changed, without = old.replace("high", "very high"), "intro\n\nend\n"
        self.assertEqual(merge_texts(old, changed, without).count("the tide is very high today"), 1)
        self.assertEqual(merge_texts(old, without, changed).count("the tide is very high today"), 1)

    def test_no_word_is_ever_lost(self):
        chance = random.Random(12)
        count = 0

        def edited(text, by):
            """Change some paragraphs of a text; every new word is unique."""
            nonlocal count
            parts = text.split("\n\n")
            wrote = []
            for _ in range(chance.randint(1, 3)):
                count += 1
                word, place = f"{by}{count}", chance.randrange(len(parts))
                words = parts[place].split(" ")
                action = chance.choice(["word", "replace", "paragraph", "delete"])
                if action == "delete" and len(parts) > 1 and not any(said in parts[place] for said in wrote):
                    del parts[place]
                elif action == "paragraph":
                    parts.insert(place, f"{word} says a new thing")
                    wrote.append(word)
                elif action == "replace" and not any(said in parts[place] for said in wrote):
                    parts[place] = f"{word} says it otherwise"
                    wrote.append(word)
                else:
                    words.insert(chance.randrange(len(words) + 1), word)
                    parts[place] = " ".join(words)
                    wrote.append(word)
            return "\n\n".join(parts), wrote

        for _ in range(400):
            old = "\n\n".join(" ".join(chance.choices(["sea", "boat", "wind", "rope", "a", "the"], k=chance.randint(1, 8))) for _ in range(chance.randint(1, 6)))
            (one, wrote), (other, too) = edited(old, "one"), edited(old, "two")
            merged = merge_texts(old, one, other)
            for word in [*wrote, *too]:
                self.assertEqual(merged.count(f"{word} ") + merged.count(f"{word}\n") + merged.endswith(word), 1, (old, one, other, merged))
            self.assertEqual(merge_texts(old, one, old), one)
            self.assertEqual(merge_texts(old, old, other), other)
            self.assertEqual(merge_texts(old, one, one), one)

    def test_long_texts_changed_everywhere_are_put_together_in_time(self):
        words = [f"word{i}" for i in range(16_000)]
        # Two words in turn, then two pairs: the comparison starts again after each one.
        one = [words[i ^ 1] for i in range(len(words))]
        other = [words[i ^ 2] for i in range(len(words))]
        for space in " ", "\n":
            old, mine, theirs = (space.join([*text, end]) for text, end in ((words, "end"), (one, "mine"), (other, "theirs")))
            doc = note(mine)
            start = time.process_time()
            n.merge(doc, old, theirs)
            self.assertLess(time.process_time() - start, 10)
            self.assertLessEqual({*words, "mine", "theirs"}, {*str(n.root(doc)).split()})

    def test_a_long_table_with_a_new_column_is_there_once(self):
        old = "| Day | What | State |\n|---|---|---|\n" + "".join(f"| {row % 28 + 1} May | task {row} | {('open', 'done')[row % 2]} |\n" for row in range(900))
        new = old.replace(" |\n", " | |\n").replace("---|\n", "---|---|\n")
        doc = note(old.replace("task 400 ", "task 400, twice "))
        n.merge(doc, old, new)
        self.assertEqual(str(n.root(doc)), new.replace("task 400 ", "task 400, twice "))

    def test_a_link_changes_everywhere_but_in_code(self):
        text = "[[Kiln]] `[[Kiln]]`\n```\n[[Kiln]]\n```\né [[Kiln|`it`]] [[Kiln]]"
        doc = Doc()
        n.fill(doc, {"raw": text})
        self.assertTrue(n.replace(doc, {"[[Kiln]]": "[[Oven]]", "[[Kiln|`it`]]": "[[Oven|`it`]]"}))
        self.assertEqual(n.export(doc)["raw"], "[[Oven]] `[[Kiln]]`\n```\n[[Kiln]]\n```\né [[Oven|`it`]] [[Oven]]")
        self.assertFalse(n.replace(doc, {"[[Kiln]]": "[[Oven]]"}))
        self.assertFalse(n.replace(doc, {}))
        # A sign alone in its paragraph hides nothing of the next one.
        alone = Doc()
        n.fill(alone, {"raw": "Press ` first\n \n[[Kiln]]\n\n` again\n\n`one\n[[Kiln]]`"})
        self.assertTrue(n.replace(alone, {"[[Kiln]]": "[[Oven]]"}))
        self.assertEqual(n.export(alone)["raw"], "Press ` first\n \n[[Oven]]\n\n` again\n\n`one\n[[Kiln]]`")
        # One becomes what another one was.
        self.assertTrue(n.replace(doc, {"[[Oven]]": "[[Lamp]]", "[[Oven|`it`]]": "[[Oven]]"}))
        self.assertEqual(n.export(doc)["raw"], "[[Lamp]] `[[Kiln]]`\n```\n[[Kiln]]\n```\né [[Oven]] [[Lamp]]")
        # Two signs do not open what one closes, and a long row of them takes no time.
        start, doc = time.process_time(), Doc()
        n.fill(doc, {"raw": f"``[[Kiln]]` {'`' * 100_000}\n```x``` [[Kiln]]\n{'`' * 99_999}x````"})
        self.assertTrue(n.replace(doc, {"[[Kiln]]": "[[Oven]]"}))
        self.assertTrue(n.export(doc)["raw"].startswith("``[[Oven]]` "))
        self.assertIn("\n```x``` [[Oven]]\n", n.export(doc)["raw"])
        self.assertLess(time.process_time() - start, 5)

    def test_offline_work_is_brought_once(self):
        doc = note("the tide is high\n")
        text = n.root(doc)
        text.insert(len("the tide is "), "very ")
        for _again in range(2):
            n.merge(doc, "the tide is high\n", "the tide is low\r\n\r\nseen from the pier\n")
            said = str(text)
            self.assertIn("low", said)
            self.assertIn("very", said)
            self.assertEqual(said.count("seen from the pier"), 1)
        once = str(text)
        # Also for a service that starts again in between.
        again = Doc()
        again.apply_update(doc.get_update())
        n.merge(again, "the tide is high\n", "the tide is low\r\n\r\nseen from the pier\n")
        self.assertEqual(str(n.root(again)), once)
        # Half of an emoji, as some keyboards leave it, stops nothing.
        n.merge(again, once, once + "\ud83d end")
        self.assertTrue(str(n.root(again)).endswith(" end"))


if __name__ == "__main__":
    unittest.main()
