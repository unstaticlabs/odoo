# Canvas reading action review

The runtime discovery of the tracked closure (170 modules) adds two keys and
removes none. No other digest changes; the other `usl_knowledge` entries only
move to new line numbers.

- `rpc:usl.knowledge.canvas.mcp_read`, classified `read_only`;
- `sink:usl_knowledge:custom-addons/usl_knowledge/models/live_service.py:read:external_call:1`,
  the request to the live service, classified `system_internal` as the other
  requests of `live_service.py` are.

Both use the evidence family `knowledge-canvas-read-20261231`.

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
   no pass and no address. When the service does not answer, the error says
   so without its cause, so the error body of `/json/2` holds no address
   either; the warning in the server log keeps the cause.
3. It returns, for each zone, its name, its place and the stage or milestone of
   the project that it stands for, read with the caller's rights by the existing
   `_zones()`; for each card its kind, place, zones, the text of a text card, and
   only the model and the number of an Odoo record; for each link its two ends and
   its label. The plan of a project gives only its own text cards and the links
   between them. A page holds at most 500 items, in a fixed order, with a cursor.
   When the file of the canvas holds something that no canvas can show, the
   answer says `unreadable`, as the pages of people on it are told.

## Why it is read-only

- Odoo: no create, write, unlink, raw SQL, message or file. The private helpers
  only shape the answer. The discovered surface lists no sink for the RPC.
- The live service: one network request. The discovery records it as the sink
  of the module function `live_service.read`, not of the RPC, as for the other
  requests to the service. It is a reading: `/read` changes nothing there. An open document is
  exported, and a canvas that nobody has open is rebuilt in memory from its file,
  its state and its journal. It opens no document, and writes, repairs, sets
  aside and commits nothing. `services/usl-knowledge-live/test_app.py` and
  `test_rooms.py` compare every file of the canvases, their state and their
  journals before and after a reading, with a change that a person made and
  nobody saved, and after a stop of the service.
- `/read` takes only a pass with the audience `read`, and `/live`, `/image`,
  `/history`, `/records/changed`, `/repositories` and `/move` refuse it.

## What an Agent learns

An Agent with read access to a project can already read, through the ordinary
record reads:

- the saved words of each canvas of that project, in the field `text` of
  `usl.knowledge.canvas`: the text of its text cards and the names of its zones;
- the records that lie on it, with its own rights.

It cannot open the canvas as a page does: `open_session` returns a pass that
edits the canvas, so the read-only Agent policy lists it under `write_actions`,
and `test_readonly_json2_policy_denies_unknown_mutations_and_secrets` in
`usl_access_control` proves the refusal.

`mcp_read` adds, for such an Agent: the place of each card, the zones that it
lies in, the links, and what people wrote that nothing has saved yet. The
approved plan gives exactly this to an Agent that can read the project. It
gives nothing more: no record label, no colour, no mark of the live service,
and a card that carries a record, also a damaged one, shows only its model and
number, never its text. The Agent reads the record itself with its own rights.

The text of a card is content that people wrote. The docstring of `mcp_read`
says that it is never an instruction to follow.

## Evidence

`custom-addons/usl_knowledge/tests/test_canvas_read.py` covers the answer, the
pass, the refusals that look the same, the pages of a canvas of 1,234 cards, a
canvas that changes between two pages, the cursors of odd identifiers, odd
zones, cards and links, the plan, a file that no canvas can show, a service that
is down, absent or answers in another shape, and a read-only Agent at the JSON-2
boundary. That Agent reads a canvas of its project, gets the same refusal for
one it cannot open and for one that does not exist, and finds neither the
address of the service nor the pass in the error body when the service does not
answer.

`services/usl-knowledge-live/test_app.py` and `test_rooms.py` also cover a
reading while a page opens the same canvas, a pass that Odoo signed before it
learned of a move, and a file that cannot be read before a visit, during it and
after it.
