"""Search in notes and canvases: the words first, even with a typing mistake, then the meaning.

The words are searched with the list itself. The meaning takes a model that may be slow
or away: the page asks for it afterwards, and adds what it finds under the rest.
Both give a relevance between 0 and 1.
"""

import json
import re
from collections import defaultdict
from string import punctuation
from unicodedata import normalize

from odoo import api, fields, models
from odoo.fields import Domain
from odoo.tools import SQL, remove_accents, split_every

from odoo.addons.usl_home.models.task_semantics import TEXT_LIMIT, _configured_model, _embeddings

from .knowledge_note import EXCERPT, MISTAKEN, plain

# In a shorter word, one letter makes another word. A longer one, or many words, were pasted.
MISTAKE_LETTERS, MISTAKE_WORDS = range(5, 31), 8
# Measured with BGE-M3 on short notes, questions in French and in English: answers are at
# 0.47 and more, other subjects below. FAR is shown as 0.45, NEAR and more as 0.9.
FAR, NEAR = 0.46, 0.7
BEHIND_BEST = 0.12
# A passage is one idea for the model: a section, or a part of a long one.
PASSAGE, SHORT = 1500, 200
# The model reads so many characters in all. The end of the headings is the nearest to the text.
HEADING = TEXT_LIMIT - PASSAGE - 2
BATCH = 32


# Each letter with the accents it may have, in one sign or as signs of their own after it.
# The database of production has no unaccent, and translate() reads long texts ten times slower.
ACCENTED = defaultdict(str)
for _sign in map(chr, range(0xC0, 0x250)):
    if re.fullmatch("[a-z]", _letter := remove_accents(_sign).lower()):
        ACCENTED[_letter] += _sign
MARKS = "".join(map(chr, range(0x300, 0x370)))


def pattern(query):
    """What finds these words with or without accents, for PostgreSQL as for Python."""
    def one(sign):
        letter = remove_accents(sign).lower()
        if letter in ACCENTED:
            return f"[{letter}{ACCENTED[letter]}{sign}][{MARKS[0]}-{MARKS[-1]}]*"
        if sign in "'’":
            return "['’]"
        return f"\\{sign}" if sign in punctuation else sign

    def one_or_two(found):
        signs = found[0].lower()
        for joined, (first, second) in (("œ", "oe"), ("æ", "ae")):
            if signs in (joined, first + second):
                return f"(?:{one(first)}{one(second)}|{joined})"
        return one(found[0])

    return re.sub("oe|œ|ae|æ|.", one_or_two, normalize("NFC", query), flags=re.I | re.S)


def words(query):
    return re.findall(r"[^\W_]+(?:['’-][^\W_]+)*", normalize("NFC", query))


def mistaken(word):
    """What finds a word typed with one mistake, in a text without accents: a letter
    left out, added or changed, or two letters that changed places. Not a digit."""
    plain = remove_accents(word).replace("’", "'")
    if len(plain) not in MISTAKE_LETTERS or sum(map(str.isalpha, plain)) < MISTAKE_LETTERS[0]:
        return None
    ways = []
    for at in range(len(plain) + 1):
        start, end = re.escape(plain[:at]), plain[at:]
        ways.append(f"{start}[[:alpha:]]{re.escape(end)}")
        if end and not end[0].isdigit():
            ways.append(f"{start}[[:alpha:]]?{re.escape(end[1:])}")
        if len(end) > 1 and not end[0].isdigit() and not end[1].isdigit():
            ways.append(f"{start}{re.escape(end[1] + end[0] + end[2:])}")
    # Not \m and \M: for them, `_` is a letter.
    return f"(?<![[:alnum:]])(?:{'|'.join(ways)})(?![[:alnum:]])"


def pieces(paragraph):
    """Cut a paragraph longer than a passage, such as a list: after a line, a sentence or a word."""
    while len(paragraph) > PASSAGE:
        start = paragraph[:PASSAGE]
        ends = (start.rfind("\n"), start.rfind(". ") + 1, start.rfind(" "), PASSAGE)
        end = next(end for end in ends if end >= PASSAGE / 2)
        yield paragraph[:end].strip()
        paragraph = paragraph[end:].strip()
    yield paragraph


def passages(name, text):
    """Cut a note at its headings, as (headings above, text), without its properties."""
    text = re.sub(r"\A---\n.*?\n---\n", "", text or "", flags=re.S)
    found, above, lines, fenced = [], [], [], False

    def close():
        content = "\n".join(lines).strip()
        lines.clear()
        parts = [""]
        for paragraph in re.split(r"\n{2,}", content):
            for piece in pieces(paragraph):
                if parts[-1] and len(parts[-1]) + 2 + len(piece) > PASSAGE:
                    parts.append("")
                parts[-1] = f"{parts[-1]}\n\n{piece}".strip()
        for part in filter(None, parts):
            heading = " > ".join([name, *(title for _level, title in above if title != name)])
            if found and len(part) < SHORT and len(found[-1][1]) < SHORT and found[-1][0].startswith(name):
                # Too little to tell a subject alone. Its heading goes with it.
                title = f"{above[-1][1]}\n" if above and found[-1][0] != heading else ""
                found[-1] = (found[-1][0], f"{found[-1][1]}\n\n{title}{part}")
            else:
                found.append((heading, part))

    for line in text.split("\n"):
        fenced ^= bool(re.match(r"\s*(?:```|~~~)", line))
        heading = not fenced and re.match(r"(#{1,6})[ \t]+(.+?)[ \t#]*$", line)
        if heading:
            close()
            above[:] = [(level, title) for level, title in above if level < len(heading[1])] + [(len(heading[1]), heading[2])]
        else:
            lines.append(line)
    close()
    return found or [(name, "")]


class KnowledgeSearch(models.Model):
    _inherit = "usl.knowledge.canvas"

    search_text = fields.Char("Notes and canvases", store=False, search="_search_search_text")
    relevance = fields.Float(compute="_compute_relevance", help="How well this answers the search, from 0 to 1.")
    by_meaning = fields.Boolean(compute="_compute_relevance", help="Its words do not have what was searched, its meaning is near.")
    # Its passages are from an earlier text.
    to_read = fields.Boolean(default=True, copy=False)

    def write(self, vals):
        if vals.keys() & {"name", "text", "project_id"}:
            vals["to_read"] = True
        return super().write(vals)

    @api.model
    def _search_search_text(self, operator, value):
        if operator not in ("ilike", "="):
            return NotImplemented
        query = " ".join((value or "").split())
        asked = [(pattern(word), mistaken(word)) for word in dict.fromkeys(words(query) or [query])]
        if len(asked) > MISTAKE_WORDS:
            asked = [(word, None) for word, _near in asked]

        def found(table):
            return SQL("(%s)", SQL(" AND ").join(
                SQL("(%s OR %s ~* %s)", self._says(table, word), self._plain(table.name), near) if near else self._says(table, word)
                for word, near in asked
            ))

        return Domain.custom(to_sql=found)

    @api.model
    def _says(self, table, word):
        return SQL("(%s ~* %s OR (%s IS NOT NULL AND %s ~* %s))", table.name, word, table.text, table.text, word)

    @api.model
    def _plain(self, name):
        """A name without its accents, as SQL. Too slow for a text."""
        plain = "".join(letter * len(signs) for letter, signs in ACCENTED.items()) + "'"
        return SQL("translate(%s, %s, %s)", name, "".join(ACCENTED.values()) + "’" + MARKS, plain)

    @api.model
    def _relevance(self, table, query):
        """How well the words of a file answer, as SQL: in its name first, then in its text."""
        whole, every = pattern(query), [pattern(word) for word in words(query) or [query]]
        return SQL(
            """CASE WHEN %(name)s ~* %(is_name)s THEN 1 WHEN %(name)s ~* %(starts_name)s THEN 0.95
                    WHEN %(name)s ~* %(whole)s THEN 0.9 WHEN %(all_in_name)s THEN 0.85
                    WHEN %(text)s ~* %(whole)s THEN 0.75 WHEN %(all_in_text)s THEN 0.65
                    ELSE %(mistaken)s END""",
            mistaken=MISTAKEN,
            name=table.name, text=table.text, whole=whole, is_name=f"^{whole}$", starts_name=f"^{whole}",
            all_in_name=SQL(" AND ").join(SQL("%s ~* %s", table.name, word) for word in every),
            all_in_text=SQL(" AND ").join(self._says(table, word) for word in every),
        )

    def _related(self):
        """What the page found by meaning: the relevance and the passage of each file."""
        return {row[0]: row[1:] for row in json.loads(self.env.context.get("usl_knowledge_related") or "[]")}

    @api.depends_context("usl_knowledge_query", "usl_knowledge_related")
    def _compute_relevance(self):
        related, query = self._related(), self.env.context.get("usl_knowledge_query")
        scores = {}
        if query and (saved := self.filtered("id")):
            asked = self.sudo().with_context(active_test=False)._search([("id", "in", saved.ids)])
            scores = dict(self.env.execute_query(asked.select(asked.table.id, self._relevance(asked.table, query))))
        for file in self:
            file.by_meaning = file.id in related
            file.relevance = related[file.id][0] if file.by_meaning else scores.get(file.id, 0)

    @api.depends_context("usl_knowledge_query", "usl_knowledge_related")
    def _compute_excerpt(self):
        super()._compute_excerpt()
        related, query = self._related(), self.env.context.get("usl_knowledge_query")
        for file in self:
            if file.id in related:
                passage = self.env["usl.knowledge.passage"].sudo().browse(related[file.id][1]).exists()
                if passage.canvas_id == file:
                    file.excerpt = plain(passage.text)[:EXCERPT]
            elif query and file.text:
                file.excerpt = self._around(plain(file.text), query) or file.excerpt

    @api.model
    def _around(self, text, query):
        """The part of a text where the search is found."""
        for wanted in (query, *sorted(words(query), key=len, reverse=True)):
            if found := re.search(pattern(wanted), text, re.I):
                start = max(0, found.start() - 60)
                start = text.rfind(" ", 0, start) + 1 if start else 0
                return ("…" if start else "") + " ".join(text[start:start + EXCERPT].split())
        return ""

    # -- the views of Odoo, in the order of relevance ---------------------------

    @api.model
    def _searched(self, domain, order=None):
        """This model, the domain and the order of the results, when the domain has a search."""
        domain, asked = self._with_plans(domain)
        return (self.with_context(usl_knowledge_query=asked), domain, "relevance desc, changed_at desc, id desc") if asked else (self, domain, order)

    @api.model
    def _with_plans(self, domain):
        """This domain and what it searches. A search also finds the plans, which the lists leave out."""
        domain = Domain(domain or [])
        asked = " ".join(str(one.value) for one in domain.iter_conditions() if one.field_expr == "search_text").strip()
        return domain.map_conditions(lambda one: Domain.TRUE if asked and one.field_expr == "is_plan" else one), asked

    @api.model
    def web_search_read(self, domain, specification, offset=0, limit=None, order=None, count_limit=None):
        model, domain, order = self._searched(domain, order)
        return super(KnowledgeSearch, model).web_search_read(domain, specification, offset=offset, limit=limit, order=order, count_limit=count_limit)

    @api.model
    @api.readonly
    def web_read_group(self, domain, *args, **kwargs):
        return super().web_read_group(self._with_plans(domain)[0], *args, **kwargs)

    def _order_field_to_sql(self, table, field_expr, direction, nulls):
        if field_expr != "relevance":
            return super()._order_field_to_sql(table, field_expr, direction, nulls)
        related = self._related()
        # Those found by meaning come after the others: they were not there a moment ago.
        after = SQL("coalesce(array_position(%s::int[], %s), 0)", list(related), table.id)
        return SQL("%s, %s %s", after, self._relevance(table, self.env.context.get("usl_knowledge_query") or ""), direction)

    # -- meaning --------------------------------------------------------------

    @api.model
    def search_related(self, domain, limit=8):
        """The files whose meaning is near a search and that its words did not find.

        Returns [id, relevance, passage] for each, the nearest first: the page adds them to
        its domain, and gives them back in its context, as JSON. None: this server cannot tell.
        """
        self.check_access("read")
        domain, query = self._with_plans(domain)
        model = _configured_model()
        if not query or not model or not self.env["usl.knowledge.passage"]._has_vectors():
            return None
        vectors = _embeddings(model, [query[:500]], interactive=True)
        if vectors is None:
            return None
        rest = domain.map_conditions(lambda one: Domain.TRUE if one.field_expr == "search_text" else one)
        # Only then the nearest: a file this person cannot open never takes the place of another.
        allowed = self._search(rest & ~Domain("id", "in", self._search(domain)))
        rows = self.env.execute_query(SQL(
            """WITH query AS MATERIALIZED (SELECT %s::vector AS vector),
                    near AS MATERIALIZED (
                        SELECT DISTINCT ON (passage.canvas_id) passage.canvas_id, passage.id, 1 - (passage.embedding <=> query.vector) AS likeness
                          FROM usl_knowledge_passage passage, query
                         WHERE passage.embedding_model = %s AND passage.canvas_id IN %s
                         ORDER BY passage.canvas_id, likeness DESC)
               SELECT canvas_id, id, likeness FROM near
                WHERE likeness >= %s AND likeness >= (SELECT max(likeness) FROM near) - %s
                ORDER BY likeness DESC, canvas_id LIMIT %s""",
            str(vectors[0]), model[2], allowed.subselect(), FAR, BEHIND_BEST, limit,
        ))
        return [[canvas, round(0.45 + 0.45 * min(1, (likeness - FAR) / (NEAR - FAR)), 2), passage] for canvas, passage, likeness in rows]


class KnowledgePassage(models.Model):
    """A part of a note or of a canvas, with the vector of its meaning."""

    _name = "usl.knowledge.passage"
    _description = "Part of a Note, Searched by Meaning"
    _order = "canvas_id, id"

    canvas_id = fields.Many2one("usl.knowledge.canvas", required=True, index=True, ondelete="cascade")
    heading = fields.Char(required=True)
    text = fields.Text()

    def init(self):
        super().init()
        self.env.cr.execute("SELECT to_regtype('vector') IS NOT NULL")
        if self.env.cr.fetchone()[0]:
            self.env.cr.execute("""
                ALTER TABLE usl_knowledge_passage
                ADD COLUMN IF NOT EXISTS embedding vector(1024), ADD COLUMN IF NOT EXISTS embedding_model text
            """)

    @api.model
    def _has_vectors(self):
        self.env.cr.execute("""
            SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'usl_knowledge_passage'::regclass
                           AND attname = 'embedding' AND NOT attisdropped AND atttypid = to_regtype('vector'))
        """)
        return self.env.cr.fetchone()[0]

    @api.model
    def _cron_read(self):
        """Cut what changed into passages, then ask the model for the meaning of the new ones."""
        model = _configured_model()
        if not model or not self._has_vectors():
            return
        Files = self.env["usl.knowledge.canvas"].with_context(active_test=False)
        for file in Files.search([("to_read", "=", True)], limit=200):
            wanted = passages(file.name, file.text) if file.project_id else []
            kept = self.search([("canvas_id", "=", file.id)])
            # A passage that did not change keeps its vector.
            same = {(passage.heading, passage.text or ""): passage for passage in kept}
            (kept - self.union(*(same[one] for one in wanted if one in same))).unlink()
            self.create([{"canvas_id": file.id, "heading": heading, "text": text} for heading, text in wanted if (heading, text) not in same])
            file.to_read = False
        self.env.flush_all()
        rows = self.env.execute_query(SQL("SELECT id, heading, text FROM usl_knowledge_passage WHERE embedding_model IS DISTINCT FROM %s ORDER BY id DESC LIMIT %s", model[2], 10 * BATCH))
        for some in split_every(BATCH, rows):
            vectors = _embeddings(model, [f"{heading[-HEADING:]}\n\n{text or ''}" for _id, heading, text in some])
            if vectors is None:
                return
            for (passage, _heading, _text), vector in zip(some, vectors):
                self.env.cr.execute("UPDATE usl_knowledge_passage SET embedding = %s::vector, embedding_model = %s WHERE id = %s", (str(vector), model[2], passage))
            left = self.env.execute_query(SQL("SELECT count(*) FROM usl_knowledge_passage WHERE embedding_model IS DISTINCT FROM %s", model[2]))[0][0]
            if not self.env["ir.cron"]._commit_progress(len(some), remaining=left):
                return
