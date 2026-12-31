# Live canvases and notes

Shares `.canvas` and `.md` files between several people and writes them back to a Git
folder that Obsidian opens as it is. Odoo decides who may open a file and signs
a 15-minute pass; this service asks Odoo whether the pass is genuine, and asks again every
30 seconds while a page is open, so a person who loses access is out within a minute. The
two share no key. When Odoo does not answer, a pass it confirmed before stays good until it ends.

| Variable | Meaning |
|---|---|
| `USL_KNOWLEDGE_ODOO_URL` | Odoo as this service reaches it, to check passes |
| `USL_KNOWLEDGE_ROOT` | Git folder that holds the canvases and the notes, created when it is missing |
| `USL_KNOWLEDGE_STATE` | Editing state, so offline work can still be merged after a restart |
| `USL_KNOWLEDGE_ALLOWED_ORIGINS` | Other origins that read images and earlier versions, comma separated: `app://obsidian.md` |

```bash
python -m uvicorn app:app --port 8190
```

```bash
python -m unittest
```

Odoo reads `USL_KNOWLEDGE_LIVE_URL` (this service as the Odoo server reaches it;
live canvases are off without it). Browsers and Obsidian use `/usl_knowledge/live/`
on the Odoo address, which the gateway sends here; set
`USL_KNOWLEDGE_LIVE_PUBLIC_URL` to use another address, for local development.

A board from afar shows small versions of its images (`/image?size=256` or `1024`).
`pictures.py` makes them when an image arrives or on the first request, and keeps them in
`USL_KNOWLEDGE_STATE/pictures`, which can be emptied at any time.
A process of its own opens the images, one at a time: when one takes too much memory, that
process stops and the service goes on.

## Nothing written is lost

- An editor keeps each change on the device until this service says it is on the
  disk, also when the tab closes, the network is away or the server restarts. It
  sends the rest at the next start of Odoo or Obsidian. What one tab wrote is sent
  by one page at a time; when that page is gone, another one takes it over.
- Each change goes to a journal in `USL_KNOWLEDGE_STATE/journal` before the file
  is written; a crash replays it. A journal is never rewritten; one
  that is damaged is set aside.
- A card or an arrow deleted while someone else changes it comes back, and so does
  a card that someone else just tied to an arrow. Undo hides only what the person
  added, never what others added to it. A deleted card keeps its content in the
  document.
- A line of a note that nobody changed keeps its bytes: line breaks, spaces, accents,
  and the mark some programs put at the start. A new line has the line breaks that
  the file uses most. A note that nobody changed is never written, and nothing in a
  note is run or checked.
- A paragraph of a note that two people changed apart keeps what both wrote, one after
  the other. One that somebody deleted while someone else changed it stays.
- Someone who may no longer change a canvas gets what was not sent as files: a
  canvas and its images.
- On a full disk files still open, nothing is confirmed, and the editors keep
  their changes until a save succeeds.
- A file that is gone or emptied is written again, never read as "delete
  everything". One that holds something no canvas can show, or a note that is not
  UTF-8, is left as it is until somebody repairs it.
- A note that Git or Odoo deleted is not written again by a page left open on it. It
  comes back, whole, as soon as somebody writes in that page.
- A file saved by another program is merged. A program that saves a version it read
  before others changed it takes their changes back: only the journal holds them.
- When two people change the same label, colour or position at once, the last one
  shows; the journal holds both.

The editor lists the versions Git keeps of a file and restores one as an ordinary
change. The journal is finer: show a canvas or a note as it was at any moment with

```bash
python history.py "Project/Vision.canvas" "2026-12-22 21:40"
```

`.github/workflows/knowledge-live-image.yml` publishes the image. It runs outside
the Odoo release: a release replaces its volumes, and the files must stay.

## Two kinds of repositories

Odoo can give one repository for all projects, and a repository of its own to some of them.
A project with its own one is a clone inside the shared folder:

- Its notes, canvases and images go to its own repository only. When it had files in the
  shared one, they leave it with the next synchronisation; the history there keeps them.
- A file that somebody puts under its name in the shared repository stays there. It
  changes nothing here.
- After its repository is removed in Odoo, its files stay on this server only. The
  shared repository never takes them, because its readers may not be the same people.
  To share them, copy the notes to another project.

A project that only ever had its own repository, without a shared one beside it, goes in
the shared repository that is added after its own one is removed.

## A live document

`/live` speaks the Yjs protocols (`y-protocols` sync and awareness, passed on as they
are), with the pass as second WebSocket subprotocol after `usl-knowledge`. The kind of
the file gives the document its content:

- a canvas: the maps `nodes`, `edges` and `meta` (`canvas_doc.py`);
- a note: one text named `text`, whose line breaks are all `\n` (`note_doc.py`).

A message that starts with the byte 100 holds JSON:

| From | Message | Meaning |
|---|---|---|
| service | `hello` | `epoch` names the history, `canWrite`, and the folder `images` for new ones |
| service | `status` | `got`: how many changes of this connection are on the disk. `problem`: `unreadable`, `deleted` for a note, or nothing |
| service | `git` | `has`: whether the Git server has what the file says; nothing when the folder goes to none |
| service | `image` | The image `path` arrived |
| service | `records` | These records changed in Odoo (canvases) |
| page | `replacing` | The next change replaces everything: keep a version first |
| page | `deleting` | What the person read on the cards that the next change deletes (canvases) |
| page | `merge` | `was`, `now`: what a person wrote on an older history of a note. The service merges it, once, and counts it in `got` |

It closes with 4403 when the pass is refused, 4401 when it is too old or no longer holds, and 4409 to have
the page connect again. `/history` lists the versions of a file, and `?version=` returns
one: the JSON of a canvas, or `{"text": …}` for a note. `/image?path=` returns an image
that a canvas shows, or that a note names, in the folder of its project.

## A file that moves

Odoo sends `POST /move`, with a signed `{"aud": "move", "from", "to", "edits": [{"path",
"old", "new"}], "apart": [folders], "new"}` as its body, to give a canvas or a note another path.

- The document goes on, with its history, journal and versions. The pages that show it
  are closed with 4401. They ask Odoo for a pass, find the same document at the new
  place, and send what was not confirmed.
- `edits` replace a link, wherever it is except in code, in notes and in the text cards of
  canvases. A card that shows the file shows it at its new place; Odoo sends no edit
  for it. All this is live too, and one commit.
- The canvases of the folders `apart` keep its former name: their readers may not know the
  new one. `new` says that Odoo never heard of the file of this note: it may have none.
- 409 refuses a target that exists, also in other capitals (`exists`), a source that is not
  there (`unknown`), and a name that cannot be shared (`name`). 503 says that nothing
  moved: the disk is full, or a synchronisation takes more than 10 seconds.
- Asked twice, it is done once. After a stop in the middle, the next start finishes it.
- A pass that Odoo gave for the old path before the move, or in the 15 seconds after it, is
  refused: it would make an empty file there. When the new name comes from Git, that is
  until 15 seconds after Odoo has it. After that, the old path is free for another
  file, which has its own versions.
- What Git still changes under the old name goes to the new one. `moves.json`, in
  `USL_KNOWLEDGE_STATE`, holds the last 5,000 moves.

## A canvas that Odoo reads

Odoo sends `POST /read`, with a signed `{"aud": "read", "path"}` as its body, to read a canvas
as people see it at that moment, for an Agent that may open it (`mcp_read` in Odoo).

- The answer is `{"nodes", "edges", "problem"}`: of each card `id`, `type`, `text`, `file`,
  `url`, the place, `label`, and what ties it to an Odoo record or a zone to a stage; of each
  arrow `id`, `fromNode`, `toNode` and `label`. Colours and the marks of this service stay
  out. `problem` is what the pages of the canvas are told of its file: `unreadable` when it
  holds something that no canvas can show, then the cards are those that people had before,
  or none; otherwise null.
- An open document gives what people wrote, also what is not saved yet. Without one, the
  last state, the journal after it and the file give what the next visit would open, as
  after a stop: the reading opens no document and writes, repairs and commits nothing. When
  a page opens or moves a document during such a reading, the reading starts again from
  what is open.
- 409 `moved` says that the file moved and Odoo does not know its new name yet, or did not
  when it signed the pass: the moment of the signature counts, as for the pass of a page.
- Odoo signs this pass for one minute, after it checked who asks, and keeps it: it is never
  sent to a page or an Agent. `/live`, `/image` and `/history` refuse it, as they refuse
  every pass that is not for a page, and `/read` refuses every other one.

## What Odoo knows of the files

Odoo searches in the canvases and the notes, and follows the links between them. It
sends a `key` with the list of repositories, and `reports.py` then posts
`{"token": key, "notes": [{"path", "text", "at"}]}` to `/usl_knowledge/notes`: every file once
at the start, then each one that changed, once nobody writes in it for 3 seconds, or
after 15. It finds what another program changed within a minute.

- `text` is what the note says. For a canvas, it is its text cards, the names of its
  zones, and a link for each card that shows a canvas or a note. `null` tells that a note is
  gone. `at` is when the file changed, in seconds. `was` holds the names that a note had
  before Git gave it another one.
- Odoo answers `{"known": true, "later": [paths], "new": [paths]}`. The files of a folder that
  has no project yet go again with the next list of repositories. For a `new` name, Odoo made
  nothing: it may have renamed that note while the report was on its way. This service, which
  knows by then, reads it again and sends it with `"new": true` if there is such a file.
- `stays` is the time of the deletion in Odoo that this file outlived, because somebody wrote
  in it after that or made it again. Odoo shows it again. After `{"known": false}`, this
  service waits for the next key.
- What Odoo did not take goes again, after a minute at most. The key and the notes that
  Odoo knows are in `USL_KNOWLEDGE_STATE/reports.json`.

## Git repositories

The folder of the files is one repository, committed here. In Odoo, **Knowledge >
Configuration > Git repositories** gives it an address, or gives the folder of a
project a repository of its own: one or the other. `repositories.py` keeps each one
up to date with the Git server every minute, and right after a commit:

- It makes one key for each repository. Odoo shows the public half, to add on the
  Git server with the right to write. The other half stays in
  `USL_KNOWLEDGE_STATE/repositories`.
- A canvas changed on both sides merges card by card, live for those who have it
  open. A canvas deleted in Git stays, and so does an image that a canvas shows. A
  canvas or a note deleted in Odoo leaves the repository; its state and its past
  versions stay. A note in which somebody wrote after its deletion, whose time is in
  `since`, stays, and Odoo shows it again.
- A note changed on both sides merges word by word, live too. A note that nobody
  changed here is what Git says, byte for byte: changed, or deleted. One that somebody
  changed here since the last synchronisation stays when Git deletes it. A note that
  has another name in Git, with most of its text, takes that name here: the page that shows
  it follows.
- What was deleted before the Git server had it never goes there, not even in the
  history, and an image goes only when a canvas or a note shows it. For that, one version of what
  is here now goes there at the first contact, after somebody rewrote the history
  there, and when several versions of a file waited. This server keeps the history
  before that under `refs/usl/before`.
- Whoever takes a secret out of the history of the Git server deletes it in Odoo first:
  what a canvas still says goes there again, and so does a note that somebody wrote or
  changed here.
- Other files, hidden folders such as `.obsidian` and notes whose path is longer than
  about 200 characters are always what Git says.
- A version of a canvas or a note that cannot be read, for example with the marks of a
  conflict, is replaced by the one from here, and the commit names it. One that has no
  other version is left out and named in Odoo, as is a file whose name is too long for
  this disk. The rest goes on, and a repaired version gets in.
- The merge is written in one step (`_merge`): after a stop or a full disk, the next
  one starts again from the last commit.
- Another repository at the address gets the canvases, the notes that somebody wrote or
  changed here, and their images. The other notes of the previous one leave this folder
  and stay in its history: the address may have been wrong.
- When the folder of all projects gets an address, a project whose own repository was
  removed in Odoo joins it. The history it had here goes to
  `USL_KNOWLEDGE_STATE/repositories/removed`.
- When the Git server is away, everybody goes on, and the work leaves later.
