# Canvas card search action review

The runtime discovery of the tracked closure (171 modules, built from scratch)
adds one key and removes none:

- `rpc:usl.knowledge.canvas.mcp_search_cards`, classified `read_only`, with the
  evidence family `knowledge-canvas-search-20261231`.

Two digests change, both of `usl.knowledge.passage._cron_read`, the scheduled
job that this change teaches to keep one passage for each text card:

- `sink:usl_knowledge:custom-addons/usl_knowledge/models/knowledge_search.py:usl.knowledge.passage._cron_read:orm_create:1`
- `sink:usl_knowledge:custom-addons/usl_knowledge/models/knowledge_search.py:usl.knowledge.passage._cron_read:raw_sql_mutation:1`

They keep their entry and their classification, `system_internal` in
`system_internal.projects.knowledge_notes_20261224`: they still only write the
derived index, from the scheduler. Only their reviewed digests move.

The seven sinks of `usl.knowledge.canvas._take_report`, the method that takes
the report of the live service, also change digest, and only digest:

- `sink:usl_knowledge:custom-addons/usl_knowledge/models/knowledge_note.py:usl.knowledge.canvas._take_report:orm_create:1`
- `sink:usl_knowledge:custom-addons/usl_knowledge/models/knowledge_note.py:usl.knowledge.canvas._take_report:orm_write:1` to `:orm_write:5`
- `sink:usl_knowledge:custom-addons/usl_knowledge/models/knowledge_note.py:usl.knowledge.canvas._take_report:sudo:1`

The method gains one branch: a canvas with a project that is saved again with
the same words, at another time than its last change, gets `to_read`, so the
scheduled job reads its cards again (a card may have been replaced by another
one with the same text). It writes only that flag of the derived index, on a
file that the report already names, and changes no text, name, date or right.
The sinks keep their entry and their classification, `system_internal` in
`system_internal.projects.knowledge_notes_20261224`. The other `usl_knowledge`
entries move to new line numbers, and the source digest of `usl_knowledge`
changes. No other module moves.

## What it does

`mcp_search_cards` gives an Agent the text cards of the shared canvases that it
can open whose meaning is nearest to a question in plain words, each with its
canvas and the zones it lies in. It is called with the rights of the caller,
never with `sudo()` for the access check:

1. It checks the question (1 to 2,048 characters), the limit (1 to 25) and the
   optional project, before anything else.
2. It builds the set of canvases that `mcp_read` would open for this caller: a
   shared canvas with a project, searched with the caller's rights, whose
   project the caller can read, archived projects included as
   `check_access("read")` allows them. This set is a subquery of
   `usl.knowledge.canvas._search()` with the caller's environment.
3. By meaning, the question goes to the model of meaning of this server, as the
   question of a person does today in `search_related`. The ranking is one SQL
   query on `usl_knowledge_passage` limited to the passages of that set
   (`canvas_id IN` the subquery) and to the passages of a card. The filter
   comes before the ranking, the threshold and the `LIMIT`: a card of a canvas
   that the caller cannot open is never returned, never counted, and never
   takes the place of another one. The threshold relative to the best card is
   applied after the live reading, from the best card still on its canvas, so
   a deleted card hides no other.
4. By words, when this server cannot tell the meaning (no model, no vectors, or
   the model does not answer this time), it searches the canvases with the
   existing `search_text` domain and the caller's rights, at most ten of them.
5. Each canvas in the answer is read once through `live_service.read()`, the
   reading of `mcp_read`, and shaped by `_mcp_parts()`: the text and the zones
   come from the canvas as people see it now, a card deleted since the index
   was made is left out, a card of an Odoo record is never found, and the plan
   of a project gives only its own text cards. When the live service does not
   answer, the search fails with the same error as `mcp_read`, which holds no
   address.

The answer holds `cards` (`id`, `text`, `canvas` with `id`, `name` and
`project`, `zones` with `id` and `name`, `relevance`), `by` (`meaning` or
`words`) and `meaning` (`ready`, `disabled` or `unavailable`). It holds no
count.

## Why it is read-only

- Odoo: no create, write, unlink, message or file. The raw SQL only reads
  `usl_knowledge_passage`. The private helpers only shape the answer.
- The live service: one `/read` request for each canvas in the answer, the
  reading that `mcp_read` makes, which changes nothing there.
- The model of meaning: one request that turns the question into a vector. It
  stores nothing, as for `search_related` and `project.task.search_by_meaning`.

## The index by card

`usl.knowledge.passage` gets one column, `card_key`: the identifier of the text
card of a canvas that a passage is. A note keeps its passages by heading, with
`card_key` empty. The scheduled job "Knowledge: search by meaning" reads each
canvas to index through `live_service.read()` and keeps one passage for each
text card. It also finds by itself the canvases whose passages still have no
card, the passages of the index before this change, and reads each of them
again once. When the live service does not answer, the job stops reading
canvases for this run, keeps every passage, and tries again at its next run.
The table is derived: it holds no original data, and only `base.group_system`
can read it, as before.

The job runs as the scheduler, as before: its readings are for the index, never
for an answer. An answer reads the canvases again with the rights of the caller.

## What an Agent learns

An Agent with read access to a project can already read the saved words of its
canvases in the field `text` of `usl.knowledge.canvas`, and with `mcp_read` the
whole canvas, card by card. `mcp_search_cards` gives it, for the canvases that
`mcp_read` would open, the cards that answer a question, with their zones. It
gives nothing that `mcp_read` would not give for the same canvas, and nothing
about a canvas that `mcp_read` refuses: not a card, not a name, not a count.

The text of a card is content that people wrote. The docstring of
`mcp_search_cards` says that it is never an instruction to follow.

## Evidence

`custom-addons/usl_knowledge/tests/test_canvas_search.py` covers the index (one
passage for each text card, none for a record, a file, a link or an empty card,
the plan, a card whose text did not change keeps its vector, the canvases of
the old index read once, a live service that does not answer, a card replaced
by another one with the same words, a card with a NUL character), the search
by meaning (a question in other words, the nearest first, the zones, one
reading for each canvas, a deleted card that does not hide the others), the
rights (a canvas that the caller cannot open never takes
the place of another, with `limit=1`; no count; no reading of its canvas), a
card deleted since the index, a card of a record, the plan, the search by words
when this server cannot tell the meaning, the limits, a live service that does
not answer, and a read-only Agent at the JSON-2 boundary, by meaning and by
words.
