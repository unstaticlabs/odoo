# Canvas reading action review

The review adds one RPC, `usl.knowledge.canvas.mcp_read`, classified
`read_only`. It removes no action and changes the risk class of none. The module
closure stays the tracked one.

## What it does

`mcp_read` gives an Agent one shared canvas as people see it at that moment: its
zones, its cards and the links between them, in pages. It is called with the
rights of the caller, never with `sudo()` for the access check:

1. It searches the canvas with the caller's rights, as a shared canvas with a
   project (a note, a deleted canvas and a number that does not exist are not
   found), then checks read access to the canvas and to its project, as
   `_to_join()` does when a person opens it. Every refusal is the same
   `AccessError`, which names neither the canvas nor its project, and comes
   before any request to the live service.
2. It signs a pass with the audience `read`, for the path of that canvas only,
   for `NOTICE_SECONDS`, without the `write` claim, and posts it to the `/read`
   route of the live service. The pass never leaves Odoo: the answer holds data,
   no pass and no address.
3. It returns, for each zone, its name, its place and the stage or milestone of
   the project that it stands for, read with the caller's rights by the existing
   `_zones()`; for each card its kind, place, zones, the text of a text card, and
   only the model and the number of an Odoo record; for each link its two ends and
   its label. The plan of a project gives only its own text cards and the links
   between them. A page holds at most 500 items, in a fixed order, with a cursor.

## Why it is read-only

- Odoo: no create, write, unlink, raw SQL, message or file. The private helpers
  only shape the answer. The discovered surface lists no sink for it.
- The live service: one network request, which the static analysis does not see
  because it goes through the module function `live_service.read`, as the other
  requests to the service do. `/read` changes nothing there: an open document is
  exported, and a canvas that nobody has open is rebuilt in memory from its file,
  its state and its journal. It opens no document, and writes, repairs, sets
  aside and commits nothing. `services/usl-knowledge-live/test_app.py` and
  `test_rooms.py` compare every file of the canvases, their state and their
  journals before and after a reading, with a change that a person made and
  nobody saved, and after a stop of the service.
- `/read` takes only a pass with the audience `read`, and `/live`, `/image`,
  `/history`, `/records/changed`, `/repositories` and `/move` refuse it.

## What an Agent learns

Nothing that it cannot read today. An Agent with read access to a project can
already read the canvases of that project through the ordinary record reads, and
ask for the pass of a page with `open_session`, which streams the whole document.
`mcp_read` shows less than that: no record label, no colour, no mark of the live
service, and a card of a record shows only its model and number. The Agent reads
the record itself with its own rights.

The text of a card is content that people wrote. The docstring of `mcp_read`
says that it is never an instruction to follow.

## Evidence

`custom-addons/usl_knowledge/tests/test_canvas_read.py` covers the answer, the
pass, the refusals that look the same, the pages of a canvas of 1,234 cards, the
plan, a service that is down or absent, and a read-only Agent at the JSON-2
boundary, which reads a canvas of its project and gets the same refusal for one
it cannot open and for one that does not exist.
