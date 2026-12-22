# Live canvases

Shares `.canvas` files between several people and writes them back to a Git
folder that Obsidian opens as it is. Odoo decides who may open a canvas and signs
a 15-minute pass; this service only checks it.

| Variable | Meaning |
|---|---|
| `USL_KNOWLEDGE_LIVE_SECRET` | Shared with Odoo, signs passes and change notices |
| `USL_KNOWLEDGE_ROOT` | Git working copy that holds the canvases |
| `USL_KNOWLEDGE_STATE` | Editing state, so offline work can still be merged after a restart |
| `USL_KNOWLEDGE_ALLOWED_ORIGINS` | Odoo addresses allowed to connect, comma separated |

```bash
python -m uvicorn app:app --port 8190
```

```bash
python -m unittest
```

Odoo reads `USL_KNOWLEDGE_LIVE_SECRET`, `USL_KNOWLEDGE_LIVE_URL` (from the
server) and `USL_KNOWLEDGE_LIVE_PUBLIC_URL` (from the browser).

This is a prototype: it commits locally and does not pull or push yet.
