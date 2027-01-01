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

The method gains one branch: a canvas with a project that is reported with the
same words, at another time than its last change, gets `to_read`, so the
scheduled job reads its cards again (a card may have been replaced by another
one with the same text). It writes only that flag of the derived index, on a
file that the report already names, and changes no text, name, date or right.
The branch does not keep the time it saw, so it fires again at each later
report of that file with another time. The live service reports every file
when it starts, with the time of the file while a commit waits and the time of
the commit afterwards. So a canvas whose last change was reported before its
commit, and a canvas whose last save changed no word, are read again after
each restart of the live service: one reading each, and no new vector, since
their cards did not change. Making the branch fire once would need another
stored field, or a new meaning for `changed_at`, which people see.
The sinks keep their entry and their classification, `system_internal` in
`system_internal.projects.knowledge_notes_20261224`. The other `usl_knowledge`
entries move to new line numbers, and the source digest of `usl_knowledge`
changes. No other module moves.

## Revision 1 (2027-01-01)

The lead review sent five threads back. A second runtime discovery of the
tracked closure, built from scratch (171 modules), adds no key and removes
none. Four reviewed digests move, and no classification:

- `rpc:usl.knowledge.canvas.mcp_search_cards` (`read_only`): it now calls
  `check_access("read")` on `usl.knowledge.canvas` first, so a caller without
  that right gets `AccessError` before the question goes to the model. Its
  delegates gain `rpc:usl.knowledge.canvas.check_access`. It still writes
  nothing.
- The two sinks of `usl.knowledge.passage._cron_read` above (`orm_create:1`,
  `raw_sql_mutation:1`), still `system_internal`: the job now goes on with the
  next canvases when the live service answers but cannot give one, stops after
  three such canvases in a row, starts each minute at another file, and keeps out
  of the index what the database cannot hold. It writes the same derived
  index, from the scheduler, and nothing else.
- `sink:usl_knowledge:custom-addons/usl_knowledge/models/live_service.py:read:external_call:1`,
  still `system_internal` in `system_internal.projects.knowledge_canvas_read_20261231`,
  the entry of the reading of a canvas: `live_service.read()` takes a keyword,
  `cannot`, the error that it raises when the service answers but cannot give
  the canvas. It still makes the same one `POST` to `/read` with the same
  pass, and its callers get the same `UserError` with the same message unless
  they ask for another class. Only the index job asks, for
  `live_service.CannotRead`, a subclass of `UserError`. The entry of `mcp_read`
  does not move.

The other `usl_knowledge` entries only change line numbers, and the source
digest of `usl_knowledge` changes. The two compiled runtime policies do not
change.

## Revision 2 (2027-01-01)

The second lead review sent back two tests, one small change and four
sentences. A third runtime discovery of the tracked closure, built from
scratch (171 modules), adds no key and removes none. Two reviewed digests
move, and no classification:

- The two sinks of `usl.knowledge.passage._cron_read` above (`orm_create:1`,
  `raw_sql_mutation:1`), still `system_internal`: a card whose identifier is
  the empty text now keeps its passage and its vector when its canvas is read
  again with nothing changed. The job writes the same derived index, from the
  scheduler, and nothing else.

The entry of `rpc:usl.knowledge.canvas.mcp_search_cards` does not move: its
question now loses what the database cannot hold (NUL, and `?` for half of a
two-part sign) in the private helper `_mcp_question`, before the search by
words or by meaning, and is refused when only blanks are left. It still writes
nothing. The other `usl_knowledge` entries only change line numbers, and the
source digest of `usl_knowledge` changes. The two compiled runtime policies do
not change.

## What it does

`mcp_search_cards` gives an Agent the text cards of the shared canvases that it
can open whose meaning is nearest to a question in plain words, each with its
canvas and the zones it lies in. It is called with the rights of the caller,
never with `sudo()` for the access check:

1. It checks that the caller may read `usl.knowledge.canvas`, as
   `search_related` does, so a caller without that right costs no request to
   the model. Then it checks the question, the limit (1 to 25) and the
   optional project. The question loses what the database cannot hold, as
   the text of a card does (NUL, and `?` for half of a two-part sign), and is
   refused unless 1 to 2,048 characters are left, not all blank.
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
again once.

- When the live service answers but cannot give one canvas (it just moved, an
  error, or a body that is no canvas), that canvas keeps its passages and
  `to_read`, a warning names its number (never its content, never the
  address of the service), and the job reads the next canvases. To tell this
  case from the next one, `live_service.read()` takes the error to raise for
  it; the job asks for `live_service.CannotRead`, a `UserError`. Every other
  caller, `mcp_read` and `mcp_search_cards` included, gets a `UserError` with
  the same message as before.
- After three such canvases in a row, or when the service does not answer at
  all or is not set up, the job stops reading canvases for this run, keeps
  every passage, and tries again at its next run. A canvas read starts the
  count again: refusals that are not in a row do not stop the run.
- The file that a run starts at moves once a minute, so canvases that the
  service keeps refusing do not stay in front of the others for ever. It does
  not move within a minute: while vectors are left to compute, Odoo runs the
  job again at once, for at least ten runs and at least 120 seconds
  (`MIN_RUNS_PER_JOB` and `MIN_TIME_PER_JOB` in `ir_cron.py`, through
  `_commit_progress`), so a change of minute falls among them. The runs of the
  same minute start at the same file, and each of them asks again for a
  canvas that stays refused.
- The notes go on among the 200 files of a run (`READ_FILES`). A canvas that
  keeps `to_read` keeps its place among these 200: with 200 such canvases
  sorted before a note, that note waits, and so do the canvases of the old
  index.
- A text loses what the database cannot hold, as the live service does for
  the saved words: NUL, and `?` for half of a two-part sign. A card whose
  identifier the database cannot hold as it is gets no passage: cleaned, it
  would no longer be the identifier by which the search finds the card on its
  canvas. So by meaning a search never finds that card, because it has no
  passage. When this server cannot tell the meaning, the search goes by words
  and finds it, with its identifier as it is. `mcp_read` gives it in both
  cases. The live service gives a NUL as it is (a file
  may hold `\u0000`). Half of a two-part sign does not come from a file: the
  service reads such a file as `unreadable`. With no kept state, it gives no
  card; with a kept state, or while people have the canvas open, it gives the
  cards that people had before, with `unreadable` (`Store.stored` and
  `Store.peek` in `rooms.py`), as the docstring of `mcp_read` says.
- A card whose identifier is the empty text is a card like the others: read
  again with nothing changed, it keeps its passage and its vector.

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
by another one with the same words, a card with a NUL character, an identifier
with a NUL character and a text with half of a two-part sign that never stop
the run, a canvas that the service cannot give that holds back no other, a
service that refuses every canvas asked three times only, three refused
canvases in front of a readable one that a run starting later reads,
refusals that are not in a row that do not stop the run, a card whose
identifier is empty that keeps its vector), the search by
meaning (a question in other words, the nearest first, the zones, the text of
now, one reading for each canvas, a deleted card that does not hide the
others), the rights (two nearer cards of a canvas that the caller cannot open
never take the place of another, with `limit=1`; a card of such a canvas, more
than `BEHIND_BEST` nearer, sets no threshold; no count; no reading of its
canvas; a caller without read access to canvases costs the model nothing), a
card deleted since the index, a card of a record, the plan, the search by words
when this server cannot tell the meaning, a question that loses what the
database cannot hold on that path, the limits, a live service that does
not answer, and a read-only Agent at the JSON-2 boundary, by meaning (with two
nearer cards in a closed project) and by words.
