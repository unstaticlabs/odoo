# Live canvases

Shares `.canvas` files between several people and writes them back to a Git
folder that Obsidian opens as it is. Odoo decides who may open a canvas and signs
a 15-minute pass; this service asks Odoo once whether the pass is genuine, so the
two share no key.

| Variable | Meaning |
|---|---|
| `USL_KNOWLEDGE_ODOO_URL` | Odoo as this service reaches it, to check passes |
| `USL_KNOWLEDGE_ROOT` | Git folder that holds the canvases, created when it is missing |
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
- Someone who may no longer change a canvas gets what was not sent as files: a
  canvas and its images.
- On a full disk canvases still open, nothing is confirmed, and the editors keep
  their changes until a save succeeds.
- A file that is gone or emptied is written again, never read as "delete
  everything". One that holds something no canvas can show is left as it is until
  somebody repairs it.
- A file saved by another program is merged. A program that saves a version it read
  before others changed it takes their changes back: only the journal holds them.
- When two people change the same label, colour or position at once, the last one
  shows; the journal holds both.

The editor lists the versions Git keeps of a canvas and restores one as an ordinary
change. The journal is finer: show a canvas as it was at any moment with

```bash
python history.py "Project/Vision.canvas" "2026-12-22 21:40"
```

`.github/workflows/knowledge-live-image.yml` publishes the image. It runs outside
the Odoo release: a release replaces its volumes, and the canvases must stay.

## Git repositories

The folder of canvases is one repository, committed here. In Odoo, **Knowledge >
Configuration > Git repositories** gives it an address, or gives the folder of a
project a repository of its own: one or the other. `repositories.py` keeps each one
up to date with the Git server every minute, and right after a commit:

- It makes one key for each repository. Odoo shows the public half, to add on the
  Git server with the right to write. The other half stays in
  `USL_KNOWLEDGE_STATE/repositories`.
- A canvas changed on both sides merges card by card, live for those who have it
  open. A canvas deleted in Git stays, and so does an image that a canvas shows. A
  canvas deleted in Odoo leaves the repository; its state and its past versions stay.
- What was deleted before the Git server had it never goes there, not even in the
  history, and an image goes only when a canvas shows it. For that, one version of what
  is here now goes there at the first contact, after somebody rewrote the history
  there, and when several versions of a canvas waited. This server keeps the history
  before that under `refs/usl/before`.
- Whoever takes a secret out of the history of the Git server deletes it in Odoo first:
  what a canvas still says goes there again.
- Other files, such as notes, are always what Git says.
- A version of a canvas that cannot be read, for example with the marks of a
  conflict, is replaced by the one from here, and the commit names it. One that has no
  other version is left out and named in Odoo, as is a file whose name is too long for
  this disk. The rest goes on, and a repaired version gets in.
- The merge is written in one step (`_merge`): after a stop or a full disk, the next
  one starts again from the last commit.
- Another repository at the address gets the canvases and the images only.
- When the folder of canvases gets an address, a project whose own repository was
  removed in Odoo joins it. The history it had here goes to
  `USL_KNOWLEDGE_STATE/repositories/removed`.
- When the Git server is away, everybody goes on, and the work leaves later.
