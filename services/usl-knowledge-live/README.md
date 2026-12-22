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
| `USL_KNOWLEDGE_ALLOWED_ORIGINS` | Other origins that read images, comma separated: `app://obsidian.md` |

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

`.github/workflows/knowledge-live-image.yml` publishes the image. It runs outside
the Odoo release: a release replaces its volumes, and the canvases must stay.

The service commits locally. It does not pull or push yet.
